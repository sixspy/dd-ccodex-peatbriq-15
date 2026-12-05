"""peatbriq-15 · 甲方案分测：牌未摘 → 正式机次不增；摘牌后才放行。

主链路：停机检修牌未摘禁开压砖机次。
"""
from __future__ import annotations


def _deploy_closed_rack(client, auth, code: str = "DR-P15") -> int:
    """清塘 2 上挂一条采掘单，开架、记含水、收杆，返回可用架次 id。"""
    client.patch("/api/stubs/moisture", headers=auth, json={"linked": True, "last_pct": 24.5})
    reg = client.post(
        "/api/ledgers",
        headers=auth,
        json={
            "ledger_code": f"CL-{code}",
            "pit_id": 2,
            "wet_tons": 10.0,
            "fibre_grade": "藓丘",
        },
    )
    assert reg.status_code == 200, reg.text
    rack = client.post(
        "/api/racks",
        headers=auth,
        json={
            "rack_code": code,
            "drying_mode": "棚内翻晒",
            "ledger_ids": [reg.json()["id"]],
            "note": "",
        },
    )
    assert rack.status_code == 200, rack.text
    rid = rack.json()["id"]
    assert client.post(
        "/api/dry-readings",
        headers=auth,
        json={"rack_id": rid, "use_stub": True},
    ).status_code == 200
    assert client.post(f"/api/racks/{rid}/close", headers=auth).status_code == 200
    return rid


def _shift_count(client, auth) -> int:
    return len(client.get("/api/shifts", headers=auth).json())


def _machine(client, auth, machine_id: int) -> dict:
    return next(
        m for m in client.get("/api/machines", headers=auth).json() if m["id"] == machine_id
    )


def test_seed_incident_plate_is_active(client, auth):
    """种子钉住 peatbriq-15 现场：BRK-03 停机检修牌未摘。"""
    plates = client.get("/api/plates", headers=auth, params={"status": "挂牌"}).json()
    active = [p for p in plates if p["machine_code"] == "BRK-03"]
    assert active, "种子应保留 peatbriq-15 未摘检修牌"
    assert active[0]["plate_code"] == "JX-15-A"
    m = _machine(client, auth, active[0]["machine_id"])
    assert m["plated"] is True
    assert m["openable"] is False


def test_open_shift_rejected_when_plate_unpulled(client, auth):
    """夹具「牌未摘却开机次」：拒绝 400，且正式机次行不增。"""
    rid = _deploy_closed_rack(client, auth, "DR-P15-A")
    plated_machine = 3  # BRK-03，种子 JX-15-A 挂牌中
    before = _shift_count(client, auth)

    r = client.post(
        "/api/shifts",
        headers=auth,
        json={
            "shift_code": "SH-P15-BLOCKED",
            "machine_id": plated_machine,
            "rack_ids": [rid],
            "brick_plan": 300,
            "note": "",
        },
    )
    assert r.status_code == 400, r.text
    assert "未摘" in r.json()["detail"]
    # 甲方案：校验与落库同事务，牌未摘则正式机次不落库。
    assert _shift_count(client, auth) == before
    after_m = _machine(client, auth, plated_machine)
    assert after_m["status"] != "运行", "被拒开启不得把机台刷成运行态"


def test_open_shift_allowed_after_pull(client, auth):
    rid = _deploy_closed_rack(client, auth, "DR-P15-B")
    plate = next(
        p
        for p in client.get("/api/plates", headers=auth).json()
        if p["plate_code"] == "JX-15-A"
    )
    pull = client.post(f"/api/plates/{plate['id']}/pull", headers=auth)
    assert pull.status_code == 200, pull.text
    assert pull.json()["status"] == "已摘牌"
    assert _machine(client, auth, plate["machine_id"])["openable"] is True

    before = _shift_count(client, auth)
    r = client.post(
        "/api/shifts",
        headers=auth,
        json={
            "shift_code": "SH-P15-OK",
            "machine_id": plate["machine_id"],
            "rack_ids": [rid],
            "brick_plan": 300,
            "note": "",
        },
    )
    assert r.status_code == 200, r.text
    assert _shift_count(client, auth) == before + 1
    assert r.json()["batched"] == 0


def test_double_pull_rejected(client, auth):
    plate = next(
        p
        for p in client.get("/api/plates", headers=auth).json()
        if p["plate_code"] == "JX-14-B"  # 种子里已摘
    )
    r = client.post(f"/api/plates/{plate['id']}/pull", headers=auth)
    assert r.status_code == 400
    assert "已摘" in r.json()["detail"]


def test_hang_then_block_then_pull(client, auth):
    rid = _deploy_closed_rack(client, auth, "DR-P15-C")
    hang = client.post(
        "/api/plates",
        headers=auth,
        json={"machine_id": 1, "plate_code": "JX-15-C", "reason": "液压异响"},
    )
    assert hang.status_code == 200, hang.text
    assert _machine(client, auth, 1)["openable"] is False

    before = _shift_count(client, auth)
    blocked = client.post(
        "/api/shifts",
        headers=auth,
        json={
            "shift_code": "SH-P15-C-BLOCKED",
            "machine_id": 1,
            "rack_ids": [rid],
            "brick_plan": 300,
            "note": "",
        },
    )
    assert blocked.status_code == 400
    assert _shift_count(client, auth) == before

    pulled = client.post(f"/api/plates/{hang.json()['id']}/pull", headers=auth)
    assert pulled.status_code == 200
    opened = client.post(
        "/api/shifts",
        headers=auth,
        json={
            "shift_code": "SH-P15-C-OK",
            "machine_id": 1,
            "rack_ids": [rid],
            "brick_plan": 300,
            "note": "",
        },
    )
    assert opened.status_code == 200, opened.text
