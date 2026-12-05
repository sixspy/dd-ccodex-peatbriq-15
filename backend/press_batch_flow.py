"""压砖机次与结批戳记。"""
from __future__ import annotations

import secrets
from datetime import datetime, timezone

from backend import store
from backend import dry_flow
from backend import maint_plate_flow
from backend.mutex import acquire, release, require_holder, try_lock
from backend.policy import PolicyError, assert_rack_closed


def list_machines(conn) -> list[dict]:
    """机台列表，附带挂牌态；未摘牌机台对压砖页不可开。"""
    machines = store.fetchall(conn, "SELECT * FROM press_machines ORDER BY machine_code")
    for m in machines:
        plate = maint_plate_flow.active_plate_for_machine(conn, m["id"])
        m["plated"] = plate is not None
        m["active_plate_code"] = plate["plate_code"] if plate else ""
        m["openable"] = plate is None
    return machines


def list_shifts(conn) -> list[dict]:
    return store.fetchall(
        conn,
        """
        SELECT s.*, m.machine_code, m.profile_name
        FROM press_shifts s
        JOIN press_machines m ON m.id=s.machine_id
        ORDER BY s.id DESC
        """,
    )


def get_shift(conn, shift_id: int) -> dict | None:
    return store.fetchone(
        conn,
        """
        SELECT s.*, m.machine_code, m.profile_name
        FROM press_shifts s
        JOIN press_machines m ON m.id=s.machine_id
        WHERE s.id=?
        """,
        (shift_id,),
    )


def shift_links(conn, shift_id: int) -> list[dict]:
    return store.fetchall(
        conn,
        """
        SELECT sl.*, r.rack_code, r.closed, r.avg_moisture
        FROM shift_rack_links sl
        JOIN dry_racks r ON r.id=sl.rack_id
        WHERE sl.shift_id=?
        """,
        (shift_id,),
    )


def open_shift(
    conn,
    *,
    shift_code: str,
    machine_id: int,
    rack_ids: list[int],
    brick_plan: int,
    note: str,
    actor: str,
) -> dict:
    machine = store.fetchone(conn, "SELECT * FROM press_machines WHERE id=?", (machine_id,))
    if not machine:
        raise LookupError("压砖机不存在")
    if not rack_ids:
        raise PolicyError("须挂接已收杆晾晒架次")

    # 「检修开机次锁」：同一机台的开启请求串行化，抢不到锁直接拒绝，
    # 从源头杜绝「争用双开双成」。
    lock_name = maint_plate_flow.shift_lock_name(machine_id)
    if not try_lock(conn, lock_name, actor, ttl_seconds=120):
        raise PolicyError("检修开机次锁被占用：该机台正在开次或摘牌，请稍后重试")
    try:
        feed = 0.0
        racks: list[dict] = []
        for rid in rack_ids:
            rack = dry_flow.get_rack(conn, rid)
            if not rack:
                raise LookupError(f"晾晒架不存在: {rid}")
            assert_rack_closed(rack)
            dt = dry_flow.dry_tons_for_rack(conn, rid)
            feed += dt * (1.0 - float(rack.get("avg_moisture") or 40.0) / 100.0)
            racks.append(rack)

        conn.execute("BEGIN IMMEDIATE")
        try:
            # 牌未摘 → 正式机次行不落库，整笔开启失败。校验与落库同事务。
            maint_plate_flow.assert_machine_unplated(conn, machine_id)
            # 同一机台已有未结批机次 → 禁止再开，杜绝争用双开双成。
            running = store.fetchone(
                conn,
                "SELECT shift_code FROM press_shifts WHERE machine_id=? AND batched=0",
                (machine_id,),
            )
            if running:
                raise PolicyError(
                    f"机台已有未结批机次 {running['shift_code']}，禁止重复开机次"
                )
            now = datetime.now(timezone.utc).isoformat()
            cur = conn.execute(
                """INSERT INTO press_shifts(
                     shift_code, machine_id, batched, batch_token, batched_at,
                     brick_count, feed_tons, status, operator, note, created_at
                   ) VALUES (?,?,0,'','',?,?, '进行中',?,?,?)""",
                (shift_code, machine_id, brick_plan, round(feed, 3), actor, note, now),
            )
            sid = cur.lastrowid
            for rid, rack in zip(rack_ids, racks):
                dry_tons = dry_flow.dry_tons_for_rack(conn, rid) * (
                    1.0 - float(rack.get("avg_moisture") or 40.0) / 100.0
                )
                conn.execute(
                    "INSERT INTO shift_rack_links(shift_id, rack_id, dry_tons) VALUES (?,?,?)",
                    (sid, rid, round(dry_tons, 3)),
                )
            conn.execute(
                "UPDATE press_machines SET status='运行', updated_at=? WHERE id=?",
                (now, machine_id),
            )
            store.write_journal(conn, actor, "shift.open", f"shift:{sid}", {"feed_tons": feed})
            conn.commit()
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        return get_shift(conn, sid)
    finally:
        release(conn, lock_name, actor)


def record_bricks(conn, shift_id: int, brick_count: int, actor: str) -> dict:
    shift = get_shift(conn, shift_id)
    if not shift:
        raise LookupError("机次不存在")
    if shift.get("batched"):
        raise PolicyError("已结批机次禁止改砖数")
    if brick_count < int(shift.get("brick_count") or 0):
        raise PolicyError("砖数只能累加")
    conn.execute(
        "UPDATE press_shifts SET brick_count=? WHERE id=?",
        (brick_count, shift_id),
    )
    store.write_journal(conn, actor, "shift.bricks", f"shift:{shift_id}", {"brick_count": brick_count})
    conn.commit()
    return get_shift(conn, shift_id)


def close_batch(conn, shift_id: int, actor: str) -> dict:
    shift = get_shift(conn, shift_id)
    if not shift:
        raise LookupError("机次不存在")
    if shift.get("batched"):
        raise PolicyError("机次已结批")
    if int(shift.get("brick_count") or 0) <= 0:
        raise PolicyError("尚无压砖计数，禁止结批")

    lock_name = f"shift:{shift_id}"
    acquire(conn, lock_name, actor)
    try:
        require_holder(conn, lock_name, actor)
        now = datetime.now(timezone.utc).isoformat()
        token = secrets.token_hex(8)
        conn.execute(
            """UPDATE press_shifts SET batched=1, batch_token=?, batched_at=?, status='已结批', operator=?
               WHERE id=?""",
            (token, now, actor, shift_id),
        )
        conn.execute(
            "UPDATE press_machines SET status='空闲', updated_at=? WHERE id=?",
            (now, shift["machine_id"]),
        )
        store.write_journal(conn, actor, "shift.batch", f"shift:{shift_id}", {"token": token})
        conn.commit()
        return get_shift(conn, shift_id)
    finally:
        release(conn, lock_name, actor)


def press_board(conn) -> dict:
    shifts = list_shifts(conn)[:15]
    batched = sum(1 for s in store.fetchall(conn, "SELECT batched FROM press_shifts") if s.get("batched"))
    return {
        "shift_count": len(shifts),
        "batched_count": batched,
        "recent": shifts,
    }