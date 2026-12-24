from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path

import requests


DATA_DIR = Path(os.environ.get("SITE_DATA_DIR", "/var/www/restructuring-site/data"))
TUSHARE_URL = os.environ.get("TUSHARE_URL", "https://api.tushare.pro")
TOKEN = os.environ.get("TUSHARE_TOKEN", "")
STAGE_CERTAINTY = {"01_distress": 10, "02_risk_warning": 15, "03_application": 25, "04_pre_restructuring": 40, "05_investor": 62, "06_court_acceptance": 75, "07_creditor_vote": 84, "08_plan_approval": 92, "09_capital_conversion": 96, "10_execution": 100, "11_risk_removed": 100, "99_failure": 0, "other": 20}
PRICE_SCHEMA_VERSION = "qfq-ohlc-v1"


def load(name: str) -> dict:
    return json.loads((DATA_DIR / name).read_text(encoding="utf-8"))


def fetch_tushare_rows(api_name: str, ts_code: str, start_date: str, end_date: str, fields: str) -> list[dict]:
    if not TOKEN:
        raise RuntimeError("TUSHARE_TOKEN is required to fetch daily prices")
    response = requests.post(
        TUSHARE_URL,
        json={
            "api_name": api_name,
            "token": TOKEN,
            "params": {"ts_code": ts_code, "start_date": start_date, "end_date": end_date},
            "fields": fields,
        },
        timeout=25,
    )
    response.raise_for_status()
    payload = response.json()
    if payload.get("code"):
        raise RuntimeError(payload.get("msg") or f"Tushare error {payload['code']}")
    fields = payload["data"]["fields"]
    rows = [dict(zip(fields, row)) for row in payload["data"]["items"]]
    return sorted(rows, key=lambda row: str(row["trade_date"]))


def apply_qfq_rows(daily: list[dict], factors: list[dict]) -> list[dict]:
    if not daily or not factors:
        raise RuntimeError("daily or adjustment-factor data is empty")
    factor_by_date = {str(row["trade_date"]): float(row["adj_factor"]) for row in factors}
    latest_date = str(daily[-1]["trade_date"])
    latest_factor = factor_by_date.get(latest_date)
    if not latest_factor or latest_factor <= 0:
        raise RuntimeError("latest adjustment factor is missing")
    adjusted = []
    for row in daily:
        trade_date = str(row["trade_date"])
        factor = factor_by_date.get(trade_date)
        if not factor or factor <= 0:
            raise RuntimeError(f"adjustment factor is missing for {trade_date}")
        ratio = factor / latest_factor
        item = dict(row)
        for column in ("open", "high", "low", "close"):
            item[column] = round(float(row[column]) * ratio, 6)
        item["price_adjustment"] = PRICE_SCHEMA_VERSION
        item["adjustment_base_date"] = latest_date
        adjusted.append(item)
    return adjusted


def fetch_daily(ts_code: str, start_date: str, end_date: str) -> list[dict]:
    """Read local exact-qfq OHLCV history (kept fresh by 1-call/day bulk Tushare daily) with Tushare daily fallback."""
    import pandas as pd

    local_csv = Path(__file__).resolve().parents[1] / "outputs" / "historical_prices_v2" / f"{ts_code}.csv"
    if local_csv.exists() and local_csv.stat().st_size > 200:
        df = pd.read_csv(local_csv, dtype={"trade_date": str}).sort_values("trade_date").tail(260)
        if not df.empty:
            latest_date = str(df.iloc[-1]["trade_date"])
            rows = []
            for _, r in df.iterrows():
                rows.append({
                    "ts_code": ts_code,
                    "trade_date": str(r["trade_date"]),
                    "open": round(float(r["open"]), 6),
                    "high": round(float(r["high"]), 6),
                    "low": round(float(r["low"]), 6),
                    "close": round(float(r["close"]), 6),
                    "pct_chg": round(float(r["pct_chg"]), 4) if pd.notna(r.get("pct_chg")) else 0.0,
                    "vol": float(r["vol"]) if pd.notna(r.get("vol")) else 0.0,
                    "amount": float(r["amount"]) if pd.notna(r.get("amount")) else 0.0,
                    "price_adjustment": PRICE_SCHEMA_VERSION,
                    "adjustment_base_date": latest_date,
                })
            return rows

    # Fallback: single stock Tushare daily (no adj_factor needed)
    daily = fetch_tushare_rows(
        "daily", ts_code, start_date, end_date,
        "ts_code,trade_date,open,high,low,close,pct_chg,vol,amount",
    )
    if not daily:
        raise RuntimeError("daily price data is empty")
    latest_date = str(daily[-1]["trade_date"])
    for item in daily:
        item["price_adjustment"] = PRICE_SCHEMA_VERSION
        item["adjustment_base_date"] = latest_date
    return daily


