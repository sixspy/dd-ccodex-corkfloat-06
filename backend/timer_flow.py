"""蒸煮计时服务：阀反馈有效证明与计时主行共提交；断线一律不创建计时主行。

两套口径都禁止断线开正式计时：
- 直接启动（甲）：同一事务内校验反馈并写入证明 + 计时主行，反馈断则整笔拒绝；
- 拦截匣（乙）：断线时只落启动请求（无计时主行），反馈恢复后原子消费请求并开计时。
计时主行仅由 _commit_timer 产生，其他路径不得 INSERT。
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from backend import mutex, valve_flow
from backend.policy import audit
from backend.rules import RuleError

TIMER_LOCK_KEY = mutex.TIMER_LOCK_BASE


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _now_dt() -> datetime:
    return datetime.now(timezone.utc)


def _ts(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _lock_holder(conn: sqlite3.Connection, valve_code: str) -> str | None:
    row = conn.execute(
        "SELECT holder FROM flow_locks WHERE lock_key=?", (mutex.timer_lock_key(valve_code),)
    ).fetchone()
    return str(row["holder"]) if row else None


def _active_timer(conn: sqlite3.Connection, valve_code: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM steam_timers WHERE valve_code=? AND status='运行' ORDER BY id DESC LIMIT 1",
        (valve_code,),
    ).fetchone()
    return dict(row) if row else None


def _commit_timer(
    conn: sqlite3.Connection,
    *,
    timer_code: str,
    valve_code: str,
    proof: dict[str, Any],
    steam_batch_id: int,
    blank_id: int,
    minutes: int,
    operator: str,
    note: str,
    consume_ledger_id: int | None = None,
) -> dict[str, Any]:
    """唯一写计时主行的地方：证明消费、主行与（可选的）拦截匣消费都在同一事务。"""
    at = _now()
    conn.execute(
        "INSERT INTO steam_timers(timer_code, valve_code, proof_code, steam_batch_id, blank_id,"
        " minutes, status, started_at, operator, note) VALUES(?,?,?,?,?,?, '运行', ?, ?, ?)",
        (timer_code, valve_code, proof["proof_code"], steam_batch_id, blank_id, minutes, at, operator, note),
    )
    conn.execute(
        "UPDATE valve_proofs SET consumed=1, consumed_at=? WHERE proof_code=?",
        (at, proof["proof_code"]),
    )
    retort = conn.execute(
        "SELECT retort_code FROM valve_units WHERE valve_code=?", (valve_code,)
    ).fetchone()["retort_code"]
    conn.execute(
        "INSERT INTO retort_ledger(retort_code, state, ref_key, at, operator, note)"
        " VALUES(?, '计时运行', ?, ?, ?, ?)",
        (retort, timer_code, at, operator, note[:80]),
    )
    if consume_ledger_id is not None:
        deleted = conn.execute(
            "DELETE FROM retort_ledger WHERE id=? AND state='启动拦截'", (consume_ledger_id,)
        ).rowcount
        if not deleted:
            conn.rollback()
            raise RuleError("拦截请求已被其他操作消费")
    conn.commit()
    return dict(conn.execute("SELECT * FROM steam_timers WHERE timer_code=?", (timer_code,)).fetchone())


def _issue_proof(
    conn: sqlite3.Connection,
    *,
    proof_code: str,
    valve_code: str,
    feedback: dict[str, Any],
    ttl_sec: int,
) -> dict[str, Any]:
    # 签发前复核：最新反馈必须仍是这条且仍有效，防止校验后、落库前反馈转为断线。
    latest = valve_flow.latest_feedback(conn, valve_code)
    if not latest or int(latest["id"]) != int(feedback["id"]):
        raise RuleError("阀反馈已更新，请重新读取后再开计时")
    if not valve_flow.feedback_verdict(latest)["valid"]:
        raise RuleError("阀反馈已失效，禁止开计时")
    now = _now_dt()
    conn.execute(
        "INSERT INTO valve_proofs(proof_code, valve_code, feedback_id, state, issued_at, expires_at,"
        " consumed, consumed_at) VALUES(?,?,?,?,?,?,0,'')",
        (
            proof_code,
            valve_code,
            int(feedback["id"]),
            feedback["state"],
            _now(),
            _ts(now + timedelta(seconds=ttl_sec)),
        ),
    )
    return dict(conn.execute("SELECT * FROM valve_proofs WHERE proof_code=?", (proof_code,)).fetchone())


def _guard_batch(conn: sqlite3.Connection, steam_batch_id: int, blank_id: int, valve_code: str) -> None:
    batch = conn.execute("SELECT * FROM steam_batches WHERE id=?", (steam_batch_id,)).fetchone()
    if not batch:
        raise RuleError("蒸煮批次不存在")
    if int(batch["blank_id"]) != int(blank_id):
        raise RuleError("计时冲坯与蒸煮批次不一致")
    if batch["closed"]:
        raise RuleError("蒸煮批次已结批，禁止开计时")
    existing = conn.execute(
        "SELECT id FROM steam_timers WHERE steam_batch_id=? AND status='运行'", (steam_batch_id,)
    ).fetchone()
    if existing:
        raise RuleError("该蒸煮批次已有运行中的计时")


def start_timer(
    conn: sqlite3.Connection,
    *,
    timer_code: str,
    valve_code: str,
    steam_batch_id: int,
    blank_id: int,
    minutes: int,
    operator: str,
    note: str = "",
    mode: str = "direct",
) -> dict[str, Any]:
    """开计时。mode='direct' 直接启动；mode='gate' 走断线拦截匣。两者都不得断线开正式计时。"""
    if minutes <= 0:
        raise RuleError("计时时长无效")
    unit = conn.execute("SELECT * FROM valve_units WHERE valve_code=?", (valve_code,)).fetchone()
    if not unit:
        raise RuleError("阀位对象不存在")
    if _lock_holder(conn, valve_code) is not None:
        raise RuleError(f"{TIMER_LOCK_KEY}未释放，禁止开计时（{valve_code}）")
    _guard_batch(conn, steam_batch_id, blank_id, valve_code)

    snapshot = valve_flow.valve_snapshot(conn, valve_code)
    if not snapshot["feedback_valid"]:
        if mode == "gate":
            return _enqueue_gate(conn, snapshot, timer_code, steam_batch_id, blank_id, minutes, operator, note)
        raise RuleError(f"阀反馈断线，禁止开计时：{snapshot['block_reason']}")

    dup = conn.execute("SELECT id FROM steam_timers WHERE timer_code=?", (timer_code,)).fetchone()
    if dup:
        raise RuleError("计时单号重复")
    active = _active_timer(conn, valve_code)
    if active:
        raise RuleError("该阀位已有运行中计时")

    try:
        fb = snapshot["latest_feedback"]
        proof = _issue_proof(
            conn,
            proof_code=f"PRF-{timer_code}",
            valve_code=valve_code,
            feedback=fb,
            ttl_sec=valve_flow.FEEDBACK_MAX_AGE_SEC,
        )
        return _commit_timer(
            conn,
            timer_code=timer_code,
            valve_code=valve_code,
            proof=proof,
            steam_batch_id=steam_batch_id,
            blank_id=blank_id,
            minutes=minutes,
            operator=operator,
            note=note,
        )
    except sqlite3.IntegrityError:
        conn.rollback()
        raise RuleError("阀位已存在运行中计时或证明重复") from None


def _enqueue_gate(
    conn: sqlite3.Connection,
    snapshot: dict[str, Any],
    timer_code: str,
    steam_batch_id: int,
    blank_id: int,
    minutes: int,
    operator: str,
    note: str,
) -> dict[str, Any]:
    """断线拦截匣：只登记启动请求，不写计时主行。"""
    conn.execute(
        "INSERT INTO retort_ledger(retort_code, state, ref_key, at, operator, note,"
        " steam_batch_id, blank_id, minutes)"
        " VALUES(?, '启动拦截', ?, ?, ?, ?, ?, ?, ?)",
        (snapshot["retort_code"], timer_code, _now(), operator, note[:80],
         steam_batch_id, blank_id, minutes),
    )
    conn.commit()
    return {
        "queued": True,
        "timer": None,
        "reason": snapshot["block_reason"],
        "timer_code": timer_code,
        "valve_code": snapshot["valve_code"],
    }


def list_timers(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM steam_timers ORDER BY id DESC LIMIT 200").fetchall()
    return [dict(r) for r in rows]


def stop_timer(conn: sqlite3.Connection, timer_id: int, operator: str) -> dict[str, Any]:
    timer = conn.execute("SELECT * FROM steam_timers WHERE id=?", (timer_id,)).fetchone()
    if not timer:
        raise RuleError("计时不存在")
    if timer["status"] != "运行":
        raise RuleError("计时非运行中")
    at = _now()
    conn.execute("UPDATE steam_timers SET status='结束', ended_at=? WHERE id=?", (at, timer_id))
    conn.execute(
        "INSERT INTO retort_ledger(retort_code, state, ref_key, at, operator, note)"
        " VALUES(?, '计时结束', ?, ?, ?, '')",
        (
            conn.execute(
                "SELECT retort_code FROM valve_units WHERE valve_code=?", (timer["valve_code"],)
            ).fetchone()["retort_code"],
            timer["timer_code"],
            at,
            operator,
        ),
    )
    conn.commit()
    audit(conn, operator, "timer_stop", timer["timer_code"], "")
    return dict(conn.execute("SELECT * FROM steam_timers WHERE id=?", (timer_id,)).fetchone())


def release_gate(conn: sqlite3.Connection, valve_code: str, operator: str, note: str = "") -> dict[str, Any]:
    """反馈恢复后原子放行拦截匣内请求：仅有有效反馈时才真正开计时。"""
    unit = conn.execute("SELECT * FROM valve_units WHERE valve_code=?", (valve_code,)).fetchone()
    if not unit:
        raise RuleError("阀位对象不存在")
    snapshot = valve_flow.valve_snapshot(conn, valve_code)
    if not snapshot["feedback_valid"]:
        raise RuleError(f"阀反馈仍断线，禁止放行：{snapshot['block_reason']}")
    if _lock_holder(conn, valve_code) is not None:
        raise RuleError(f"{TIMER_LOCK_KEY}未释放，禁止放行（{valve_code}）")
    queued = conn.execute(
        "SELECT * FROM retort_ledger WHERE retort_code=? AND state='启动拦截' ORDER BY id LIMIT 1",
        (unit["retort_code"],),
    ).fetchone()
    if not queued:
        raise RuleError("拦截匣内无待放行请求")
    timer_code = str(queued["ref_key"])
    if queued["steam_batch_id"] is None:
        raise RuleError("拦截请求缺少蒸煮批次，禁止放行")
    _guard_batch(conn, int(queued["steam_batch_id"]), int(queued["blank_id"]), valve_code)
    active = _active_timer(conn, valve_code)
    if active:
        raise RuleError("该阀位已有运行中计时")
    try:
        fb = snapshot["latest_feedback"]
        proof = _issue_proof(
            conn,
            proof_code=f"PRF-{timer_code}",
            valve_code=valve_code,
            feedback=fb,
            ttl_sec=valve_flow.FEEDBACK_MAX_AGE_SEC,
        )
        timer = _commit_timer(
            conn,
            timer_code=timer_code,
            valve_code=valve_code,
            proof=proof,
            steam_batch_id=int(queued["steam_batch_id"]),
            blank_id=int(queued["blank_id"]),
            minutes=int(queued["minutes"] or 15),
            operator=operator,
            note=f"拦截匣放行：{note}"[:120],
            consume_ledger_id=int(queued["id"]),
        )
    except sqlite3.IntegrityError:
        conn.rollback()
        raise RuleError("阀位已存在运行中计时或证明重复") from None
    audit(conn, operator, "timer_gate_release", timer_code, note[:80])
    return timer


def list_gate(conn: sqlite3.Connection, valve_code: str | None = None) -> list[dict[str, Any]]:
    """拦截匣只列真正的启动请求；「反馈断线」属流水，不在此处。"""
    sql = "SELECT * FROM retort_ledger WHERE state='启动拦截' ORDER BY id DESC LIMIT 100"
    rows = conn.execute(sql).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        if valve_code and d["ref_key"] != valve_code:
            continue
        out.append(d)
    return out


def timer_audit(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """复核所有运行中计时；假计时（证据链不全）列为异常，不自动改状态。"""
    bad: list[dict[str, Any]] = []
    for row in conn.execute("SELECT * FROM steam_timers WHERE status='运行' ORDER BY id"):
        timer = dict(row)
        ok, why = valve_flow.timer_evidence_ok(conn, timer)
        if not ok:
            bad.append({**timer, "evidence_ok": False, "why": why})
    return bad
