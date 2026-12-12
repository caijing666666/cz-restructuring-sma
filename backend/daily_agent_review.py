from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import requests


DATA_DIR = Path(os.environ.get("SITE_DATA_DIR", "/var/www/restructuring-site/data"))
DB_PATH = Path(os.environ.get("LEARNING_DB_PATH", "/var/lib/restructuring-agent/learning.db"))
API_URL = os.environ.get("MINIMAX_API_URL", "https://api.minimaxi.com/v1/chat/completions")
MODEL = os.environ.get("MINIMAX_MODEL", "MiniMax-M2.7")
STRATEGY_VERSION = "lifecycle-research-v4-qfq"
PRICE_SCHEMA_VERSION = "qfq-daily-ohlc-v1"
CRITICAL = {"否决风险", "结果期风险", "价格风险", "高优先研究"}


def load(name: str, default=None):
    path = DATA_DIR / name
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def latest_runs(db: sqlite3.Connection, limit=3) -> list[str]:
    return [x[0] for x in db.execute(
        "SELECT run_id FROM runs WHERE strategy_version=? ORDER BY generated_at DESC LIMIT ?",
        (STRATEGY_VERSION, limit),
    ).fetchall()]


def snapshots(db: sqlite3.Connection, run_id: str) -> dict[str, dict]:
    columns = ["id", "generated_at", "ts_code", "name", "stage", "signal", "certainty_score", "odds_score", "price", "reason"]
    rows = db.execute(f"SELECT {','.join(columns)} FROM signal_snapshots WHERE run_id=?", (run_id,)).fetchall()
    return {row[2]: dict(zip(columns, row)) for row in rows}


def build_evidence(period: str) -> dict:
    db = sqlite3.connect(DB_PATH)
    try:
        runs = latest_runs(db, 4)
        current = snapshots(db, runs[0]) if runs else {}
        previous = snapshots(db, runs[1]) if len(runs) > 1 else {}
        changes = []
        for code, row in current.items():
            old = previous.get(code)
            if not old:
                changes.append({"type": "new", **row})
            elif old["signal"] != row["signal"] or old["stage"] != row["stage"]:
                changes.append({"type": "changed", "previous_signal": old["signal"], "previous_stage": old["stage"], **row})
        disappeared = [{"type": "removed", **row} for code, row in previous.items() if code not in current]
        today = datetime.now().strftime("%Y-%m-%d")
        feedback = [dict(zip(["ts_code", "decision", "note", "created_at"], row)) for row in db.execute(
            "SELECT ts_code,decision,note,created_at FROM feedback WHERE created_at LIKE ? ORDER BY id", (today + "%",)
        ).fetchall()]
        outcomes = [dict(zip(["signal", "horizon", "sample", "avg_return", "win_rate", "avg_drawdown"], row)) for row in db.execute(
            """SELECT s.signal,o.horizon,COUNT(*),AVG(o.return_rate),AVG(CASE WHEN o.return_rate>0 THEN 1.0 ELSE 0 END),AVG(o.max_drawdown)
            FROM research_outcomes o JOIN signal_snapshots s ON s.id=o.snapshot_id
            JOIN runs r ON r.run_id=s.run_id
            WHERE o.data_version=? AND r.strategy_version=? GROUP BY s.signal,o.horizon""",
            (PRICE_SCHEMA_VERSION, STRATEGY_VERSION),
        ).fetchall()]
    finally:
        db.close()
    timing = load("timing_signals.json", {"summary": {}, "signals": [], "errors": []})
    ai = load("ai_decision.json", {"status": "missing", "actions": []})
    pipeline = load("pipeline_health.json", {"status": "unknown", "steps": []})
    ai_by_code = {x["ts_code"]: x for x in ai.get("actions", [])}
    conflicts = []
    for code, row in current.items():
        action = ai_by_code.get(code)
        if not action:
            continue
        ai_decision = action.get("decision", "")
        rule_signal = row["signal"]
        conflict = (rule_signal in {"否决风险", "结果期风险", "价格风险"} and ai_decision == "重点研究") or (rule_signal in {"高优先研究", "次优先研究"} and ai_decision == "排除")
        if conflict:
            conflicts.append({"ts_code": code, "name": row["name"], "rule_signal": rule_signal, "ai_decision": ai_decision, "ai_reason": action.get("reason", "")})
    critical_changes = [x for x in changes if x.get("signal") in CRITICAL or x.get("stage") == "99_failure"]
    return {
        "date": datetime.now().strftime("%Y-%m-%d"), "period": period, "run_ids": runs,
        "signal_summary": timing.get("summary", {}), "changes": changes, "disappeared": disappeared,
        "critical_changes": critical_changes, "human_feedback": feedback,
        "outcome_stats": outcomes, "ai_rule_conflicts": conflicts,
        "data_quality": {"pipeline_status": pipeline.get("status"), "timing_errors": len(timing.get("errors", [])), "ai_status": ai.get("status"), "pipeline_steps": {x.get("name"): x.get("status") for x in pipeline.get("steps", [])}},
    }