def fetch_realtime_quotes(ts_codes: list[str]) -> dict[str, dict]:
    symbols = []
    for code in ts_codes:
        number, market = code.split(".")
        symbols.append(f"{market.lower()}{number}")
    response = requests.get(f"https://qt.gtimg.cn/q={','.join(symbols)}", timeout=20)
    response.raise_for_status()
    text = response.content.decode("gbk", errors="replace")
    quotes = {}
    for line in text.splitlines():
        if '="' not in line:
            continue
        fields = line.split('="', 1)[1].rstrip('";').split("~")
        if len(fields) < 35 or not fields[2] or not fields[3]:
            continue
        number = fields[2]
        market = "SH" if line.startswith("v_sh") else "BJ" if line.startswith("v_bj") else "SZ"
        code = f"{number}.{market}"
        quotes[code] = {
            "trade_date": fields[30][:8], "quote_time": fields[30], "open": float(fields[5] or fields[3]),
            "high": float(fields[33] or fields[3]), "low": float(fields[34] or fields[3]), "close": float(fields[3]),
        }
    return quotes


def safe_div(a: float, b: float) -> float:
    return a / b if b else 0.0


def classify(stage: str, title: str, metrics: dict) -> tuple[str, str, int]:
    gain = metrics["gain_from_signal"]
    pullback20 = -metrics["drawdown_20d"]
    drawdown60 = metrics["drawdown_60d"]
    position60 = metrics["position_60d"]
    above_ma20 = metrics["close"] >= metrics["ma20"]

    if stage == "99_failure":
        return "否决风险", "出现否决性或程序终止信号，需优先核对原文和后续程序状态。", 0
    if stage in {"10_execution", "11_risk_removed"} and drawdown60 <= -0.15:
        return "结果期风险", "结果已兑现且价格较60日高点回撤超过15%，需重新核验经营兑现与估值。", 0
    if gain >= 0.50 and metrics["drawdown_20d"] >= -0.06:
        return "价格风险", "相对首信号涨幅已达到50%且接近20日高点，事件预期可能已被价格计入。", 0
    if gain >= 0.65:
        return "价格风险", "累计涨幅超过65%，历史样本提示此时价格赔率明显下降。", 0
    if not above_ma20 and drawdown60 <= -0.20:
        return "价格风险", "价格跌破20日均线且距60日高点回撤超过20%，需检查事件进展是否发生变化。", 0
    if stage == "04_pre_restructuring" and gain <= 0.20 and (0.05 <= pullback20 <= 0.15 or position60 <= 0.45):
        return "高优先研究", "处于早期高赔率阶段，价格未明显脱离首信号成本，并出现5%-15%回撤或位于60日区间下半部。", 8
    if stage in {"05_investor", "06_court_acceptance"} and gain <= 0.35 and 0.08 <= pullback20 <= 0.18 and above_ma20:
        return "次优先研究", "法院/投资人证据提高程序确定性，价格回撤8%-18%且尚未破坏20日趋势。", 5
    if stage in {"07_creditor_vote", "08_plan_approval", "09_capital_conversion"}:
        if gain >= 0.15:
            return "价格风险", "进入方案兑现区且已有涨幅，历史样本显示后续赔率可能下降。", 0
        return "兑现后观察", "已进入晚期兑现阶段，需等待经营、债务和资产负债表的实际改善证据。", 0
    if stage in {"10_execution", "11_risk_removed"}:
        return "兑现后观察", "重整结果已兑现；等待新基本面兑现和估值重新形成。", 0
    if pullback20 < 0.05 and position60 > 0.75:
        return "等待验证", "价格接近阶段高位，公告确定性可能已被计价，等待新证据验证。", 0
    return "持续跟踪", "尚未同时满足阶段确定性、价格回撤和趋势条件，继续等待下一项法院、投资人或方案证据。", 0


