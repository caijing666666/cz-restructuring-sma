from __future__ import annotations

import argparse
import json
import os
import re
import shutil
from datetime import datetime
from pathlib import Path

import pandas as pd
import requests

try:
    from .incremental_announcement_pipeline import API_URL, TOKEN, fetch
    from .restructuring_domain import is_subject_noise
except ImportError:
    from incremental_announcement_pipeline import API_URL, TOKEN, fetch
    from restructuring_domain import is_subject_noise


ROOT = Path(__file__).resolve().parents[1]
OUTPUTS = ROOT / "outputs"
STATE_PATH = Path(os.environ.get("BACKFILL_STATE_PATH", "/var/lib/restructuring-agent/historical_backfill_state.json"))
SITE_DATA = Path(os.environ.get("SITE_DATA_DIR", "/var/www/restructuring-site/data"))
SIGNALS_PATH = OUTPUTS / "historical_early_signals.csv"
PRICE_DIR = OUTPUTS / "historical_prices"
EARLY = re.compile(r"净资产.*(?:为负|转负)|资不抵债|不能清偿到期债务|债务逾期|资产.*(?:冻结|查封)|重大诉讼|退市风险警示|实施.*风险警示|被债权人申请|申请.*(?:预重整|重整|破产清算)")
PRICE_SCHEMA_VERSION = "qfq-ohlc-v1"


def next_month(value: str) -> str:
    year, month = int(value[:4]), int(value[4:])
    month += 1
    if month == 13:
        year, month = year + 1, 1
    return f"{year:04d}{month:02d}"


def month_range(value: str) -> tuple[str, str]:
    start = value + "01"
    nxt = next_month(value)
    from datetime import date, timedelta
    end = date(int(nxt[:4]), int(nxt[4:]), 1) - timedelta(days=1)
    return start, end.strftime("%Y%m%d")


def load_state() -> dict:
    if STATE_PATH.exists():
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    return {"cursor_month": "201801", "completed_months": 0, "price_codes": 0, "started_at": datetime.now().isoformat(timespec="seconds")}


def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    temp = STATE_PATH.with_suffix(".json.tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, STATE_PATH)


def append_signals(frame: pd.DataFrame) -> int:
    titles = frame["title"].fillna("").astype(str)
    selected = frame[titles.str.contains(EARLY) & ~titles.map(is_subject_noise)].copy()
    selected["signal_type"] = selected["title"].map(lambda x: "risk_warning" if re.search(r"风险警示", x) else "application" if re.search(r"申请|债权人", x) else "financial_distress")
    existing = pd.read_csv(SIGNALS_PATH, dtype=str) if SIGNALS_PATH.exists() else pd.DataFrame()
    combined = pd.concat([existing, selected], ignore_index=True).drop_duplicates(subset=["url"], keep="last")
    OUTPUTS.mkdir(parents=True, exist_ok=True)
    combined.to_csv(SIGNALS_PATH, index=False, encoding="utf-8-sig")
    return len(selected)


def tushare_frame(api_name: str, code: str, fields: str) -> pd.DataFrame:
    if not TOKEN:
        raise RuntimeError("TUSHARE_TOKEN is required for historical price backfill")
    response = requests.post(
        API_URL,
        json={"api_name": api_name, "token": TOKEN, "params": {"ts_code": code, "start_date": "20180101", "end_date": datetime.now().strftime("%Y%m%d")}, "fields": fields},
        timeout=60,
    )
    response.raise_for_status()
    payload = response.json()
    if payload.get("code"):
        raise RuntimeError(payload.get("msg"))
    return pd.DataFrame(payload["data"]["items"], columns=payload["data"]["fields"])


def apply_qfq(daily: pd.DataFrame, factors: pd.DataFrame) -> pd.DataFrame:
    if daily.empty or factors.empty:
        raise RuntimeError("daily or adjustment-factor data is empty")
    frame = daily.merge(factors[["trade_date", "adj_factor"]], on="trade_date", how="left")
    frame["trade_date"] = frame["trade_date"].astype(str)
    frame["adj_factor"] = pd.to_numeric(frame["adj_factor"], errors="coerce")
    if frame["adj_factor"].isna().any() or (frame["adj_factor"] <= 0).any():
        raise RuntimeError("adjustment factors are incomplete")
    frame = frame.sort_values("trade_date").reset_index(drop=True)
    latest_factor = float(frame.iloc[-1]["adj_factor"])
    ratio = frame["adj_factor"] / latest_factor
    for column in ("open", "high", "low", "close"):
        frame[f"raw_{column}"] = pd.to_numeric(frame[column], errors="raise")
        frame[column] = (frame[f"raw_{column}"] * ratio).round(6)
    frame["price_adjustment"] = PRICE_SCHEMA_VERSION
    frame["adjustment_base_date"] = str(frame.iloc[-1]["trade_date"])
    return frame


def daily_prices(code: str) -> pd.DataFrame:
    daily = tushare_frame("daily", code, "ts_code,trade_date,open,high,low,close,pct_chg")
    factors = tushare_frame("adj_factor", code, "ts_code,trade_date,adj_factor")
    return apply_qfq(daily, factors)


def valid_price_file(path: Path) -> bool:
    try:
        frame = pd.read_csv(path, nrows=5)
        return bool("price_adjustment" in frame and not frame.empty and frame["price_adjustment"].eq(PRICE_SCHEMA_VERSION).all())
    except Exception:
        return False


def backfill_prices(limit: int) -> tuple[int, list[dict]]:
    events_path = OUTPUTS / "restructuring_stage_events_v3.csv"
    if not events_path.exists():
        return 0, []
    codes = sorted(pd.read_csv(events_path, dtype=str)["ts_code"].dropna().unique())
    PRICE_DIR.mkdir(parents=True, exist_ok=True)
    missing = [code for code in codes if not valid_price_file(PRICE_DIR / f"{code}.csv")][:limit]
    done, errors = 0, []
    for code in missing:
        try:
            frame = daily_prices(code)
            if len(frame) < 20:
                raise RuntimeError(f"only {len(frame)} rows")
            target = PRICE_DIR / f"{code}.csv"
            temp = target.with_suffix(".csv.tmp")
            frame.to_csv(temp, index=False, encoding="utf-8-sig")
            os.replace(temp, target)
            done += 1
        except Exception as exc:
            errors.append({"ts_code": code, "error": f"{type(exc).__name__}: {exc}"[:160]})
    return done, errors


def publish(state: dict, signal_count: int, price_errors: list[dict]) -> None:
    price_files = list(PRICE_DIR.glob("*.csv")) if PRICE_DIR.exists() else []
    valid_prices = int(sum(valid_price_file(path) for path in price_files))
    stage_summary = OUTPUTS / "restructuring_stage_summary_v3.json"
    lifecycle_companies = 0
    if stage_summary.exists():
        try:
            lifecycle_companies = int(json.loads(stage_summary.read_text(encoding="utf-8"))["coverage"]["classified_companies"])
        except Exception:
            lifecycle_companies = 0
    payload = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "status": "complete" if state["cursor_month"] > "202212" else "running",
        "cursor_month": state["cursor_month"], "completed_months": state["completed_months"],
        "early_signals": signal_count, "price_codes": valid_prices,
        "price_schema_version": PRICE_SCHEMA_VERSION, "legacy_unadjusted_files": len(price_files) - valid_prices,
        "price_errors": price_errors, "target": {"months": 60, "lifecycle_companies": lifecycle_companies},
    }
    SITE_DATA.mkdir(parents=True, exist_ok=True)
    temp = SITE_DATA / "historical_backfill_status.json.tmp"
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, SITE_DATA / "historical_backfill_status.json")


