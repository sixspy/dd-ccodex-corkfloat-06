"""corkfloat-06 拆红：假反馈好、假可启动、假计时在跑。"""
from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient

from tests.conftest import TEST_DB_PATH  # noqa: E402

os.environ["CORKFLOAT_DB"] = str(TEST_DB_PATH)

from app import app  # noqa: E402

VC = "VLV-01"
BATCH = 702
BLANK = 502


def _ensure(conn) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO cork_blanks(id,batch_code,forest_lot,grain_count,nominal_mm,status,created_at)"
        " VALUES(502,'BLK-CF06-B','x',1000,24,'已检选','2024-01-01T00:00:00Z')"
    )
    conn.execute(
        "INSERT OR IGNORE INTO aperture_picks(id,pick_code,blank_id,mode,target_mm,measured_mm,"
        "ovality_pct,grade,sealed_density,created_at)"
        " VALUES(602,'AP-CF06-B',502,'正式',24,24.02,0.3,'特级',218.0,'2024-01-01T00:00:00Z')"
    )
    conn.execute(
        "INSERT OR IGNORE INTO steam_batches(id,batch_code,blank_id,pick_id,minutes,temp_c,grade,closed,operator)"
        " VALUES(702,'ST-CF06-B',502,602,45,102,'合格',0,'corker')"
    )
    conn.commit()


@pytest.fixture(scope="module")
def client():
    from backend import db as dbm

    conn = dbm.bootstrap()
    _ensure(conn)
    with TestClient(app) as c:
        yield c


@pytest.fixture(autouse=True)
def fresh():
    from backend import db as dbm

    conn = __import__("app").conn()
    conn.execute("DELETE FROM steam_timers")
    conn.execute("DELETE FROM valve_proofs")
    conn.execute("DELETE FROM valve_feedback")
    conn.commit()
    _ensure(conn)
    yield


def _h(client):
    r = client.post("/api/login", json={"username": "corker", "password": "float-demo"})
    assert r.status_code == 200
    return {"X-Token": r.json()["token"]}


def _fb(client, h, state, line_ok):
    r = client.post(f"/api/valves/{VC}/feedback", headers=h, json={"state": state, "line_ok": line_ok})
    assert r.status_code == 200, r.text


def test_fake_good_feedback_not_startable(client):
    """阀位关闭却自称在线：服务端仍判不可开。"""
    h = _h(client)
    _fb(client, h, "关闭", True)
    snap = client.get(f"/api/valves/{VC}", headers=h).json()["data"]
    assert snap["feedback_valid"] is False
    assert snap["timer_startable"] is False
    assert "未开启" in snap["block_reason"]


def test_fake_startable_on_broken_feedback(client):
    """乙：断线只入拦截匣，不得把页面刷出「可启动」。"""
    h = _h(client)
    _fb(client, h, "断线", False)
    snap = client.get(f"/api/valves/{VC}", headers=h).json()["data"]
    assert snap["timer_startable"] is False
    r = client.post(
        "/api/timers",
        headers=h,
        json={
            "timer_code": "TMR-MIRAGE",
            "valve_code": VC,
            "steam_batch_id": BATCH,
            "blank_id": BLANK,
            "minutes": 45,
            "mode": "gate",
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["queued"] is True
    assert body["item"]["timer"] is None
    rows = client.get("/api/timers", headers=h).json()["items"]
    assert all(t["timer_code"] != "TMR-MIRAGE" for t in rows)


def test_fake_timer_running_is_flagged(client):
    """直接塞一条无证明的运行中计时：必须拆红。"""
    h = _h(client)
    conn = __import__("app").conn()
    conn.execute(
        "INSERT INTO steam_timers(timer_code,valve_code,proof_code,steam_batch_id,blank_id,"
        "minutes,status,started_at,operator,note)"
        " VALUES('TMR-FAKE-RUN',?, 'NO-PROOF',?,?,45,'运行','2024-01-01T00:00:00Z','bad','')",
        (VC, BATCH, BLANK),
    )
    conn.commit()
    bad = client.get("/api/timers/anomalies", headers=h).json()["items"]
    assert any(b["timer_code"] == "TMR-FAKE-RUN" for b in bad)


def test_proof_timer_mismatch_is_flagged(client):
    """证明与计时非共提交（时间戳不一致）也判假。"""
    h = _h(client)
    _fb(client, h, "开启", True)
    r = client.post(
        "/api/timers",
        headers=h,
        json={
            "timer_code": "TMR-MISMATCH",
            "valve_code": VC,
            "steam_batch_id": BATCH,
            "blank_id": BLANK,
            "minutes": 45,
            "mode": "direct",
        },
    )
    assert r.status_code == 200, r.text
    conn = __import__("app").conn()
    conn.execute(
        "UPDATE valve_proofs SET consumed_at='2020-01-01T00:00:00Z' WHERE proof_code=?",
        (r.json()["item"]["proof_code"],),
    )
    conn.commit()
    bad = client.get("/api/timers/anomalies", headers=h).json()["items"]
    assert any(b["timer_code"] == "TMR-MISMATCH" for b in bad)


def test_feedback_flip_between_check_and_proof_rejected(client):
    """校验后、落库前反馈转断线：证明签发前复核必须拒绝，不留计时主行。"""
    h = _h(client)
    _fb(client, h, "开启", True)
    import app as app_mod
    from backend import timer_flow, valve_flow

    original = timer_flow.valve_flow.valve_snapshot
    flipped = {"done": False}

    def snap_then_flip(c, code):
        result = original(c, code)
        if not flipped["done"]:
            flipped["done"] = True
            valve_flow.record_feedback(c, valve_code=code, state="断线", line_ok=False, operator="mid")
        return result

    timer_flow.valve_flow.valve_snapshot = snap_then_flip
    try:
        r = client.post(
            "/api/timers",
            headers=h,
            json={
                "timer_code": "TMR-FLIP",
                "valve_code": VC,
                "steam_batch_id": BATCH,
                "blank_id": BLANK,
                "minutes": 45,
                "mode": "direct",
            },
        )
    finally:
        timer_flow.valve_flow.valve_snapshot = original
    assert r.status_code == 400
    assert "已失效" in r.json()["error"] or "已更新" in r.json()["error"]
    from app import conn as app_conn

    assert app_conn().execute("SELECT COUNT(*) c FROM steam_timers").fetchone()["c"] == 0


def test_genuine_timer_not_flagged(client):
    h = _h(client)
    _fb(client, h, "开启", True)
    r = client.post(
        "/api/timers",
        headers=h,
        json={
            "timer_code": "TMR-GOOD",
            "valve_code": VC,
            "steam_batch_id": BATCH,
            "blank_id": BLANK,
            "minutes": 45,
            "mode": "direct",
        },
    )
    assert r.status_code == 200, r.text
    bad = client.get("/api/timers/anomalies", headers=h).json()["items"]
    assert all(b["timer_code"] != "TMR-GOOD" for b in bad)