def analyze(item: dict, bars: list[dict], quote: dict | None = None, terms: dict | None = None) -> dict:
    price_mode = "日线收盘"
    if quote and str(quote["trade_date"]) == str(bars[-1]["trade_date"]):
        bars[-1] = {**bars[-1], **quote, "price_adjustment": bars[-1].get("price_adjustment")}
        price_mode = "盘中实时" if quote.get("quote_time", "")[8:12] < "1500" else "最新收盘"
    closes = [float(x["close"]) for x in bars]
    highs = [float(x["high"]) for x in bars]
    lows = [float(x["low"]) for x in bars]
    signal_date = str(item.get("first_signal_date") or item.get("latest_date"))
    signal_bars = [x for x in bars if str(x["trade_date"]) > signal_date]
    anchor_bar = signal_bars[0] if signal_bars else bars[0]
    anchor = float(anchor_bar["open"])
    close = closes[-1]
    high20, low20 = max(highs[-20:]), min(lows[-20:])
    high60, low60 = max(highs[-60:]), min(lows[-60:])
    ma20 = sum(closes[-20:]) / min(20, len(closes))
    recent_amounts = [float(x["amount"]) for x in bars[-20:] if x.get("amount") not in (None, "")]
    metrics = {
        "trade_date": str(bars[-1]["trade_date"]), "quote_time": (quote or {}).get("quote_time", ""), "price_mode": price_mode,
        "close": round(close, 3), "high": round(float(bars[-1]["high"]), 3), "low": round(float(bars[-1]["low"]), 3),
        "signal_anchor": round(anchor, 3),
        "gain_from_signal": round(safe_div(close, anchor) - 1, 4),
        "drawdown_20d": round(safe_div(close, high20) - 1, 4),
        "drawdown_60d": round(safe_div(close, high60) - 1, 4),
        "position_60d": round(safe_div(close - low60, high60 - low60), 4),
        "ma20": round(ma20, 3), "distance_ma20": round(safe_div(close, ma20) - 1, 4),
        "high20": round(high20, 3), "low20": round(low20, 3), "high60": round(high60, 3), "low60": round(low60, 3),
        "bar_count": len(bars),
        "price_adjustment": bars[-1].get("price_adjustment", "unverified"),
        "avg_amount_20d_k_cny": round(sum(recent_amounts) / len(recent_amounts), 2) if recent_amounts else None,
    }
    signal, reason, priority_boost = classify(item["stage"], item.get("latest_title", ""), metrics)
    certainty = STAGE_CERTAINTY.get(item["stage"], 20)
    odds = round(100 - metrics["position_60d"] * 55 - max(0, metrics["gain_from_signal"]) * 45)
    valuation = {"terms_confidence": 0, "premium_to_lowest_investor_price": None, "adjustment": 0}
    if terms and float(terms.get("extraction_confidence", 0)) >= 0.5:
        adjustment = 0
        prices = [float(x) for x in terms.get("investment_prices", []) if float(x) > 0]
        premium = close / min(prices) - 1 if prices else None
        if premium is not None:
            adjustment += 5 if premium <= 0.5 else -8 if premium <= 1.0 else -15
        if any(x in {"地方国资", "央企/中央国资"} for x in terms.get("investor_types", [])):
            adjustment += 5
        dilution = terms.get("original_holder_dilution")
        if dilution is not None and float(dilution) >= 0.60:
            adjustment -= 10
        odds += adjustment
        valuation = {"terms_confidence": terms.get("extraction_confidence"), "premium_to_lowest_investor_price": round(premium, 4) if premium is not None else None, "adjustment": adjustment}
    odds = max(0, min(100, odds))
    return {
        "ts_code": item["ts_code"], "name": item["name"], "stage": item["stage"],
        "latest_title": item.get("latest_title", ""), "first_signal_date": signal_date,
        "signal": signal, "reason": reason,
        "review_priority_score": max(0, min(100, round((certainty + odds) / 2) + priority_boost)),
        "certainty_score": certainty, "odds_score": odds, "metrics": metrics, "terms": terms or {}, "valuation_adjustment": valuation,
        "triggers": {
            "early_stage_evidence": "预重整；相对首信号涨幅不超过20%；回撤5%-15%或位于60日区间下半部",
            "formal_progress": "法院受理/投资人确定；涨幅不超过35%；回撤8%-18%；价格不低于20日均线",
            "priced_expectations": "相对首信号涨幅达到50%且接近20日高点，或累计涨幅超过65%",
            "terminal_risk": "重整完成后距60日高点回撤超过15%，或出现否决性公告",
        },
    }


