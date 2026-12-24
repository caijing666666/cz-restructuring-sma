from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
import requests


ROOT = Path(__file__).resolve().parents[1]
OUTPUTS = ROOT / "outputs"
PRICE_DIR_V2 = OUTPUTS / "historical_prices_v2"
BENCH_DIR = OUTPUTS / "benchmarks"
SITE_DATA = Path(os.environ.get("SITE_DATA_DIR", "/var/www/restructuring-research/data"))
TUSHARE_URL = os.environ.get("TUSHARE_URL", "https://api.tushare.pro")
TOKEN = os.environ.get("TUSHARE_TOKEN", "")
PRICE_SCHEMA_VERSION = "qfq-ohlcv-v2"


def ts_call(api_name: str, params: dict, fields: str) -> pd.DataFrame:
    if not TOKEN:
        raise RuntimeError("TUSHARE_TOKEN is required")
    r = requests.post(
        TUSHARE_URL,
        json={"api_name": api_name, "token": TOKEN, "params": params, "fields": fields},
        timeout=30,
    )
    r.raise_for_status()
    j = r.json()
    if j.get("code") != 0:
        raise RuntimeError(j.get("msg") or f"Tushare error {j.get('code')}")
    return pd.DataFrame(j["data"]["items"], columns=j["data"]["fields"])


def update_benchmarks(start_date: str, end_date: str) -> dict:
    BENCH_DIR.mkdir(parents=True, exist_ok=True)
    res = {}
    for code in ("000300.SH", "000852.SH"):
        try:
            fresh = ts_call(
                "index_daily",
                {"ts_code": code, "start_date": start_date, "end_date": end_date},
                "ts_code,trade_date,open,high,low,close,pct_chg,vol,amount",
            )
            if fresh.empty:
                res[code] = "empty"
                continue
            target = BENCH_DIR / f"{code}.csv"
            if target.exists():
                old = pd.read_csv(target, dtype={"trade_date": str})
                merged = pd.concat([old, fresh], ignore_index=True)
            else:
                merged = fresh
            merged["trade_date"] = merged["trade_date"].astype(str)
            merged = merged.drop_duplicates(subset=["trade_date"], keep="last").sort_values("trade_date")
            tmp = target.with_suffix(".csv.tmp")
            merged.to_csv(tmp, index=False, encoding="utf-8-sig")
            os.replace(tmp, target)
            res[code] = f"ok:{merged['trade_date'].max()}"
        except Exception as e:
            res[code] = f"err:{str(e)[:80]}"
    return res


def append_bars_with_exact_qfq(csv_path: Path, new_rows: pd.DataFrame) -> str:
    """Append daily OHLCV rows and maintain exact qfq adjustment via pre_close / prev_close ratio (no adj_factor API needed!)."""
    new_rows = new_rows.sort_values("trade_date").reset_index(drop=True)
    for col in ("open", "high", "low", "close", "pre_close", "pct_chg", "vol", "amount"):
        new_rows[col] = pd.to_numeric(new_rows[col], errors="coerce")

    if csv_path.exists() and csv_path.stat().st_size > 200:
        df = pd.read_csv(csv_path, dtype={"trade_date": str})
        if df.empty:
            return "empty_old"
        df = df.sort_values("trade_date").reset_index(drop=True)
        max_old = str(df["trade_date"].max())
        newer = new_rows[new_rows["trade_date"] > max_old].copy()
        if newer.empty:
            return "up_to_date"

        # Ensure raw_* columns exist
        for col in ("open", "high", "low", "close", "pre_close"):
            if f"raw_{col}" not in df.columns:
                df[f"raw_{col}"] = pd.to_numeric(df[col], errors="coerce")
            df[col] = pd.to_numeric(df[col], errors="coerce")
            df[f"raw_{col}"] = pd.to_numeric(df[f"raw_{col}"], errors="coerce")

        prev_raw_close = float(df.iloc[-1]["raw_close"])
        last_adj = float(df.iloc[-1]["adj_factor"]) if "adj_factor" in df.columns and pd.notna(df.iloc[-1]["adj_factor"]) else 1.0
        appended_records = []

        for _, r in newer.iterrows():
            raw_pre = float(r["pre_close"]) if pd.notna(r["pre_close"]) and r["pre_close"] > 0 else prev_raw_close
            # Detect ex-rights / dividend / capital conversion event cleanly from exchange pre_close
            if prev_raw_close > 0 and abs(raw_pre - prev_raw_close) / prev_raw_close > 0.002:
                ratio = raw_pre / prev_raw_close
                for col in ("open", "high", "low", "close", "pre_close"):
                    df[col] = (df[col] * ratio).round(6)
                for rec in appended_records:
                    for col in ("open", "high", "low", "close", "pre_close"):
                        rec[col] = round(rec[col] * ratio, 6)
                last_adj = round(last_adj / max(ratio, 1e-6), 6)
            rec = {
                "ts_code": str(r["ts_code"]),
                "trade_date": str(r["trade_date"]),
                "open": round(float(r["open"]), 6),
                "high": round(float(r["high"]), 6),
                "low": round(float(r["low"]), 6),
                "close": round(float(r["close"]), 6),
                "pre_close": round(raw_pre, 6),
                "pct_chg": round(float(r["pct_chg"]), 4) if pd.notna(r["pct_chg"]) else 0.0,
                "vol": float(r["vol"]) if pd.notna(r["vol"]) else 0.0,
                "amount": float(r["amount"]) if pd.notna(r["amount"]) else 0.0,
                "adj_factor": last_adj,
                "raw_open": round(float(r["open"]), 6),
                "raw_high": round(float(r["high"]), 6),
                "raw_low": round(float(r["low"]), 6),
                "raw_close": round(float(r["close"]), 6),
                "raw_pre_close": round(raw_pre, 6),
                "price_adjustment": PRICE_SCHEMA_VERSION,
                "adjustment_base_date": str(newer.iloc[-1]["trade_date"]),
            }
            appended_records.append(rec)
            prev_raw_close = float(r["close"])

        df["adjustment_base_date"] = str(newer.iloc[-1]["trade_date"])
        df["price_adjustment"] = PRICE_SCHEMA_VERSION
        merged = pd.concat([df, pd.DataFrame(appended_records)], ignore_index=True)
        merged = merged.drop_duplicates(subset=["trade_date"], keep="last").sort_values("trade_date")
        tmp = csv_path.with_suffix(".csv.tmp")
        merged.to_csv(tmp, index=False, encoding="utf-8-sig")
        os.replace(tmp, csv_path)
        return "updated"

    # New stock file (initialize from recent daily bars)
    out = new_rows.copy()
    for col in ("open", "high", "low", "close", "pre_close"):
        out[f"raw_{col}"] = out[col].round(6)
        out[col] = out[col].round(6)
    out["adj_factor"] = 1.0
    out["price_adjustment"] = PRICE_SCHEMA_VERSION
    out["adjustment_base_date"] = str(out.iloc[-1]["trade_date"])
    tmp = csv_path.with_suffix(".csv.tmp")
    out.to_csv(tmp, index=False, encoding="utf-8-sig")
    os.replace(tmp, csv_path)
    return "created"


