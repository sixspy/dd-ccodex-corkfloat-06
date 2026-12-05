"""阀位反馈服务与蒸煮计时的联调自检脚本：演示甲/乙两条口径与争用。"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
tmp.close()
os.environ["CORKFLOAT_DB"] = tmp.name

from backend import db, mutex, retort_flow, timer_flow, valve_flow  # noqa: E402
from backend.rules import RuleError  # noqa: E402


def _bootstrap():
    conn = db.connect(Path(tmp.name))
    db.apply_schema(conn)
    # 自建最小夹具，不依赖 seed。
    conn.execute("INSERT OR IGNORE INTO valve_units(valve_code,retort_code,note) VALUES('VLV-01','RT-01','')")
    conn.execute(
        "INSERT OR IGNORE INTO cork_blanks(id,batch_code,forest_lot,grain_count,nominal_mm,status,created_at)"
        " VALUES(101,'BLK-RACE','x',1000,24,'已检选','2024-01-01T00:00:00Z')"
    )
    conn.execute(
        "INSERT OR IGNORE INTO aperture_picks(id,pick_code,blank_id,mode,target_mm,measured_mm,"
        "ovality_pct,grade,sealed_density,created_at)"
        " VALUES(201,'AP-RACE',101,'正式',24,24.02,0.3,'特级',218.0,'2024-01-01T00:00:00Z')"
    )
    conn.execute(
        "INSERT OR IGNORE INTO steam_batches(id,batch_code,blank_id,pick_id,minutes,temp_c,grade,closed,operator)"
        " VALUES(301,'ST-RACE',101,201,45,102,'合格',0,'corker')"
    )
    conn.commit()
    return conn


def report(tag: str, payload) -> None:
    print(f"[{tag}]", payload)


def main() -> int:
    conn = _bootstrap()
    vc = "VLV-01"

    print("== 1. 断线反馈，直接启动 ==")
    valve_flow.record_feedback(conn, valve_code=vc, state="断线", line_ok=False, operator="ops")
    before = conn.execute("SELECT COUNT(*) c FROM steam_timers").fetchone()["c"]
    try:
        timer_flow.start_timer(
            conn, timer_code="TMR-BROKEN", valve_code=vc, steam_batch_id=301,
            blank_id=101, minutes=45, operator="ops",
        )
        print("!! 断线竟开出计时")
        return 1
    except RuleError as e:
        report("拒绝", str(e))
    after = conn.execute("SELECT COUNT(*) c FROM steam_timers").fetchone()["c"]
    if before != after:
        print("!! 断线仍增计时主行")
        return 1
    report("计时主行", f"{before}->{after}（未增，符合甲）")

    print("== 2. 断线反馈，拦截匣 ==")
    payload = timer_flow.start_timer(
        conn, timer_code="TMR-GATE", valve_code=vc, steam_batch_id=301,
        blank_id=101, minutes=45, operator="ops", mode="gate",
    )
    report("匣内", {"queued": payload["queued"], "timer": payload["timer"], "reason": payload["reason"]})
    if conn.execute("SELECT COUNT(*) c FROM steam_timers WHERE timer_code='TMR-GATE'").fetchone()["c"]:
        print("!! 乙在断线时就写了计时主行")
        return 1
    try:
        timer_flow.release_gate(conn, vc, "ops")
        print("!! 断线仍放行")
        return 1
    except RuleError as e:
        report("拒绝放行", str(e))

    print("== 3. 反馈恢复，原子放行 ==")
    valve_flow.record_feedback(conn, valve_code=vc, state="开启", line_ok=True, operator="ops")
    timer = timer_flow.release_gate(conn, vc, "ops")
    report("放行", {"timer_code": timer["timer_code"], "status": timer["status"], "proof": timer["proof_code"]})
    if timer["timer_code"] != "TMR-GATE":
        print("!! 放行未消费原请求")
        return 1
    report("匣内剩余", timer_flow.list_gate(conn, vc))

    print("== 4. 锁「阀反馈计时锁」争用 ==")
    mutex.acquire(conn, mutex.timer_lock_key(vc), "ops", "巡检")
    try:
        timer_flow.start_timer(
            conn, timer_code="TMR-LOCKED", valve_code=vc, steam_batch_id=301,
            blank_id=101, minutes=45, operator="ops", mode="gate",
        )
        print("!! 锁内仍开计时")
        return 1
    except RuleError as e:
        report("拒绝", str(e))
    mutex.release(conn, mutex.timer_lock_key(vc), "ops")

    print("== 5. 假计时（无证明）拆红 ==")
    conn.execute("UPDATE steam_timers SET status='结束' WHERE status='运行'")
    conn.execute(
        "INSERT INTO steam_timers(timer_code,valve_code,proof_code,steam_batch_id,blank_id,"
        "minutes,status,started_at,operator,note)"
        " VALUES('TMR-FAKE','VLV-01','NO-PROOF',301,101,45,'运行','2024-01-01T00:00:00Z','bad','')"
    )
    conn.commit()
    bad = timer_flow.timer_audit(conn)
    report("假计时", bad)
    if not any(b["timer_code"] == "TMR-FAKE" for b in bad):
        print("!! 假计时未被拆红")
        return 1

    print("== 6. 釜态台账 ==")
    report("釜态", retort_flow.retort_states(conn))
    print("PASS")
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
