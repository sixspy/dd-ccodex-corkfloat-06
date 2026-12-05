"""corkfloat-06 争用：双启双成必须拆红；同一阀位只允许一条正式计时。"""
from __future__ import annotations

import os
import tempfile
import threading
from pathlib import Path

import pytest

_tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp.close()
DB_PATH = Path(_tmp.name)

from backend import db, timer_flow, valve_flow  # noqa: E402
from backend.rules import RuleError  # noqa: E402

VC = "VLV-01"
BATCH = 703
BLANK = 503


def _prepare(conn) -> None:
    db.apply_schema(conn)
    conn.execute(
        "INSERT OR IGNORE INTO valve_units(id,valve_code,retort_code,note)"
        " VALUES(1,'VLV-01','RT-01','')"
    )
    conn.execute(
        "INSERT OR IGNORE INTO cork_blanks(id,batch_code,forest_lot,grain_count,nominal_mm,status,created_at)"
        " VALUES(503,'BLK-CF06-R','x',1000,24,'已检选','2024-01-01T00:00:00Z')"
    )
    conn.execute(
        "INSERT OR IGNORE INTO aperture_picks(id,pick_code,blank_id,mode,target_mm,measured_mm,"
        "ovality_pct,grade,sealed_density,created_at)"
        " VALUES(603,'AP-CF06-R',503,'正式',24,24.02,0.3,'特级',218.0,'2024-01-01T00:00:00Z')"
    )
    conn.execute(
        "INSERT OR IGNORE INTO steam_batches(id,batch_code,blank_id,pick_id,minutes,temp_c,grade,closed,operator)"
        " VALUES(703,'ST-CF06-R',503,603,45,102,'合格',0,'corker')"
    )
    conn.commit()


def _clear(conn) -> None:
    for t in ("steam_timers", "valve_proofs", "valve_feedback", "flow_locks"):
        conn.execute(f"DELETE FROM {t}")
    conn.execute("DELETE FROM retort_ledger WHERE state='启动拦截'")
    conn.commit()


@pytest.fixture()
def conn(monkeypatch):
    monkeypatch.setenv("CORKFLOAT_DB", str(DB_PATH))
    table = db.bootstrap()
    _prepare(table)
    _clear(table)
    valve_flow.record_feedback(
        table, valve_code=VC, state="开启", line_ok=True, operator="race"
    )
    yield table
    table.close()


def _barrier_run(fn, n=2):
    barrier = threading.Barrier(n)
    results: list[object] = [None] * n

    def runner(i):
        c = db.connect(DB_PATH)
        try:
            barrier.wait(timeout=5)
            results[i] = fn(c, i)
        except Exception as exc:  # noqa: BLE001 - 记录争用结果
            results[i] = exc
        finally:
            c.close()

    threads = [threading.Thread(target=runner, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)
    return results


def test_concurrent_start_only_one_wins(conn):
    def start(c, i):
        return timer_flow.start_timer(
            c,
            timer_code=f"TMR-RACE-{i}",
            valve_code=VC,
            steam_batch_id=BATCH,
            blank_id=BLANK,
            minutes=45,
            operator=f"ops{i}",
        )

    results = _barrier_run(start)
    ok = [r for r in results if not isinstance(r, Exception)]
    errs = [r for r in results if isinstance(r, Exception)]
    assert len(ok) == 1, f"双启双成：{results}"
    assert len(errs) == 1
    rows = conn.execute(
        "SELECT timer_code, status FROM steam_timers WHERE valve_code=? AND status='运行'", (VC,)
    ).fetchall()
    assert len(rows) == 1
    # 落败方不得留下孤立证明。
    proofs = conn.execute("SELECT COUNT(*) c FROM valve_proofs WHERE consumed=0").fetchone()["c"]
    assert proofs == 0
    # 胜出计时的证据链必须完整。
    winner = ok[0]
    ok_evidence, why = valve_flow.timer_evidence_ok(conn, winner)
    assert ok_evidence, why


def test_concurrent_gate_release_only_one_wins(conn):
    _clear(conn)
    valve_flow.record_feedback(conn, valve_code=VC, state="断线", line_ok=False, operator="race")
    timer_flow.start_timer(
        conn, timer_code="TMR-GATE-RACE", valve_code=VC, steam_batch_id=BATCH,
        blank_id=BLANK, minutes=45, operator="race", mode="gate",
    )
    valve_flow.record_feedback(conn, valve_code=VC, state="开启", line_ok=True, operator="race")

    def release(c, i):
        return timer_flow.release_gate(c, VC, f"ops{i}")

    results = _barrier_run(release)
    ok = [r for r in results if not isinstance(r, Exception)]
    errs = [r for r in results if isinstance(r, Exception)]
    assert len(ok) == 1, f"拦截匣双放行：{results}"
    assert len(errs) == 1
    rows = conn.execute(
        "SELECT COUNT(*) c FROM steam_timers WHERE timer_code='TMR-GATE-RACE'"
    ).fetchone()["c"]
    assert rows == 1
    queued = timer_flow.list_gate(conn, VC)
    assert all(q["state"] != "启动拦截" for q in queued)


def test_start_under_timer_lock_rejected(conn):
    from backend import mutex

    mutex.acquire(conn, mutex.timer_lock_key(VC), "inspector", "巡检")
    with pytest.raises(RuleError) as ei:
        timer_flow.start_timer(
            conn, timer_code="TMR-LOCK", valve_code=VC, steam_batch_id=BATCH,
            blank_id=BLANK, minutes=45, operator="ops",
        )
    assert "阀反馈计时锁" in str(ei.value)
    assert conn.execute("SELECT COUNT(*) c FROM steam_timers").fetchone()["c"] == 0
