from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / "work"
OUTPUTS = ROOT / "outputs"
SITE_DATA = Path(os.environ.get("SITE_DATA_DIR", "/var/www/restructuring-site/data"))
PYTHON = sys.executable
MAIL_TIMES = {"morning": (8, 0), "noon": (12, 50), "evening": (21, 0)}


def run_step(name: str, args: list[str], timeout: int, required: bool = False) -> dict:
    started = datetime.now()
    try:
        result = subprocess.run(args, cwd=ROOT, text=True, capture_output=True, timeout=timeout, env=os.environ.copy())
        status = "ok" if result.returncode == 0 else "error"
        record = {
            "name": name, "status": status, "seconds": round((datetime.now() - started).total_seconds(), 2),
            "returncode": result.returncode, "output": (result.stdout + "\n" + result.stderr).strip()[-1200:],
        }
        if required and result.returncode:
            raise RuntimeError(f"{name} failed: {record['output']}")
        return record
    except subprocess.TimeoutExpired as exc:
        record = {"name": name, "status": "timeout", "seconds": timeout, "returncode": None, "output": str(exc)[-1200:]}
        if required:
            raise RuntimeError(f"{name} timed out")
        return record
    except Exception as exc:
        if required:
            raise
        return {"name": name, "status": "error", "seconds": round((datetime.now() - started).total_seconds(), 2), "returncode": None, "output": f"{type(exc).__name__}: {exc}"[:1200]}


def publish(names: list[str]) -> list[str]:
    SITE_DATA.mkdir(parents=True, exist_ok=True)
    published = []
    for name in names:
        source = OUTPUTS / "restructuring-site" / "data" / name
        if not source.exists():
            continue
        target = SITE_DATA / name
        temp = target.with_suffix(target.suffix + ".pipeline-tmp")
        shutil.copy2(source, temp)
        os.replace(temp, target)
        published.append(name)
    return published


def json_timestamp(name: str) -> str | None:
    path = SITE_DATA / name
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("generated_at")
    except Exception:
        return None


def validate_result(step: dict, name: str, predicate, message: str) -> None:
    if step["status"] != "ok":
        return
    try:
        payload = json.loads((SITE_DATA / name).read_text(encoding="utf-8"))
        if not predicate(payload):
            step["status"] = "error"
            step["output"] = f"{step['output']}\nvalidation: {message}"[-1200:]
    except Exception as exc:
        step["status"] = "error"
        step["output"] = f"{step['output']}\nvalidation: {type(exc).__name__}: {exc}"[-1200:]
