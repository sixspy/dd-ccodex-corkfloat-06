"""corkfloat-06 甲口径：断线不得为计时创建主行，有效反馈与计时共提交。"""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.conftest import TEST_DB_PATH  # noqa: E402

os.environ["CORKFLOAT_DB"] = str(TEST_DB_PATH)

from app import app  # noqa: E402
from backend import valve_flow  # noqa: E402

VC = "VLV-01"
BATCH = 701
BLANK = 501


def _ensure_fixture(conn) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO cork_blanks(id,batch_code,forest_lot,grain_count,nominal_mm,status,created_at)"
        " VALUES(501,'BLK-CF06-A','x',1000,24,'已检选','2024-01-01T00:00:00Z')"
    )
    conn.execute(
        "INSERT OR IGNORE INTO aperture_picks(id,pick_code,blank_id,mode,target_mm,measured_mm,"
        "ovality_pct,grade,sealed_density,created_at)"
        " VALUES(601,'AP-CF06-A',501,'正式',24,24.02,0.3,'特级',218.0,'2024-01-01T00:00:00Z')"
    )
    conn.execute(
        "INSERT OR IGNORE INTO steam_batches(id,batch_code,blank_id,pick_id,minutes,temp_c,grade,closed,operator)"
        " VALUES(701,'ST-CF06-A',501,601,45,102,'合格',0,'corker')"
    )
    conn.commit()


def _reset(conn) -> None:
    conn.execute("DELETE FROM steam_timers")
    conn.execute("DELETE FROM valve_proofs")
    conn.execute("DELETE FROM valve_feedback")
    conn.commit()
    _ensure_fixture(conn)


@pytest.fixture(scope="module")
def client():
    from backend import db as dbm

    conn = dbm.bootstrap()
    _ensure_fixture(conn)
    with TestClient(app) as c:
        yield c


@pytest.fixture(autouse=True)
def fresh_state():
    conn = __import__("app").conn()
    _reset(conn)
    yield


def _login(client: TestClient) -> dict:
    r = client.post("/api/login", json={"username": "corker", "password": "float-demo"})
    assert r.status_code == 200, r.text
    return {"X-Token": r.json()["token"]}


def _timers(client, headers) -> list[dict]:
    return client.get("/api/timers", headers=headers).json()["items"]


def _feedback(client, headers, state: str, line_ok: bool) -> dict:
    r = client.post(
        f"/api/valves/{VC}/feedback",
        headers=headers,
        json={"state": state, "line_ok": line_ok},
    )
    assert r.status_code == 200, r.text
    return r.json()["item"]


def test_broken_feedback_creates_no_timer_row(client):
    h = _login(client)
    _feedback(client, h, "断线", False)
    before = len(_timers(client, h))
    r = client.post(
        "/api/timers",
        headers=h,
        json={
            "timer_code": "TMR-甲-断",
            "valve_code": VC,
            "steam_batch_id": BATCH,
            "blank_id": BLANK,
            "minutes": 45,
            "mode": "direct",
        },
    )
    assert r.status_code == 400
    assert "断线" in r.json()["error"]
    rows = [t for t in _timers(client, h) if t["timer_code"] == "TMR-甲-断"]
    assert rows == []
    assert len(_timers(client, h)) == before



def test_proof_and_timer_share_commit(client):
    h = _login(client)
    conn = __import__("app").conn()
    _feedback(client, h, "开启", True)
    r = client.post(
        "/api/timers",
        headers=h,
        json={
            "timer_code": "TMR-CF06-A",
            "valve_code": VC,
            "steam_batch_id": BATCH,
            "blank_id": BLANK,
            "minutes": 45,
            "mode": "direct",
        },
    )
    assert r.status_code == 200, r.text
    item = r.json()["item"]
    assert item["status"] == "运行"
    proof = conn.execute(
        "SELECT * FROM valve_proofs WHERE proof_code=?", (item["proof_code"],)
    ).fetchone()
    assert proof["consumed"] == 1
    assert proof["consumed_at"] == item["started_at"]
    assert proof["valve_code"] == VC


def test_stale_feedback_blocks_timer(client):
    h = _login(client)
    conn = __import__("app").conn()
    conn.execute(
        "INSERT INTO valve_feedback(valve_code, state, line_ok, read_at, operator, note)"
        " VALUES(?, '开启', 1, '2024-01-01T00:00:00Z', 'corker', '陈旧')",
        (VC,),
    )
    conn.commit()
    r = client.post(
        "/api/timers",
        headers=h,
        json={
            "timer_code": "TMR-CF06-OLD",
            "valve_code": VC,
            "steam_batch_id": BATCH,
            "blank_id": BLANK,
            "minutes": 45,
            "mode": "direct",
        },
    )
    assert r.status_code == 400
    assert "过期" in r.json()["error"]


def test_closed_valve_blocks_timer(client):
    h = _login(client)
    _feedback(client, h, "关闭", True)
    r = client.post(
        "/api/timers",
        headers=h,
        json={
            "timer_code": "TMR-CF06-CLOSED",
            "valve_code": VC,
            "steam_batch_id": BATCH,
            "blank_id": BLANK,
            "minutes": 45,
            "mode": "direct",
        },
    )
    assert r.status_code == 400
    assert "未开启" in r.json()["error"]


def test_lock_makes_valve_not_startable(client):
    """锁「阀反馈计时锁」在身时，页面口径也不得显示可开。"""
    h = _login(client)
    conn = __import__("app").conn()
    _feedback(client, h, "开启", True)
    conn.execute(
        "INSERT INTO flow_locks(lock_key, holder, note, since)"
        " VALUES('阀反馈计时锁:VLV-01','inspector','巡检','2024-01-01T00:00:00Z')"
    )
    conn.commit()
    snap = client.get(f"/api/valves/{VC}", headers=h).json()["data"]
    assert snap["feedback_valid"] is True
    assert snap["timer_startable"] is False
    assert snap["timer_lock_holder"] == "inspector"
    assert "锁未释放" in snap["block_reason"]
    conn.execute("DELETE FROM flow_locks")
    conn.commit()


def test_closing_batch_while_timer_runs_rejected(client):
    h = _login(client)
    _feedback(client, h, "开启", True)
    r = client.post(
        "/api/timers",
        headers=h,
        json={
            "timer_code": "TMR-RUNNING",
            "valve_code": VC,
            "steam_batch_id": BATCH,
            "blank_id": BLANK,
            "minutes": 45,
            "mode": "direct",
        },
    )
    assert r.status_code == 200, r.text
    rc = client.post(f"/api/steam/batches/{BATCH}/close", headers=h)
    assert rc.status_code == 400
    assert "计时" in rc.json()["error"]


def test_feedback_conflict_rejected(client):
    h = _login(client)
    r = client.post(
        f"/api/valves/{VC}/feedback",
        headers=h,
        json={"state": "断线", "line_ok": True},
    )
    assert r.status_code == 400
    assert "冲突" in r.json()["error"]
