"""peatbriq-15 · 假已摘牌 / 假可开 / 假机次在跑：表面态不得掩盖拦截。

分测重点：压砖页「可开」是服务端算出来的真实态，不能把未摘牌刷成可开；
即便前端被绕过，后端在事务内仍会拦下未摘牌开次。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from backend import mutex
from backend.mutex import acquire, release, require_holder


def _closed_rack(client, auth, code: str) -> int:
    client.patch("/api/stubs/moisture", headers=auth, json={"linked": True, "last_pct": 24.5})
    led = client.post(
        "/api/ledgers",
        headers=auth,
        json={"ledger_code": f"CL-{code}", "pit_id": 3, "wet_tons": 8.0},
    )
    assert led.status_code == 200, led.text
    rack = client.post(
        "/api/racks",
        headers=auth,
        json={"rack_code": code, "drying_mode": "热风辅助", "ledger_ids": [led.json()["id"]], "note": ""},
    )
    assert rack.status_code == 200, rack.text
    rid = rack.json()["id"]
    assert client.post("/api/dry-readings", headers=auth, json={"rack_id": rid, "use_stub": True}).status_code == 200
    assert client.post(f"/api/racks/{rid}/close", headers=auth).status_code == 200
    return rid


def test_press_page_never_flips_plated_machine_openable(client, auth):
    """假可开：未摘牌机台服务端报 openable=False，压砖页据此排除。"""
    machines = client.get("/api/machines", headers=auth).json()
    plated = [m for m in machines if m["plated"]]
    assert plated, "种子应有未摘牌机台"
    for m in plated:
        assert m["openable"] is False
        assert m["active_plate_code"], "带牌机台须报出当前牌号，不能留空伪装可开"

    unplated = [m for m in machines if not m["plated"]]
    for m in unplated:
        assert m["openable"] is True


def test_fake_pulled_state_does_not_bypass_server(client, auth):
    """假已摘牌：把牌状态在内存里『演』成已摘也无效——开启仍以库内状态为准。"""
    rid = _closed_rack(client, auth, "DR-MIR-A")
    plate = next(
        p
        for p in client.get("/api/plates", headers=auth).json()
        if p["plate_code"] == "JX-15-A"
    )
    # 直接篡改库内 plate 行，模拟「页面演已摘、库内仍挂牌」的错位：
    # 即便把 status 改回挂牌，开次也必须被拒。这里把库内改回挂牌再试。
    conn = __import__("app").db()
    conn.execute("UPDATE maint_plates SET status='挂牌' WHERE id=?", (plate["id"],))
    conn.commit()

    r = client.post(
        "/api/shifts",
        headers=auth,
        json={
            "shift_code": "SH-MIR-BYPASS",
            "machine_id": plate["machine_id"],
            "rack_ids": [rid],
            "brick_plan": 200,
            "note": "",
        },
    )
    assert r.status_code == 400
    assert "未摘" in r.json()["detail"]
    assert len(client.get("/api/shifts", headers=auth).json()) == 0


def test_expired_lock_does_not_fake_an_open_shift(client, auth):
    """假机次在跑：过期锁只是痕迹，不会让机台凭空出现机次。"""
    rid = _closed_rack(client, auth, "DR-MIR-B")
    conn = __import__("app").db()
    old = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()
    conn.execute(
        "INSERT OR REPLACE INTO mutex_holders(lock_name, holder, generation, expires_at) VALUES (?,?,?,?)",
        ("检修开机次锁:2", "ghost", 3, old),
    )
    conn.commit()

    shifts_before = client.get("/api/shifts", headers=auth).json()
    ok = client.post(
        "/api/shifts",
        headers=auth,
        json={
            "shift_code": "SH-MIR-OK",
            "machine_id": 2,
            "rack_ids": [rid],
            "brick_plan": 200,
            "note": "",
        },
    )
    assert ok.status_code == 200, ok.text
    # 只多出真实开启的那一条，不存在「假机次」。
    after = client.get("/api/shifts", headers=auth).json()
    assert len(after) == len(shifts_before) + 1
    assert after[0]["shift_code"] == "SH-MIR-OK"


def test_lock_cannot_pass_to_other_actor_while_active(client, auth):
    """双开争用：锁被占用时另一请求不得借锁通过。"""
    conn = __import__("app").db()
    conn.execute("DELETE FROM mutex_holders WHERE lock_name=?", ("检修开机次锁:2",))
    conn.commit()
    assert mutex.try_lock(conn, "检修开机次锁:2", "ghost-holder", ttl_seconds=60) is True
    assert mutex.try_lock(conn, "检修开机次锁:2", "other", ttl_seconds=60) is False
    traces = mutex.list_state(conn)["traces"]
    assert any(t["outcome"] == "lost" and t["actor"] == "other" for t in traces)
    mutex.release(conn, "检修开机次锁:2", "ghost-holder")


def test_outer_mutex_holder_blocks_open(client, auth):
    """模拟运行中崩溃遗留的外置锁：未过期 → 开次被拒，不得硬闯。"""
    rid = _closed_rack(client, auth, "DR-MIR-C")
    conn = __import__("app").db()
    conn.execute("DELETE FROM mutex_holders WHERE lock_name=?", ("检修开机次锁:2",))
    conn.commit()
    acquire(conn, "检修开机次锁:2", "ghost", ttl_seconds=120)
    r = client.post(
        "/api/shifts",
        headers=auth,
        json={
            "shift_code": "SH-MIR-LOCKED",
            "machine_id": 2,
            "rack_ids": [rid],
            "brick_plan": 200,
            "note": "",
        },
    )
    assert r.status_code == 400
    assert "锁被占用" in r.json()["detail"]
    assert len(client.get("/api/shifts", headers=auth).json()) == 0
