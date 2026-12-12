from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

try:
    from .restructuring_domain import STAGE_LABELS, infer_stage, is_subject_noise
except ImportError:
    from restructuring_domain import STAGE_LABELS, infer_stage, is_subject_noise


ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "work" / "cache"
OUTPUTS = ROOT / "outputs"

STAGE_ORDER = [
    "01_distress", "02_risk_warning", "03_application", "04_pre_restructuring", "05_investor",
    "06_court_acceptance", "07_creditor_vote", "08_plan_approval", "09_capital_conversion",
    "10_execution", "11_risk_removed", "99_failure",
]
VALID_PRICE_SCHEMAS = {"qfq-ohlc-v1", "qfq-ohlcv-v2"}
PRICE_SCHEMA_VERSION = "qfq-ohlcv-v2"
HORIZONS = (5, 20, 60, 120)
BACKTEST_COLUMNS = [
    "ts_code", "name", "ann_date", "stage", "stage_label", "title", "company_outcome",
    "next_stage_date", "entry_date", "entry_price", "max_upside_to_next_stage",
    "max_drawdown_to_next_stage", "trading_days_to_next_stage",
    *[f"ret_{horizon}d" for horizon in HORIZONS],
]


def classify(title: str) -> tuple[str, str] | None:
    title = str(title or "")
    if is_subject_noise(title):
        return None
    stage = infer_stage(title)
    return (stage, STAGE_LABELS.get(stage, stage)) if stage != "other" else None


def normalize_code(value) -> str | None:
    raw = str(value).split(".")[0].zfill(6)
    if not re.fullmatch(r"\d{6}", raw):
        return None
    if raw.startswith(("6", "9")):
        return f"{raw}.SH"
    if raw.startswith(("0", "2", "3")):
        return f"{raw}.SZ"
    if raw.startswith(("4", "8")):
        return f"{raw}.BJ"
    return None


def build_stage_events() -> pd.DataFrame:
    candidates = pd.read_csv(OUTPUTS / "restructuring_candidates_8y.csv", dtype=str)
    candidates["ts_code"] = candidates["ts_code"].map(normalize_code)
    candidates = candidates.dropna(subset=["ts_code", "ann_date", "title"])
    classified = candidates["title"].map(classify)
    candidates = candidates[classified.notna()].copy()
    candidates[["stage", "stage_label"]] = pd.DataFrame(classified[classified.notna()].tolist(), index=candidates.index)
    candidates = candidates.drop_duplicates(subset=["ts_code", "ann_date", "stage", "title"])
    candidates = candidates.sort_values(["ts_code", "ann_date", "stage"])
    candidates["company_outcome"] = "unresolved"
    for code, group in candidates.groupby("ts_code"):
        stages = set(group["stage"])
        outcome = "failure" if "99_failure" in stages else "success" if stages & {"10_execution", "11_risk_removed"} else "unresolved"
        candidates.loc[group.index, "company_outcome"] = outcome
    return candidates


def load_prices() -> pd.DataFrame:
    paths = sorted(CACHE.glob("daily_events_*.parquet"), key=lambda p: p.stat().st_size, reverse=True)
    pieces = [pd.read_parquet(paths[0])] if paths else []
    covered = set(pieces[0]["ts_code"].astype(str)) if pieces else set()
    for path in CACHE.glob("daily_*.parquet"):
        try:
            code = path.name.split("daily_", 1)[1].split("_20", 1)[0]
            if code in covered:
                continue
            frame = pd.read_parquet(path)
            pieces.append(frame)
            covered.add(code)
        except Exception:
            continue
    for folder_name in ("historical_prices_v2", "historical_prices"):
        price_dir = OUTPUTS / folder_name
        for path in price_dir.glob("*.csv") if price_dir.exists() else []:
            try:
                pieces.append(pd.read_csv(path, dtype={"trade_date": str}))
            except Exception:
                continue
    valid, excluded = [], 0
    for frame in pieces:
        if "price_adjustment" not in frame or frame.empty or not frame["price_adjustment"].isin(VALID_PRICE_SCHEMAS).all():
            excluded += 1
            continue
        valid.append(frame)
    if not valid:
        empty = pd.DataFrame()
        empty.attrs["excluded_unadjusted_files"] = excluded
        return empty
    prices = pd.concat(valid, ignore_index=True)
    prices["trade_date"] = prices["trade_date"].astype(str)
    prices = prices.drop_duplicates(subset=["ts_code", "trade_date"], keep="last").sort_values(["ts_code", "trade_date"])
    prices.attrs["excluded_unadjusted_files"] = excluded
    return prices


def event_return(group: pd.DataFrame, ann_date: str, next_stage_date: str | None) -> dict | None:
    dates = group["trade_date"].to_numpy()
    entry_idx = int(np.searchsorted(dates, str(ann_date), side="right"))
    if entry_idx >= len(group):
        return None
    entry = group.iloc[entry_idx]
    entry_price = float(entry["open"])
    if entry_price <= 0:
        return None
    end_idx = min(len(group) - 1, entry_idx + 120)
    if next_stage_date:
        next_idx = int(np.searchsorted(dates, str(next_stage_date), side="left"))
        if next_idx > entry_idx:
            end_idx = min(end_idx, next_idx)
    window = group.iloc[entry_idx:end_idx + 1]
    row = {
        "entry_date": str(entry["trade_date"]), "entry_price": entry_price,
        "max_upside_to_next_stage": float(window["high"].max()) / entry_price - 1,
        "max_drawdown_to_next_stage": float(window["low"].min()) / entry_price - 1,
        "trading_days_to_next_stage": int(len(window) - 1),
    }
    for horizon in HORIZONS:
        idx = entry_idx + horizon
        row[f"ret_{horizon}d"] = float(group.iloc[idx]["close"]) / entry_price - 1 if idx < len(group) else np.nan
    return row


