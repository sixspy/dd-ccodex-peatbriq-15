"""peatbriq-15 争用脚本：并发双开压砖机次 + 摘牌/开次争用。

直接跑后端流程（不经 HTTP），用线程制造真实 SQLite 写争用：
1) 无牌机台并发双开，验证「至多一条正式机次」；
2) 带牌机台「摘牌」与「开次」并发，验证牌未摘绝不落正式机次。

退出码 0 表示不变量成立；1 表示发现双开双成或牌未摘开次。
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import backend.store as store  # noqa: E402
import backend.identity as identity  # noqa: E402
import backend.press_batch_flow as press  # noqa: E402
import backend.maint_plate_flow as maint  # noqa: E402
import backend.dry_flow as dry  # noqa: E402
import backend.cut_flow as cut  # noqa: E402
from backend.policy import PolicyError  # noqa: E402


def _bootstrap(db_path: Path):
    conn = store.open_db(db_path)
    store.init_schema(conn)
    store.load_seed(conn)
    return conn


def _make_closed_rack(conn, code: str, pit_id: int = 2) -> int:
    led = cut.register_cut(
        conn,
        ledger_code=f"CL-{code}",
        pit_id=pit_id,
        wet_tons=10.0,
        fibre_grade="藓丘",
        actor="briquer",
    )
    rack = dry.open_rack(
        conn,
        rack_code=code,
        drying_mode="棚内翻晒",
        ledger_ids=[led["id"]],
        note="",
        actor="briquer",
    )
    dry.capture_moisture(conn, rack_id=rack["id"], moisture_pct=24.5, use_stub=False, actor="briquer")
    dry.close_rack(conn, rack["id"], "briquer")
    return rack["id"]


def _open(conn, shift_code: str, machine_id: int, rack_id: int) -> str:
    try:
        press.open_shift(
            conn,
            shift_code=shift_code,
            machine_id=machine_id,
            rack_ids=[rack_id],
            brick_plan=300,
            note="",
            actor="briquer",
        )
        return "ok"
    except PolicyError as e:
        return f"rejected: {e}"
    except Exception as e:  # noqa: BLE001
        return f"error: {e}"


def case_double_open(db_path: Path) -> bool:
    conn = _bootstrap(db_path)
    rid = _make_closed_rack(conn, "RACE-A", pit_id=2)
    barrier = threading.Barrier(2)
    results: list[str] = []

    def worker(code: str):
        barrier.wait(timeout=10)
        c = store.open_db(db_path)
        results.append(_open(c, code, 1, rid))
        c.close()

    threads = [threading.Thread(target=worker, args=(code,)) for code in ("X1", "X2")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)

    wins = [r for r in results if r == "ok"]
    count = len(store.fetchall(conn, "SELECT id FROM press_shifts WHERE machine_id=1"))
    print(f"[double-open] results={results} rows={count}")
    conn.close()
    return len(wins) <= 1 and count <= 1


def case_pull_vs_open(db_path: Path) -> bool:
    conn = _bootstrap(db_path)
    rid = _make_closed_rack(conn, "RACE-B", pit_id=3)
    plate = maint.active_plate_for_machine(conn, 3)
    assert plate, "seed BRK-03 plate missing"
    barrier = threading.Barrier(2)
    out: dict[str, str] = {}

    def opener():
        barrier.wait(timeout=10)
        c = store.open_db(db_path)
        out["open"] = _open(c, "PULL-OPEN", 3, rid)
        c.close()

    def puller():
        barrier.wait(timeout=10)
        c = store.open_db(db_path)
        try:
            maint.pull_plate(c, plate["id"], "briquer")
            out["pull"] = "ok"
        except Exception as e:  # noqa: BLE001
            out["pull"] = f"rejected: {e}"
        c.close()

    t1 = threading.Thread(target=opener)
    t2 = threading.Thread(target=puller)
    t1.start(); t2.start()
    for t in (t1, t2):
        t.join(timeout=20)

    opened = bool(store.fetchall(conn, "SELECT id FROM press_shifts WHERE shift_code='PULL-OPEN'"))
    final_status = store.fetchone(conn, "SELECT status FROM maint_plates WHERE id=?", (plate["id"],))
    ok = True
    if opened and (final_status or {}).get("status") != "已摘牌":
        print("[pull-vs-open] VIOLATION: shift opened while plate still hung")
        ok = False
    print(f"[pull-vs-open] out={out} opened={opened} plate={final_status}")
    conn.close()
    return ok


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="peatbriq-race-")
    db_path = Path(tmp) / "race.db"
    dup = case_double_open(db_path)
    # 第二场景换干净库，避免前一场景的机次干扰。
    db2 = Path(tmp) / "race2.db"
    pull = case_pull_vs_open(db2)
    print("---")
    print("PASS" if dup and pull else "FAIL")
    return 0 if dup and pull else 1


if __name__ == "__main__":
    raise SystemExit(main())