def atomic_health(payload: dict) -> None:
    public_payload = {
        "generated_at": payload.get("generated_at"),
        "period": payload.get("period"),
        "status": payload.get("status"),
        "duration_seconds": payload.get("duration_seconds"),
        "steps": [
            {"name": step.get("name"), "status": step.get("status"), "seconds": step.get("seconds")}
            for step in payload.get("steps", [])
        ],
        "data_freshness": payload.get("data_freshness", {}),
    }
    target = SITE_DATA / "pipeline_health.json"
    temp = target.with_suffix(".json.tmp")
    temp.write_text(json.dumps(public_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, target)


def main() -> None:
    period = sys.argv[1] if len(sys.argv) > 1 else "manual"
    started = datetime.now()
    steps = []
    steps.append(run_step("announcement_discovery", [PYTHON, str(WORK / "incremental_announcement_pipeline.py"), "--lookback-days", "10"], 150))
    steps.append(run_step("pdf_intelligence", [PYTHON, str(WORK / "restructuring_intelligence.py"), "--incremental"], 600))
    if steps[-1]["status"] == "ok":
        terms_step = run_step("terms_extraction", [PYTHON, str(WORK / "restructuring_terms.py")], 120)
        steps.append(terms_step)
        universe_step = run_step("lifecycle_universe", [PYTHON, str(WORK / "site_tools" / "export_timing_universe.py")], 60)
        steps.append(universe_step)
        if universe_step["status"] == "ok":
            published = publish(["intelligence.json", "timing_universe.json"])
            steps.append({"name": "core_data_publish", "status": "ok", "seconds": 0, "returncode": 0, "output": ",".join(published)})
        if terms_step["status"] == "ok" and universe_step["status"] == "ok":
            store_step = run_step("research_store", [PYTHON, str(WORK / "research_store.py"), "sync"], 120)
            steps.append(store_step)
        else:
            store_step = {"name": "research_store", "status": "skipped", "seconds": 0, "returncode": 0, "output": "upstream unavailable"}
            steps.append(store_step)
        if store_step["status"] == "ok":
            steps.append(run_step("human_review_queue", [PYTHON, str(WORK / "review_queue.py")], 60))
        else:
            steps.append({"name": "human_review_queue", "status": "skipped", "seconds": 0, "returncode": 0, "output": "research store unavailable"})
    if os.environ.get("PIPELINE_SKIP_AI") == "1":
        steps.append({"name": "minimax_research", "status": "skipped", "seconds": 0, "returncode": 0, "output": "test mode"})
    else:
        steps.append(run_step("minimax_research", [PYTHON, str(WORK / "minimax_portfolio_agent.py")], 240))
        validate_result(steps[-1], "ai_decision.json", lambda x: x.get("status") in {"active", "deterministic"}, "research agent unavailable")
    steps.append(run_step("daily_price_sync", [PYTHON, str(WORK / "historical_backfill.py"), "--lookback-days", "7"], 120))
    steps.append(run_step("dynamic_timing", [PYTHON, str(WORK / "timing_signal_engine.py")], 120))
    validate_result(steps[-1], "timing_signals.json", lambda x: len(x.get("signals", [])) > 0 and len(x.get("errors", [])) <= max(2, len(x.get("signals", [])) // 10), "timing signal count/error threshold failed")
    steps.append(run_step("position_protocol", [PYTHON, str(WORK / "position_protocol.py")], 60))
    validate_result(steps[-1], "position_protocol.json", lambda x: len(x.get("projects", [])) > 0 and x.get("mode") == "human-approved-research-protocol", "position protocol unavailable")
    steps.append(run_step("sma_live_tracker", [PYTHON, str(WORK / "sma_live_tracker.py")], 60))
    validate_result(steps[-1], "sma_live_tracker.json", lambda x: "summary" in x and "paper_portfolio" in x, "sma live tracker unavailable")
    steps.append(run_step("zhipu_sma_analyst", [PYTHON, str(WORK / "zhipu_sma_analyst.py")], 120))
    validate_result(steps[-1], "zhipu_ai_brief.json", lambda x: "stock_reviews" in x, "zhipu analyst unavailable")
    if period in {"morning", "manual"}:
        steps.append(run_step("sma_portfolio_backtest", [PYTHON, str(WORK / "sma_portfolio_backtest.py")], 180))
        validate_result(steps[-1], "sma_backtest.json", lambda x: "strategies" in x and "sma_core" in x["strategies"], "sma backtest unavailable")
    steps.append(run_step("learning_ledger", [PYTHON, str(WORK / "learning_loop.py")], 60))
    atomic_health({
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "period": period, "status": "running",
        "duration_seconds": round((datetime.now() - started).total_seconds(), 2), "steps": steps,
        "data_freshness": {name: json_timestamp(name) for name in ["intelligence.json", "restructuring_terms.json", "research_store_summary.json", "review_queue.json", "ai_decision.json", "timing_signals.json", "position_protocol.json", "learning_summary.json"]},
    })
    steps.append(run_step("daily_review", [PYTHON, str(WORK / "daily_agent_review.py"), period], 240))
    validate_result(steps[-1], "daily_review.json", lambda x: x.get("status") in {"active", "deterministic", "degraded"}, "daily review unavailable")

    health = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "period": period,
        "status": "healthy" if all(x["status"] in {"ok", "skipped"} for x in steps) else "degraded",
        "duration_seconds": round((datetime.now() - started).total_seconds(), 2), "steps": steps,
        "data_freshness": {name: json_timestamp(name) for name in ["intelligence.json", "restructuring_terms.json", "research_store_summary.json", "review_queue.json", "ai_decision.json", "timing_signals.json", "position_protocol.json", "sma_live_tracker.json", "sma_backtest.json", "zhipu_ai_brief.json", "learning_summary.json", "daily_review.json"]},
    }
    atomic_health(health)
    if period in MAIL_TIMES:
        hour, minute = MAIL_TIMES[period]
        now = datetime.now()
        target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        delay = (target - now).total_seconds()
        if 0 < delay <= 600:
            time.sleep(delay)
            health["steps"].append({"name": "email_schedule_wait", "status": "ok", "seconds": round(delay, 2), "returncode": 0, "output": target.strftime("%H:%M:%S")})
    mail = ({"name": "email_report", "status": "skipped", "seconds": 0, "returncode": 0, "output": "test mode"}
            if os.environ.get("PIPELINE_SKIP_MAIL") == "1" else run_step("email_report", [PYTHON, str(WORK / "aliyun_email_report.py"), period], 90))
    health["steps"].append(mail)
    health["status"] = "healthy" if all(x["status"] in {"ok", "skipped"} for x in health["steps"]) else "degraded"
    health["duration_seconds"] = round((datetime.now() - started).total_seconds(), 2)
    atomic_health(health)
    print(json.dumps({"status": health["status"], "period": period, "duration_seconds": health["duration_seconds"], "steps": {x["name"]: x["status"] for x in health["steps"]}}, ensure_ascii=False))
    if mail["status"] not in {"ok", "skipped"}:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