def parse_json(content: str) -> dict:
    content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content.strip(), flags=re.I)
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", content, re.S)
        if not match:
            raise
        return json.loads(match.group(0))


def ai_review(evidence: dict) -> tuple[dict, dict]:
    prompt = {
        "role": "你是破产重整研究Agent的每日复盘审计员。只依据输入数据，不编造事实，不用未来数据，不输出交易指令。",
        "requirements": [
            "区分规则信号、AI判断和人工反馈", "明确今天新增、改变和失败的判断", "发现AI与规则冲突时优先风险约束",
            "样本不足时必须说明，不得建议修改阈值", "给出明日最多5项可验证观察任务",
        ],
        "output_schema": {"headline": "一句话结论", "what_changed": ["变化"], "what_worked": ["有效之处"], "what_failed": ["问题"], "rule_adjustment": "保持|观察|建议评审", "rule_reason": "原因", "tomorrow_watch": ["明日任务"], "risk_note": "风险说明"},
        "evidence": evidence,
    }
    response = requests.post(
        API_URL, headers={"Authorization": f"Bearer {os.environ['MINIMAX_API_KEY']}", "Content-Type": "application/json"},
        json={"model": MODEL, "messages": [{"role": "system", "content": "严格输出单个JSON对象，不要Markdown，不要输出思考过程。"}, {"role": "user", "content": json.dumps(prompt, ensure_ascii=False)}], "temperature": 0.1, "max_tokens": 3500}, timeout=180,
    )
    response.raise_for_status()
    payload = response.json()
    message = payload["choices"][0]["message"]
    content = message.get("content") or message.get("reasoning_content") or ""
    return parse_json(content), payload.get("usage", {})


def atomic(payload: dict) -> None:
    target = DATA_DIR / "daily_review.json"
    temp = target.with_suffix(".json.tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, target)


def main() -> None:
    period = sys.argv[1] if len(sys.argv) > 1 else "manual"
    evidence = build_evidence(period)
    reflection = {
        "headline": "等待晚间AI复盘" if period != "evening" else "AI复盘暂不可用",
        "what_changed": [f"本轮信号变化 {len(evidence['changes'])} 项"], "what_worked": [], "what_failed": [],
        "rule_adjustment": "保持", "rule_reason": "尚未积累足够的5/20/60日结果，不自动修改阈值。",
        "tomorrow_watch": [x.get("name", x.get("ts_code")) for x in evidence["critical_changes"][:5]], "risk_note": "系统仅提供研究排序与证据复核。",
    }
    status, usage, error = "deterministic", {}, ""
    if period == "evening" or os.environ.get("DAILY_REVIEW_FORCE_AI") == "1":
        try:
            reflection, usage = ai_review(evidence)
            status = "active"
        except Exception as exc:
            status, error = "degraded", f"{type(exc).__name__}: {exc}"[:300]
    payload = {"generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "model": MODEL, "status": status, "error": error, "usage": usage, "evidence": evidence, "reflection": reflection}
    atomic(payload)
    print(json.dumps({"status": status, "changes": len(evidence["changes"]), "critical": len(evidence["critical_changes"]), "conflicts": len(evidence["ai_rule_conflicts"]), "usage": usage}, ensure_ascii=False))


if __name__ == "__main__":
    main()