def rebuild_stage_backtest() -> None:
    try:
        from .restructuring_stage_backtest_v3 import main as rebuild
    except ImportError:
        from restructuring_stage_backtest_v3 import main as rebuild
    rebuild()
    source = OUTPUTS / "restructuring-site" / "data" / "stage_backtest_v3.json"
    target = SITE_DATA / "stage_backtest_v3.json"
    if source.resolve() == target.resolve():
        return
    temp = target.with_suffix(".json.tmp")
    shutil.copy2(source, temp)
    os.replace(temp, target)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--months", type=int, default=2)
    parser.add_argument("--price-codes", type=int, default=10)
    parser.add_argument("--status-only", action="store_true")
    args = parser.parse_args()
    status_path = SITE_DATA / "historical_backfill_status.json"
    if args.status_only and status_path.exists():
        current = json.loads(status_path.read_text(encoding="utf-8"))
        state = {
            "cursor_month": current.get("cursor_month", "201801"),
            "completed_months": int(current.get("completed_months", 0)),
            "price_codes": 0,
        }
        signals = len(pd.read_csv(SIGNALS_PATH)) if SIGNALS_PATH.exists() else int(current.get("early_signals", 0))
        publish(state, signals, [])
        print(json.dumps({"status_only": True, "cursor": state["cursor_month"]}, ensure_ascii=False))
        return
    state = load_state()
    for _ in range(args.months):
        month = state["cursor_month"]
        if month > "202212":
            break
        start, end = month_range(month)
        frame = fetch(start, end)
        append_signals(frame)
        state["cursor_month"] = next_month(month)
        state["completed_months"] += 1
        save_state(state)
    price_done, errors = backfill_prices(args.price_codes)
    if price_done:
        rebuild_stage_backtest()
    signals = len(pd.read_csv(SIGNALS_PATH)) if SIGNALS_PATH.exists() else 0
    state["price_codes"] = int(sum(valid_price_file(path) for path in PRICE_DIR.glob("*.csv"))) if PRICE_DIR.exists() else 0
    save_state(state)
    publish(state, signals, errors)
    print(json.dumps({"cursor": state["cursor_month"], "months": state["completed_months"], "early_signals": signals, "price_added": price_done, "price_total": state["price_codes"], "errors": errors}, ensure_ascii=False))


if __name__ == "__main__":
    main()
