"""peatbriq-15 · 争用双开双成分测：并发开同一机次，至多一条成功。

「检修开机次锁」是原子条件 UPSERT，抢锁落败者直接拒绝，不允许双开双成。
同时验：并发「摘牌 + 开次」不会出现「牌未摘却落正式机次」。
"""
from __future__ import annotations

import threading

from fastapi.testclient import TestClient

import app as app_mod
import backend.identity as identity


def _login(client) -> dict:
    r = client.post("/api/login", json={"login_name": "briquer", "password": "peat-demo"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _closed_rack(client, auth, code: str, pit_id: int = 2) -> int:
    client.patch("/api/stubs/moisture", headers=auth, json={"linked": True, "last_pct": 24.5})
    led = client.post(
        "/api/ledgers",
        headers=auth,
        json={"ledger_code": f"CL-{code}", "pit_id": pit_id, "wet_tons": 10.0},
    )
    assert led.status_code == 200, led.text
    rack = client.post(
        "/api/racks",
        headers=auth,
        json={"rack_code": code, "drying_mode": "棚内翻晒", "ledger_ids": [led.json()["id"]], "note": ""},
    )
    assert rack.status_code == 200, rack.text
    rid = rack.json()["id"]
    assert client.post("/api/dry-readings", headers=auth, json={"rack_id": rid, "use_stub": True}).status_code == 200
    assert client.post(f"/api/racks/{rid}/close", headers=auth).status_code == 200
    return rid


def _code_results(results: list, statuses: list, barrier, client, auth, payload_factory):
    barrier.wait(timeout=10)
    r = client.post("/api/shifts", headers=auth, json=payload_factory())
    results.append(r.status_code)
    statuses.append(r.json() if r.status_code == 200 else None)


def test_concurrent_double_open_only_one_wins(client, auth, monkeypatch):
    """争用双开：同一机台两个请求并发，只有一条正式机次落库。"""
    rid = _closed_rack(client, auth, "DR-RACE-A")
    before = len(client.get("/api/shifts", headers=auth).json())

    barrier = threading.Barrier(2)
    results: list[int] = []
    bodies: list = []

    def worker(code):
        barrier.wait(timeout=10)
        r = client.post(
            "/api/shifts",
            headers=auth,
            json={
                "shift_code": code,
                "machine_id": 1,
                "rack_ids": [rid],
                "brick_plan": 300,
                "note": "",
            },
        )
        results.append(r.status_code)
        bodies.append(code if r.status_code == 200 else None)

    threads = [threading.Thread(target=worker, args=(c,)) for c in ("SH-RACE-1", "SH-RACE-2")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)

    assert len(results) == 2
    wins = [c for c in bodies if c]
    assert len(wins) == 1, f"双开双成：wins={wins}, statuses={results}"
    after = client.get("/api/shifts", headers=auth).json()
    assert len(after) == before + 1


def test_concurrent_pull_and_open_never_leaves_plated_shift(client, auth):
    """争用「摘牌 + 开次」：要么开次被拒，要么摘牌先行；不存在牌未摘却落正式机次。"""
    rid = _closed_rack(client, auth, "DR-RACE-B", pit_id=3)
    plate = next(
        p
        for p in client.get("/api/plates", headers=auth).json()
        if p["plate_code"] == "JX-15-A"
    )
    barrier = threading.Barrier(2)
    out: dict = {}

    def opener():
        barrier.wait(timeout=10)
        r = client.post(
            "/api/shifts",
            headers=auth,
            json={
                "shift_code": "SH-RACE-PULL",
                "machine_id": plate["machine_id"],
                "rack_ids": [rid],
                "brick_plan": 300,
                "note": "",
            },
        )
        out["open"] = r.status_code

    def puller():
        barrier.wait(timeout=10)
        r = client.post(f"/api/plates/{plate['id']}/pull", headers=auth)
        out["pull"] = r.status_code

    t1 = threading.Thread(target=opener)
    t2 = threading.Thread(target=puller)
    t1.start(); t2.start()
    t1.join(timeout=15); t2.join(timeout=15)

    assert "open" in out and "pull" in out
    plate_status = next(
        p for p in client.get("/api/plates", headers=auth).json() if p["id"] == plate["id"]
    )["status"]
    shifts = client.get("/api/shifts", headers=auth).json()
    opened = any(s["shift_code"] == "SH-RACE-PULL" for s in shifts)
    if opened:
        # 落了正式机次就必须是摘牌后才开的：最终牌必为已摘牌。
        assert plate_status == "已摘牌", "牌未摘却落了正式机次"
        assert out["open"] == 200
    else:
        assert out["open"] in (400,)
