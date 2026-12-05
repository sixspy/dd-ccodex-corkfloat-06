"""蒸汽阀反馈服务：阀位读数、反馈有效证明与可启动判定。

口径：
- 只认最新一条阀反馈；其后任何一条反馈都覆盖前值；
- 反馈有效 = 通讯线在线(line_ok=1) 且 阀位状态为「开启」 且 读入时间未过期；
- 有效证明（proof）由服务端签发，与计时启动同一事务落库，消费一次即作废。
"""
from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from backend import mutex
from backend.rules import RuleError

# 阀反馈新鲜度窗口（秒）；可用环境变量收紧/放宽，默认 600 秒。
FEEDBACK_MAX_AGE_SEC = int(os.environ.get("CORKFLOAT_VALVE_FEEDBACK_TTL", "600"))
OPEN_STATE = "开启"
CLOSED_STATES = ("关闭",)
BROKEN_STATES = ("断线", "故障", "未知")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_ts(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None


def feedback_age_sec(raw: str | None, now: datetime | None = None) -> float | None:
    ts = parse_ts(raw)
    if ts is None:
        return None
    return ((now or datetime.now(timezone.utc)) - ts).total_seconds()


def list_units(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute("SELECT * FROM valve_units ORDER BY valve_code").fetchall()]


def latest_feedback(conn: sqlite3.Connection, valve_code: str) -> dict[str, Any] | None:
    r = conn.execute(
        "SELECT * FROM valve_feedback WHERE valve_code=? ORDER BY id DESC LIMIT 1",
        (valve_code,),
    ).fetchone()
    return dict(r) if r else None


def feedback_verdict(row: dict[str, Any] | None, now: datetime | None = None) -> dict[str, Any]:
    """把一条反馈折算成可启动判定（唯一口径，供页面与启动路径共用）。"""
    if not row:
        return {"valid": False, "reason": "无阀反馈", "age_sec": None}
    age = feedback_age_sec(row.get("read_at"), now)
    if not int(row.get("line_ok") or 0):
        return {"valid": False, "reason": "阀反馈断线", "age_sec": age}
    if row.get("state") not in (OPEN_STATE,):
        return {"valid": False, "reason": f"阀位未开启({row.get('state')})", "age_sec": age}
    if age is None:
        return {"valid": False, "reason": "阀反馈时间缺失", "age_sec": None}
    if age > FEEDBACK_MAX_AGE_SEC:
        return {"valid": False, "reason": "阀反馈已过期", "age_sec": age}
    return {"valid": True, "reason": "", "age_sec": age}


def valve_snapshot(conn: sqlite3.Connection, valve_code: str) -> dict[str, Any]:
    unit = conn.execute("SELECT * FROM valve_units WHERE valve_code=?", (valve_code,)).fetchone()
    if not unit:
        raise RuleError("阀位对象不存在")
    fb = latest_feedback(conn, valve_code)
    verdict = feedback_verdict(fb)
    active = conn.execute(
        "SELECT id, timer_code FROM steam_timers WHERE valve_code=? AND status='运行' LIMIT 1",
        (valve_code,),
    ).fetchone()
    lock_holder = conn.execute(
        "SELECT holder FROM flow_locks WHERE lock_key=?", (mutex.timer_lock_key(valve_code),)
    ).fetchone()
    return {
        "valve_code": valve_code,
        "retort_code": unit["retort_code"],
        "latest_feedback": fb,
        "feedback_valid": verdict["valid"],
        "feedback_age_sec": verdict["age_sec"],
        # 页面「可开计时」只由服务端口径给出，禁止前端自行拼接；锁未释放也不算可开。
        "timer_startable": verdict["valid"] and not active and not lock_holder,
        "block_reason": verdict["reason"] or ("阀反馈计时锁未释放" if lock_holder else ""),
        "active_timer": dict(active) if active else None,
        "timer_lock_holder": lock_holder["holder"] if lock_holder else None,
    }


def list_valves(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [valve_snapshot(conn, u["valve_code"]) for u in list_units(conn)]


def record_feedback(
    conn: sqlite3.Connection,
    *,
    valve_code: str,
    state: str,
    line_ok: bool,
    operator: str,
    note: str = "",
) -> dict[str, Any]:
    unit = conn.execute("SELECT * FROM valve_units WHERE valve_code=?", (valve_code,)).fetchone()
    if not unit:
        raise RuleError("阀位对象不存在")
    if state not in (OPEN_STATE, *CLOSED_STATES, *BROKEN_STATES):
        raise RuleError("阀位状态非法")
    if state in BROKEN_STATES and line_ok:
        # 「假反馈好」：断线/故障态不得自称在线。
        raise RuleError("阀位状态与在线标记冲突")
    conn.execute(
        "INSERT INTO valve_feedback(valve_code, state, line_ok, read_at, operator, note)"
        " VALUES(?,?,?,?,?,?)",
        (valve_code, state, 1 if line_ok else 0, _now(), operator, note),
    )
    conn.execute(
        "INSERT INTO retort_ledger(retort_code, state, ref_key, at, operator, note)"
        " VALUES(?,?,?,?,?,?)",
        (unit["retort_code"], state if line_ok else "反馈断线", valve_code,
         _now(), operator, note[:80]),
    )
    conn.commit()
    return dict(
        conn.execute(
            "SELECT * FROM valve_feedback WHERE valve_code=? ORDER BY id DESC LIMIT 1",
            (valve_code,),
        ).fetchone()
    )


def proof_row(conn: sqlite3.Connection, proof_code: str) -> dict[str, Any] | None:
    r = conn.execute("SELECT * FROM valve_proofs WHERE proof_code=?", (proof_code,)).fetchone()
    return dict(r) if r else None


def timer_evidence_ok(conn: sqlite3.Connection, timer: dict[str, Any]) -> tuple[bool, str]:
    """复核一条「运行中」计时的证据链；缺证明、证明未消费或证明与计时非共提交即判假。

    仅复核落库时点的证据（反馈 id、证明消费时刻），不再用「现在」重算新鲜度，
    否则任何计时运行超过窗口都会被误判为假计时。
    """
    if not timer.get("proof_code"):
        return False, "计时缺少阀反馈有效证明"
    proof = proof_row(conn, str(timer["proof_code"]))
    if not proof:
        return False, "计时缺少阀反馈有效证明"
    if proof["valve_code"] != timer.get("valve_code"):
        return False, "证明阀位与计时阀位不符"
    if not int(proof["consumed"]):
        return False, "证明未随计时一同消费"
    if proof["consumed_at"] != timer.get("started_at"):
        return False, "证明与计时非共提交"
    fb = conn.execute("SELECT * FROM valve_feedback WHERE id=?", (proof["feedback_id"],)).fetchone()
    if not fb:
        return False, "证明所据反馈不存在"
    if not int(fb["line_ok"]) or fb["state"] not in (OPEN_STATE,):
        return False, "证明所据反馈并非有效开启"
    return True, ""