def run_backtest(events: pd.DataFrame, prices: pd.DataFrame) -> pd.DataFrame:
    if prices.empty or "ts_code" not in prices:
        return pd.DataFrame(columns=BACKTEST_COLUMNS)
    price_groups = {code: group.reset_index(drop=True) for code, group in prices.groupby("ts_code")}
    rows = []
    for code, company in events.groupby("ts_code"):
        if code not in price_groups:
            continue
        milestones = company.sort_values("ann_date").drop_duplicates(subset=["stage"], keep="first").reset_index(drop=True)
        for index, event in milestones.iterrows():
            next_date = str(milestones.iloc[index + 1]["ann_date"]) if index + 1 < len(milestones) else None
            stats = event_return(price_groups[code], str(event["ann_date"]), next_date)
            if not stats:
                continue
            rows.append({
                "ts_code": code, "name": event.get("name", ""), "ann_date": event["ann_date"],
                "stage": event["stage"], "stage_label": event["stage_label"], "title": event["title"],
                "company_outcome": event["company_outcome"], "next_stage_date": next_date, **stats,
            })
    return pd.DataFrame(rows, columns=BACKTEST_COLUMNS)


def summarize(events: pd.DataFrame, trades: pd.DataFrame, excluded_unadjusted_files: int = 0) -> dict:
    stage_order = STAGE_ORDER
    rows = []
    for stage in stage_order:
        group = trades[trades["stage"] == stage] if "stage" in trades else pd.DataFrame()
        if group.empty:
            continue
        event_group = events[events["stage"] == stage]
        row = {
            "stage": stage, "stage_label": group.iloc[0]["stage_label"],
            "event_companies": int(event_group["ts_code"].nunique()), "priced_companies": int(group["ts_code"].nunique()),
            "success_companies": int(event_group[event_group["company_outcome"] == "success"]["ts_code"].nunique()),
            "failure_companies": int(event_group[event_group["company_outcome"] == "failure"]["ts_code"].nunique()),
            "median_max_upside": float(group["max_upside_to_next_stage"].median()),
            "median_max_drawdown": float(group["max_drawdown_to_next_stage"].median()),
            "median_days_to_next_stage": float(group["trading_days_to_next_stage"].median()),
        }
        for horizon in HORIZONS:
            values = group[f"ret_{horizon}d"].dropna()
            row[f"n_{horizon}d"] = int(len(values))
            row[f"median_ret_{horizon}d"] = float(values.median()) if len(values) else None
            row[f"win_rate_{horizon}d"] = float((values > 0).mean()) if len(values) else None
            row[f"hit_50_rate_{horizon}d"] = float((values >= 0.50).mean()) if len(values) else None
        row["by_outcome"] = {}
        for outcome in ("success", "failure", "unresolved"):
            subset = group[group["company_outcome"] == outcome]
            values = subset["ret_20d"].dropna()
            row["by_outcome"][outcome] = {
                "n": int(len(values)),
                "median_ret_20d": float(values.median()) if len(values) else None,
                "win_rate_20d": float((values > 0).mean()) if len(values) else None,
                "median_max_upside": float(subset["max_upside_to_next_stage"].median()) if len(subset) else None,
                "median_max_drawdown": float(subset["max_drawdown_to_next_stage"].median()) if len(subset) else None,
            }
        rows.append(row)
    outcomes = events.groupby("company_outcome")["ts_code"].nunique().to_dict()
    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "model_version": "lifecycle-stage-v4-qfq", "history_range": [str(events["ann_date"].min()), str(events["ann_date"].max())],
        "coverage": {
            "classified_events": int(len(events)), "classified_companies": int(events["ts_code"].nunique()),
            "priced_events": int(len(trades)), "priced_companies": int(trades["ts_code"].nunique()),
            "outcomes": {k: int(v) for k, v in outcomes.items()},
            "price_schema_version": PRICE_SCHEMA_VERSION,
            "excluded_unadjusted_files": int(excluded_unadjusted_files),
            "limitation": "早期财务恶化与风险警示在2018-2022候选公告库中覆盖不完整；收益统计只纳入带明确前复权版本的行情。",
        },
        "stages": rows,
    }


def main() -> None:
    events = build_stage_events()
    prices = load_prices()
    trades = run_backtest(events, prices)
    summary = summarize(events, trades, int(prices.attrs.get("excluded_unadjusted_files", 0)))
    events.to_csv(OUTPUTS / "restructuring_stage_events_v3.csv", index=False, encoding="utf-8-sig")
    trades.to_csv(OUTPUTS / "restructuring_stage_backtest_v3.csv", index=False, encoding="utf-8-sig")
    (OUTPUTS / "restructuring_stage_summary_v3.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    site_target = OUTPUTS / "restructuring-site" / "data" / "stage_backtest_v3.json"
    site_target.parent.mkdir(parents=True, exist_ok=True)
    site_target.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary["coverage"], ensure_ascii=False, indent=2))
    if summary["stages"]:
        print(pd.DataFrame(summary["stages"])[["stage", "stage_label", "event_companies", "priced_companies", "median_ret_20d", "median_max_upside", "median_max_drawdown"]].to_string(index=False))


if __name__ == "__main__":
    main()
