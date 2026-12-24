from __future__ import annotations

import argparse
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

import pandas as pd
import requests


ROOT = Path(__file__).resolve().parents[1]
OUTPUTS = ROOT / "outputs"
PRICE_DIR_V2 = OUTPUTS / "historical_prices_v2"
BENCH_DIR = OUTPUTS / "benchmarks"
SITE_DATA = Path(os.environ.get("SITE_DATA_DIR", "/var/www/restructuring-research/data"))
PRICE_SCHEMA_VERSION = "qfq-ohlcv-v2"


def to_tx_symbol(ts_code: str) -> str:
    num, mkt = ts_code.split(".")
    return f"{mkt.lower()}{num}"


def fetch_tencent_qfq_days(ts_code: str, days: int = 30) -> pd.DataFrame:
    sym = to_tx_symbol(ts_code)
    url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={sym},day,,,{days},qfq"
    r = requests.get(url, timeout=15)
    r.raise_for_status()
    payload = r.json()
    node = (payload.get("data") or {}).get(sym) or {}
    raw_bars = node.get("qfqday") or node.get("day") or []
    rows = []
    prev_close = None
    for row in raw_bars:
        if len(row) < 6:
            continue
        td = str(row[0]).replace("-", "")
        o, c, h, l, vol_hands = float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5])
        if c <= 0:
            continue
        pct = round((c / prev_close - 1.0) * 100.0, 4) if prev_close and prev_close > 0 else 0.0
        prev_close = c
        amt_k = round(vol_hands * 100.0 * ((o + c + h + l) / 4.0) / 1000.0, 3)
        rows.append({
            "ts_code": ts_code,
            "trade_date": td,
            "open": round(o, 6),
            "high": round(h, 6),
            "low": round(l, 6),
            "close": round(c, 6),
            "pre_close": round(prev_close, 6),
            "pct_chg": pct,
            "vol": vol_hands,
            "amount": amt_k,
            "raw_open": round(o, 6),
            "raw_high": round(h, 6),
            "raw_low": round(l, 6),
            "raw_close": round(c, 6),
            "raw_pre_close": round(prev_close, 6),
            "adj_factor": 1.0,
            "price_adjustment": PRICE_SCHEMA_VERSION,
            "adjustment_base_date": str(raw_bars[-1][0]).replace("-", ""),
        })
    return pd.DataFrame(rows)


def update_one_csv(target: Path, ts_code: str, days: int = 35) -> tuple[str, str]:
    fresh = fetch_tencent_qfq_days(ts_code, days=days)
    if fresh.empty:
        return ts_code, "empty"
    if target.exists() and target.stat().st_size > 200:
        old = pd.read_csv(target, dtype={"trade_date": str})
        if not old.empty:
            max_old = str(old["trade_date"].max())
            newer = fresh[fresh["trade_date"] > max_old]
            if newer.empty:
                return ts_code, "up_to_date"
            # Keep consistent columns
            for col in old.columns:
                if col not in newer.columns:
                    newer[col] = None
            merged = pd.concat([old, newer[old.columns]], ignore_index=True)
            merged = merged.drop_duplicates(subset=["trade_date"], keep="last").sort_values("trade_date")
            tmp = target.with_suffix(".csv.tmp")
            merged.to_csv(tmp, index=False, encoding="utf-8-sig")
            os.replace(tmp, target)
            return ts_code, "updated"
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".csv.tmp")
    fresh.to_csv(tmp, index=False, encoding="utf-8-sig")
    os.replace(tmp, target)
    return ts_code, "created"


def main() -> None:
    parser = argparse.ArgumentParser(description="Unlimited Tencent qfq incremental price updater")
    parser.add_argument("--months", type=int, default=0)  # kept for cron CLI compatibility
    parser.add_argument("--price-codes", type=int, default=400)
    parser.add_argument("--days", type=int, default=35)
    args = parser.parse_args()

    PRICE_DIR_V2.mkdir(parents=True, exist_ok=True)
    BENCH_DIR.mkdir(parents=True, exist_ok=True)

    # 1. Update benchmarks (CSI 300 & CSI 1000)
    bench_results = {}
    for bcode in ("000300.SH", "000852.SH"):
        try:
            _, st = update_one_csv(BENCH_DIR / f"{bcode}.csv", bcode, days=args.days)
            bench_results[bcode] = st
        except Exception as e:
            bench_results[bcode] = f"err:{e}"[:80]

    # 2. Gather real A-share codes from stock_basic_all.csv & active intelligence
    sb_path = OUTPUTS / "stock_basic_all.csv"
    valid_codes = set(pd.read_csv(sb_path, dtype=str)["ts_code"].dropna()) if sb_path.exists() else set()
    code_set = set()
    for p in PRICE_DIR_V2.glob("*.csv"):
        code_set.add(p.stem)
    intel_path = SITE_DATA / "intelligence.json"
    if intel_path.exists():
        try:
            intel = json.loads(intel_path.read_text(encoding="utf-8"))
            for o in intel.get("opportunities", []):
                if o.get("ts_code"):
                    code_set.add(str(o["ts_code"]))
        except Exception:
            pass
    if valid_codes:
        code_set = code_set & valid_codes
    targets = sorted(code_set)[: max(1, args.price_codes)]

    updated, created, up_to_date, errors = 0, 0, 0, []
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(update_one_csv, PRICE_DIR_V2 / f"{c}.csv", c, args.days): c for c in targets}
        for fut in as_completed(futs):
            c = futs[fut]
            try:
                _, st = fut.result()
                if st == "updated":
                    updated += 1
                elif st == "created":
                    created += 1
                elif st == "up_to_date":
                    up_to_date += 1
            except Exception as e:
                errors.append({"ts_code": c, "error": str(e)[:120]})

    total_files = len(list(PRICE_DIR_V2.glob("*.csv")))
    status_payload = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "status": "complete",
        "source": "tencent-qfq-unlimited",
        "price_codes": total_files,
        "price_schema_version": PRICE_SCHEMA_VERSION,
        "updated": updated,
        "created": created,
        "up_to_date": up_to_date,
        "benchmarks": bench_results,
        "price_errors": errors[:10],
        "target": {"lifecycle_companies": len(targets)},
    }
    SITE_DATA.mkdir(parents=True, exist_ok=True)
    tmp = SITE_DATA / "historical_backfill_status.json.tmp"
    tmp.write_text(json.dumps(status_payload, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    os.replace(tmp, SITE_DATA / "historical_backfill_status.json")
    print(json.dumps(status_payload, ensure_ascii=False))


if __name__ == "__main__":
    main()