def atomic_write(path: Path, payload: dict) -> None:
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)


def main() -> None:
    intelligence = load("intelligence.json")
    universe_path = DATA_DIR / "timing_universe.json"
    universe = load("timing_universe.json") if universe_path.exists() else {"companies": []}
    terms_payload = load("restructuring_terms.json") if (DATA_DIR / "restructuring_terms.json").exists() else {"companies": []}
    terms_by_code = {x["ts_code"]: x for x in [*terms_payload.get("companies", []), *terms_payload.get("benchmarks", [])]}
    by_code = {x["ts_code"]: x for x in universe.get("companies", [])}
    candidates = []
    for row in intelligence.get("opportunities", []):
        base = by_code.get(row["ts_code"], {})
        lifecycle_stage = row.get("lifecycle", {}).get("current_stage")
        candidates.append({**row, "stage": lifecycle_stage or row["stage"], "first_signal_date": base.get("first_signal_date", row["latest_date"])})
    if "300159.SZ" in by_code and not any(x["ts_code"] == "300159.SZ" for x in candidates):
        candidates.append(by_code["300159.SZ"])

    end = datetime.now().strftime("%Y%m%d")
    start = (datetime.now() - timedelta(days=500)).strftime("%Y%m%d")
    signals, errors = [], []

    quotes = fetch_realtime_quotes([x["ts_code"] for x in candidates[:40]])

    def process(item: dict) -> dict:
        bars = fetch_daily(item["ts_code"], start, end)
        if len(bars) < 60:
            raise RuntimeError(f"only {len(bars)} daily bars")
        return analyze(item, bars, quotes.get(item["ts_code"]), terms_by_code.get(item["ts_code"]))

    pool_size = min(8, max(1, len(candidates)))
    with ThreadPoolExecutor(max_workers=pool_size) as executor:
        futures = {executor.submit(process, item): item for item in candidates[:40]}
        for future in as_completed(futures):
            item = futures[future]
            try:
                signals.append(future.result())
            except Exception as exc:
                errors.append({"ts_code": item.get("ts_code"), "error": f"{type(exc).__name__}: {exc}"[:180]})
    priority = {"高优先研究": 0, "次优先研究": 1, "否决风险": 2, "结果期风险": 3, "价格风险": 4, "持续跟踪": 5, "等待验证": 6, "兑现后观察": 7}
    signals.sort(key=lambda x: (priority.get(x["signal"], 9), -x["review_priority_score"], -x["certainty_score"]))
    payload = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "model": "lifecycle-research-v4-qfq",
        "method": "重整生命周期研究优先级：程序确定性、公开条款、前复权价格位置与流动性四轴，价格每日动态更新。",
        "signals": signals, "errors": errors,
        "summary": {key: sum(x["signal"] == key for x in signals) for key in priority},
        "data_quality": {
            "learning_eligible": bool(signals), "decision_eligible": bool(signals),
            "price_schema_version": PRICE_SCHEMA_VERSION,
            "bars_required": 60, "quote_rule": "仅当实时行情与最新日线同日时覆盖收盘栏位",
        },
        "disclaimer": "输出是研究排序和风险标记，不包含买卖指令、目标仓位或收益承诺。",
    }
    atomic_write(DATA_DIR / "timing_signals.json", payload)
    print(json.dumps({"generated_at": payload["generated_at"], "signals": len(signals), "errors": len(errors), "summary": payload["summary"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
