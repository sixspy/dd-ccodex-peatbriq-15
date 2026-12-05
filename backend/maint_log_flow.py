"""机修台账服务：挂牌 / 摘牌流水的只读账。"""
from __future__ import annotations

from datetime import datetime, timezone

from backend import store


def append(
    conn,
    *,
    plate_id: int,
    machine_id: int,
    action: str,
    actor: str,
    detail: str = "",
) -> dict:
    now = datetime.now(timezone.utc).isoformat()
    cur = conn.execute(
        """INSERT INTO maint_log(plate_id, machine_id, action, actor, detail, created_at)
           VALUES (?,?,?,?,?,?)""",
        (plate_id, machine_id, action, actor, detail, now),
    )
    return store.fetchone(conn, "SELECT * FROM maint_log WHERE id=?", (cur.lastrowid,))


def list_log(conn, *, machine_id: int | None = None, limit: int = 80) -> list[dict]:
    sql = """
        SELECT g.*, p.plate_code, m.machine_code
        FROM maint_log g
        JOIN maint_plates p ON p.id=g.plate_id
        JOIN press_machines m ON m.id=g.machine_id
    """
    args: list = []
    if machine_id is not None:
        sql += " WHERE g.machine_id=?"
        args.append(machine_id)
    sql += " ORDER BY g.id DESC LIMIT ?"
    args.append(limit)
    return store.fetchall(conn, sql, tuple(args))


def get_plate_history(conn, plate_id: int) -> list[dict]:
    return store.fetchall(
        conn,
        "SELECT * FROM maint_log WHERE plate_id=? ORDER BY id",
        (plate_id,),
    )


def ledger_board(conn) -> dict:
    rows = list_log(conn)[:15]
    active = store.fetchall(
        conn,
        "SELECT * FROM maint_plates WHERE status='挂牌' ORDER BY id DESC",
    )
    return {"recent": rows, "active_plates": active, "active_count": len(active)}
