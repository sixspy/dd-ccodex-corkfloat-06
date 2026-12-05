"""釜态台账：把阀反馈、计时、拦截匣按釜体归并成一条可核对的流水。"""
from __future__ import annotations

import sqlite3
from typing import Any


def list_ledger(conn: sqlite3.Connection, retort_code: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
    if retort_code:
        rows = conn.execute(
            "SELECT * FROM retort_ledger WHERE retort_code=? ORDER BY id DESC LIMIT ?",
            (retort_code, limit),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT * FROM retort_ledger ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def retort_states(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """每个釜体一行：最新阀态、是否有运行中计时、拦截匣待放行数。"""
    out: list[dict[str, Any]] = []
    for unit in conn.execute("SELECT * FROM valve_units ORDER BY valve_code"):
        code = str(unit["retort_code"])
        fb = conn.execute(
            "SELECT * FROM valve_feedback WHERE valve_code=? ORDER BY id DESC LIMIT 1",
            (unit["valve_code"],),
        ).fetchone()
        timer = conn.execute(
            "SELECT * FROM steam_timers WHERE valve_code=? AND status='运行' ORDER BY id DESC LIMIT 1",
            (unit["valve_code"],),
        ).fetchone()
        queued = conn.execute(
            "SELECT COUNT(*) AS c FROM retort_ledger WHERE retort_code=? AND state='启动拦截'",
            (code,),
        ).fetchone()["c"]
        out.append(
            {
                "retort_code": code,
                "valve_code": unit["valve_code"],
                "latest_state": fb["state"] if fb else "无反馈",
                "line_ok": int(fb["line_ok"]) if fb else 0,
                "read_at": fb["read_at"] if fb else "",
                "active_timer": dict(timer) if timer else None,
                "queued_requests": int(queued),
            }
        )
    return out


def record_state(
    conn: sqlite3.Connection,
    *,
    retort_code: str,
    state: str,
    ref_key: str,
    operator: str,
    note: str = "",
) -> dict[str, Any]:
    from backend.valve_flow import _now

    conn.execute(
        "INSERT INTO retort_ledger(retort_code, state, ref_key, at, operator, note)"
        " VALUES(?,?,?,?,?,?)",
        (retort_code, state, ref_key, _now(), operator, note[:120]),
    )
    conn.commit()
    return dict(conn.execute("SELECT * FROM retort_ledger ORDER BY id DESC LIMIT 1").fetchone())
