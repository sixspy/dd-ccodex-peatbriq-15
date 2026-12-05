"""停机检修挂牌服务：挂牌 / 摘牌，未摘牌禁止开启机台正式压砖机次。"""
from __future__ import annotations

from datetime import datetime, timezone

from backend import store
from backend import maint_log_flow
from backend.mutex import release, try_lock
from backend.policy import PolicyError

ACTIVE_STATUS = "挂牌"
PULLED_STATUS = "已摘牌"
# 挂牌、摘牌与机次开启共用同一把「检修开机次锁」，保证三者互斥串行。
SHIFT_LOCK_PREFIX = "检修开机次锁"


def shift_lock_name(machine_id: int) -> str:
    return f"{SHIFT_LOCK_PREFIX}:{machine_id}"


def list_plates(conn, *, machine_id: int | None = None, status: str | None = None) -> list[dict]:
    sql = """
        SELECT p.*, m.machine_code, m.profile_name
        FROM maint_plates p
        JOIN press_machines m ON m.id=p.machine_id
    """
    clauses: list[str] = []
    args: list = []
    if machine_id is not None:
        clauses.append("p.machine_id=?")
        args.append(machine_id)
    if status is not None:
        clauses.append("p.status=?")
        args.append(status)
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY p.id DESC"
    return store.fetchall(conn, sql, tuple(args))


def get_plate(conn, plate_id: int) -> dict | None:
    return store.fetchone(
        conn,
        """
        SELECT p.*, m.machine_code, m.profile_name
        FROM maint_plates p
        JOIN press_machines m ON m.id=p.machine_id
        WHERE p.id=?
        """,
        (plate_id,),
    )


def active_plate_for_machine(conn, machine_id: int) -> dict | None:
    """机台上仍挂着的检修牌（未摘牌）。"""
    return store.fetchone(
        conn,
        """
        SELECT p.*, m.machine_code
        FROM maint_plates p
        JOIN press_machines m ON m.id=p.machine_id
        WHERE p.machine_id=? AND p.status=?
        ORDER BY p.id DESC
        """,
        (machine_id, ACTIVE_STATUS),
    )


def machine_is_plated(conn, machine_id: int) -> bool:
    return active_plate_for_machine(conn, machine_id) is not None


def _acquire_maint_lock(conn, machine_id: int, actor: str, doing: str) -> str:
    lock_name = shift_lock_name(machine_id)
    if not try_lock(conn, lock_name, actor, ttl_seconds=120):
        raise PolicyError(f"检修开机次锁被占用：该机台正在开次或{doing}，请稍后重试")
    return lock_name


def assert_machine_unplated(conn, machine_id: int) -> None:
    """牌未摘则拒绝开启正式机次；这是机次开启事务内的强制校验。"""
    plate = active_plate_for_machine(conn, machine_id)
    if plate:
        raise PolicyError(
            f"机台 {plate['machine_code']} 停机检修牌 {plate['plate_code']} 未摘，禁止开启压砖机次"
        )


def hang_plate(
    conn,
    *,
    machine_id: int,
    plate_code: str,
    reason: str,
    actor: str,
) -> dict:
    machine = store.fetchone(conn, "SELECT * FROM press_machines WHERE id=?", (machine_id,))
    if not machine:
        raise LookupError("压砖机不存在")
    lock_name = _acquire_maint_lock(conn, machine_id, actor, "摘牌")
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            if active_plate_for_machine(conn, machine_id):
                raise PolicyError("该机台已有未摘检修牌，禁止重复挂牌")
            now = datetime.now(timezone.utc).isoformat()
            cur = conn.execute(
                """INSERT INTO maint_plates(plate_code, machine_id, reason, status, hung_by, hung_at,
                     pulled_by, pulled_at)
                   VALUES (?,?,?,?,?,?,'','')""",
                (plate_code, machine_id, reason, ACTIVE_STATUS, actor, now),
            )
            pid = cur.lastrowid
            maint_log_flow.append(
                conn,
                plate_id=pid,
                machine_id=machine_id,
                action="挂牌",
                actor=actor,
                detail=reason,
            )
            conn.execute(
                "UPDATE press_machines SET status='检修', updated_at=? WHERE id=?",
                (now, machine_id),
            )
            store.write_journal(
                conn,
                actor,
                "maint.hang",
                f"plate:{pid}",
                {"machine": machine["machine_code"], "plate_code": plate_code},
            )
            conn.commit()
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        return get_plate(conn, pid)
    finally:
        release(conn, lock_name, actor)


def pull_plate(conn, plate_id: int, actor: str) -> dict:
    plate = get_plate(conn, plate_id)
    if not plate:
        raise LookupError("检修牌不存在")
    machine_id = plate["machine_id"]
    lock_name = _acquire_maint_lock(conn, machine_id, actor, "挂牌")
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            current = store.fetchone(conn, "SELECT * FROM maint_plates WHERE id=?", (plate_id,))
            if not current:
                raise LookupError("检修牌不存在")
            if current["status"] != ACTIVE_STATUS:
                raise PolicyError("检修牌已摘，禁止重复摘牌")
            now = datetime.now(timezone.utc).isoformat()
            conn.execute(
                "UPDATE maint_plates SET status=?, pulled_by=?, pulled_at=? WHERE id=?",
                (PULLED_STATUS, actor, now, plate_id),
            )
            maint_log_flow.append(
                conn,
                plate_id=plate_id,
                machine_id=machine_id,
                action="摘牌",
                actor=actor,
                detail="检修完毕，摘牌放行",
            )
            active_shift = store.fetchone(
                conn,
                "SELECT id FROM press_shifts WHERE machine_id=? AND batched=0",
                (machine_id,),
            )
            new_status = "运行" if active_shift else "空闲"
            conn.execute(
                "UPDATE press_machines SET status=?, updated_at=? WHERE id=?",
                (new_status, now, machine_id),
            )
            store.write_journal(
                conn,
                actor,
                "maint.pull",
                f"plate:{plate_id}",
                {"machine": plate["machine_code"], "plate_code": plate["plate_code"]},
            )
            conn.commit()
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        return get_plate(conn, plate_id)
    finally:
        release(conn, lock_name, actor)


def plate_board(conn) -> dict:
    active = list_plates(conn, status=ACTIVE_STATUS)
    recent = list_plates(conn)[:12]
    return {
        "active_count": len(active),
        "active": active,
        "recent": recent,
    }
