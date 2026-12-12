from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
import requests

try:
    from .restructuring_domain import RELEVANT, SUBJECT_NOISE, stage_from_title
except ImportError:
    from restructuring_domain import RELEVANT, SUBJECT_NOISE, stage_from_title


ROOT = Path(__file__).resolve().parents[1]
OUTPUTS = ROOT / "outputs"
EVENTS_PATH = OUTPUTS / "restructuring_self_events_v2.csv"
TOKEN = os.environ.get("TUSHARE_TOKEN", "")
API_URL = os.environ.get("TUSHARE_URL", "https://api.tushare.pro")


def fetch(start_date: str, end_date: str) -> pd.DataFrame:
    if not TOKEN:
        raise RuntimeError("TUSHARE_TOKEN is required to fetch announcements")
    frames = []
    offset, page_size = 0, 2000
    while True:
        response = requests.post(
            API_URL,
            json={"api_name": "anns_d", "token": TOKEN, "params": {"start_date": start_date, "end_date": end_date, "limit": page_size, "offset": offset}, "fields": "ann_date,ts_code,name,title,url"},
            timeout=90,
        )
        response.raise_for_status()
        payload = response.json()
        if payload.get("code"):
            raise RuntimeError(payload.get("msg") or f"Tushare error {payload['code']}")
        fields = payload["data"]["fields"]
        items = payload["data"]["items"]
        frames.append(pd.DataFrame(items, columns=fields))
        if len(items) < page_size:
            break
        offset += page_size
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--lookback-days", type=int, default=10)
    parser.add_argument("--start-date")
    parser.add_argument("--end-date")
    args = parser.parse_args()
    end = args.end_date or datetime.now().strftime("%Y%m%d")
    start = args.start_date or (datetime.now() - timedelta(days=args.lookback_days)).strftime("%Y%m%d")
    raw = fetch(start, end)
    if raw.empty:
        print(json.dumps({"range": [start, end], "fetched": 0, "relevant": 0, "new": 0}, ensure_ascii=False))
        return
    raw["title"] = raw["title"].fillna("").astype(str)
    selected = raw[raw["title"].str.contains(RELEVANT) & ~raw["title"].str.contains(SUBJECT_NOISE)].copy()
    selected["stage"] = selected["title"].map(stage_from_title)
    selected = selected[selected["stage"] != "other"]
    selected["self_reorg"] = True
    selected["announcement_id"] = selected["url"].str.extract(r"announcementId=([^&]+)")[0]
    selected = selected[["ann_date", "ts_code", "name", "title", "url", "self_reorg", "stage", "announcement_id"]]
    existing = pd.read_csv(EVENTS_PATH, dtype=str) if EVENTS_PATH.exists() else pd.DataFrame(columns=selected.columns)
    before = set(existing.get("url", pd.Series(dtype=str)).astype(str))
    new_count = int((~selected["url"].astype(str).isin(before)).sum())
    combined = pd.concat([existing, selected], ignore_index=True)
    combined = combined.drop_duplicates(subset=["url"], keep="last").sort_values(["ann_date", "ts_code", "stage"])
    OUTPUTS.mkdir(parents=True, exist_ok=True)
    temp = EVENTS_PATH.with_suffix(".csv.tmp")
    combined.to_csv(temp, index=False, encoding="utf-8-sig")
    os.replace(temp, EVENTS_PATH)
    print(json.dumps({"range": [start, end], "fetched": int(len(raw)), "relevant": int(len(selected)), "new": new_count, "total_events": int(len(combined))}, ensure_ascii=False))


if __name__ == "__main__":
    main()