def main() -> None:
    parser = argparse.ArgumentParser(description="Bulk 1-call-per-day Tushare daily incremental updater (zero adj_factor calls)")
    parser.add_argument("--months", type=int, default=0)
    parser.add_argument("--price-codes", type=int, default=500)
    parser.add_argument("--lookback-days", type=int, default=20)
    args = parser.parse_args()

    PRICE_DIR_V2.mkdir(parents=True, exist_ok=True)
    end_dt = datetime.now()
    start_dt = end_dt - timedelta(days=args.lookback_days)
    start_str, end_str = start_dt.strftime("%Y%m%d"), end_dt.strftime("%Y%m%d")

    # 1. Update benchmarks (2 calls total)
    bench_results = update_benchmarks(start_str, end_str)

    # 2. Target universe: all existing historical_prices_v2 CSVs + active intelligence.json stocks
    code_set = {p.stem for p in PRICE_DIR_V2.glob("*.csv")}
    intel_path = SITE_DATA / "intelligence.json"
    if intel_path.exists():
        try:
            for o in json.loads(intel_path.read_text(encoding="utf-8")).get("opportunities", []):
                if o.get("ts_code"):
                    code_set.add(str(o["ts_code"]))
        except Exception:
            pass

    # 3. Fetch market-wide daily bars by trade_date (1 API call per trading day = ALL 5,500 A-shares!)
    daily_frames = []
    cur = start_dt
    dates_fetched = 0
    while cur <= end_dt:
        if cur.weekday() < 5:
            td = cur.strftime("%Y%m%d")
            try:
                df = ts_call(
                    "daily",
                    {"trade_date": td},
                    "ts_code,trade_date,open,high,low,close,pre_close,pct_chg,vol,amount",
                )
                if not df.empty:
                    sub = df[df["ts_code"].isin(code_set)]
                    if not sub.empty:
                        daily_frames.append(sub)
                    dates_fetched += 1
            except Exception:
                pass
        cur += timedelta(days=1)

    updated, created, up_to_date, errors = 0, 0, 0, []
    if daily_frames:
        all_new = pd.concat(daily_frames, ignore_index=True)
        for code, grp in all_new.groupby("ts_code"):
            try:
                st = append_bars_with_exact_qfq(PRICE_DIR_V2 / f"{code}.csv", grp)
                if st == "updated":
                    updated += 1
                elif st == "created":
                    created += 1
                elif st == "up_to_date":
                    up_to_date += 1
            except Exception as e:
                errors.append({"ts_code": str(code), "error": str(e)[:120]})

    total_files = len(list(PRICE_DIR_V2.glob("*.csv")))
    payload = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "status": "complete",
        "source": "tushare-daily-bulk-exact-qfq",
        "trading_days_fetched": dates_fetched,
        "price_codes": total_files,
        "price_schema_version": PRICE_SCHEMA_VERSION,
        "updated": updated,
        "created": created,
        "up_to_date": up_to_date,
        "benchmarks": bench_results,
        "price_errors": errors[:10],
        "target": {"lifecycle_companies": len(code_set)},
    }
    SITE_DATA.mkdir(parents=True, exist_ok=True)
    tmp = SITE_DATA / "historical_backfill_status.json.tmp"
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    os.replace(tmp, SITE_DATA / "historical_backfill_status.json")
    print(json.dumps(payload, ensure_ascii=False))


if __name__ == "__main__":
    main()
