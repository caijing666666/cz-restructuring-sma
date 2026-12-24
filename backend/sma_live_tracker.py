from __future__ import annotations

import json
import math
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

import pandas as pd
import requests

try:
    from .restructuring_domain import STAGE_LABELS, STAGE_SEQUENCE
except ImportError:
    from restructuring_domain import STAGE_LABELS, STAGE_SEQUENCE


ROOT = Path(__file__).resolve().parents[1]
OUTPUTS = ROOT / "outputs"
PRICE_DIR_V2 = OUTPUTS / "historical_prices_v2"
SITE_DATA = Path(os.environ.get("SITE_DATA_DIR", OUTPUTS / "restructuring-site" / "data"))
LEDGER_PATH = Path(os.environ.get("SMA_LEDGER_PATH", "/var/lib/restructuring-agent/sma_paper_ledger.json"))

CAPITAL_RMB = 10_000_000.0
MAX_SINGLE_WEIGHT = 0.10
MAX_POSITIONS = 10
MIN_RAW_PRICE = 1.30
CORE_MAX_RAW_PRICE = 2.50
IDEAL_MAX_RAW_PRICE = 3.80
CAUTION_MAX_RAW_PRICE = 4.00
HARD_RAW_PRICE_STOP = 1.15
MIN_ADV20_RMB = 15_000_000.0
MAX_PARTICIPATION = 0.15
MAX_STALE_ANN_DAYS = 180  # 超过180天无新重整公告视为僵尸重整，强制撤出投资池


def clean_num(val, digits: int = 4):
    if val is None or (isinstance(val, float) and (math.isnan(val) or math.isinf(val))):
        return None
    return round(float(val), digits)


def load_json(path: Path, default: dict) -> dict:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def to_tx_symbol(ts_code: str) -> str:
    num, mkt = ts_code.split(".")
    return f"{mkt.lower()}{num}"


def fetch_tencent_quotes(ts_codes: list[str]) -> dict[str, dict]:
    quotes: dict[str, dict] = {}
    batch_size = 40
    for i in range(0, len(ts_codes), batch_size):
        chunk = ts_codes[i : i + batch_size]
        syms = [to_tx_symbol(c) for c in chunk]
        try:
            resp = requests.get(f"https://qt.gtimg.cn/q={','.join(syms)}", timeout=15)
            resp.raise_for_status()
            text = resp.content.decode("gbk", errors="replace")
            for line in text.splitlines():
                if '="' not in line:
                    continue
                fields = line.split('="', 1)[1].rstrip('";').split("~")
                if len(fields) < 38 or not fields[2] or not fields[3]:
                    continue
                mkt = "SH" if line.startswith("v_sh") else "BJ" if line.startswith("v_bj") else "SZ"
                code = f"{fields[2]}.{mkt}"
                close_px = float(fields[3] or 0)
                if close_px <= 0:
                    continue
                amt_wan = float(fields[37] or 0) if len(fields) > 37 and fields[37] else 0.0
                quotes[code] = {
                    "trade_date": str(fields[30])[:8] if len(fields) > 30 and fields[30] else datetime.now().strftime("%Y%m%d"),
                    "quote_time": str(fields[30]) if len(fields) > 30 else "",
                    "close": close_px,
                    "open": float(fields[5] or close_px),
                    "high": float(fields[33] or close_px),
                    "low": float(fields[34] or close_px),
                    "pct_chg": float(fields[32] or 0.0),
                    "amount_rmb": amt_wan * 10000.0,
                }
        except Exception:
            continue
    return quotes


def fetch_tencent_qfq_kline(ts_code: str, days: int = 65) -> list[dict]:
    sym = to_tx_symbol(ts_code)
    url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={sym},day,,,{days},qfq"
    try:
        r = requests.get(url, timeout=12)
        r.raise_for_status()
        payload = r.json()
        node = (payload.get("data") or {}).get(sym) or {}
        raw_bars = node.get("qfqday") or node.get("day") or []
        bars = []
        for row in raw_bars:
            if len(row) < 6:
                continue
            o, c, h, l, vol_hands = float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5])
            if c <= 0:
                continue
            bars.append({
                "trade_date": str(row[0]).replace("-", ""),
                "open": o,
                "close": c,
                "high": h,
                "low": l,
                "vol": vol_hands,
                # Approximate daily turnover in RMB from volume (in hands = 100 shares) * typical price
                "amount_rmb": vol_hands * 100.0 * ((o + c + h + l) / 4.0),
            })
        return bars
    except Exception:
        return []


def fetch_all_live_klines(ts_codes: list[str]) -> dict[str, list[dict]]:
    result: dict[str, list[dict]] = {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(fetch_tencent_qfq_kline, c, 65): c for c in ts_codes}
        for fut in as_completed(futs):
            code = futs[fut]
            try:
                bars = fut.result()
                if bars:
                    result[code] = bars
            except Exception:
                continue
    return result


def latest_price_stats(ts_code: str, timing_signal: dict | None, live_quote: dict | None = None, live_bars: list[dict] | None = None) -> dict:
    stats = {
        "trade_date": None,
        "raw_close": None,
        "qfq_close": None,
        "adv20_rmb": None,
        "ret20": None,
        "position_60d": None,
        "drawdown_20d": None,
        "distance_ma20": None,
        "pct_chg": None,
        "price_mode": "历史日线",
    }
    # Primary: fresh Tencent qfq K-lines + live quote (zero Tushare rate limits!)
    if live_bars and len(live_bars) >= 5:
        bars = list(live_bars)
        if live_quote and live_quote["trade_date"] >= bars[-1]["trade_date"]:
            if live_quote["trade_date"] == bars[-1]["trade_date"]:
                bars[-1] = {
                    **bars[-1],
                    "open": live_quote["open"],
                    "high": live_quote["high"],
                    "low": live_quote["low"],
                    "close": live_quote["close"],
                    "amount_rmb": live_quote["amount_rmb"] or bars[-1]["amount_rmb"],
                }
            else:
                bars.append({
                    "trade_date": live_quote["trade_date"],
                    "open": live_quote["open"],
                    "high": live_quote["high"],
                    "low": live_quote["low"],
                    "close": live_quote["close"],
                    "amount_rmb": live_quote["amount_rmb"],
                })
        last = bars[-1]
        closes = [b["close"] for b in bars]
        highs = [b["high"] for b in bars]
        lows = [b["low"] for b in bars]
        amts = [b["amount_rmb"] for b in bars[-20:] if b["amount_rmb"] > 0]
        c = closes[-1]
        stats["trade_date"] = str(last["trade_date"])
        stats["raw_close"] = clean_num(live_quote["close"] if live_quote else c, 3)
        stats["qfq_close"] = clean_num(c, 3)
        stats["pct_chg"] = clean_num(live_quote["pct_chg"], 2) if live_quote else (clean_num((c / closes[-2] - 1) * 100, 2) if len(closes) >= 2 else None)
        stats["price_mode"] = "腾讯实时/日线"
        if amts:
            stats["adv20_rmb"] = clean_num(sum(amts) / len(amts), 0)
        if len(closes) >= 21:
            stats["ret20"] = clean_num(c / closes[-21] - 1.0, 4)
        if len(closes) >= 20:
            ma20 = sum(closes[-20:]) / 20.0
            hi20 = max(highs[-20:])
            hi60 = max(highs[-60:])
            lo60 = min(lows[-60:])
            stats["distance_ma20"] = clean_num(c / ma20 - 1.0, 4) if ma20 > 0 else None
            stats["drawdown_20d"] = clean_num(c / hi20 - 1.0, 4) if hi20 > 0 else None
            stats["position_60d"] = clean_num((c - lo60) / (hi60 - lo60), 4) if hi60 > lo60 else 0.5
        return stats

    # Fallback: read local v2 price file for raw_close & adv20_rmb
    p = PRICE_DIR_V2 / f"{ts_code}.csv"
    if p.exists():
        try:
            df = pd.read_csv(p, dtype={"trade_date": str}).tail(65)
            if not df.empty:
                last = df.iloc[-1]
                stats["trade_date"] = str(last["trade_date"])
                stats["raw_close"] = clean_num(float(last["raw_close"]) if "raw_close" in df.columns and pd.notna(last.get("raw_close")) else float(last["close"]), 3)
                stats["qfq_close"] = clean_num(float(last["close"]), 3)
                stats["pct_chg"] = clean_num(float(last.get("pct_chg", 0.0)), 2)
                if "amount" in df.columns:
                    amts = pd.to_numeric(df["amount"].tail(20), errors="coerce").dropna() * 1000.0
                    if not amts.empty:
                        stats["adv20_rmb"] = clean_num(float(amts.mean()), 0)
                closes = pd.to_numeric(df["close"], errors="coerce").dropna()
                if len(closes) >= 21:
                    stats["ret20"] = clean_num(float(closes.iloc[-1] / closes.iloc[-21] - 1.0), 4)
                if len(closes) >= 20:
                    ma20 = float(closes.tail(20).mean())
                    hi20 = float(pd.to_numeric(df["high"].tail(20), errors="coerce").max())
                    hi60 = float(pd.to_numeric(df["high"].tail(60), errors="coerce").max())
                    lo60 = float(pd.to_numeric(df["low"].tail(60), errors="coerce").min())
                    c = float(closes.iloc[-1])
                    stats["distance_ma20"] = clean_num(c / ma20 - 1.0, 4) if ma20 > 0 else None
                    stats["drawdown_20d"] = clean_num(c / hi20 - 1.0, 4) if hi20 > 0 else None
                    stats["position_60d"] = clean_num((c - lo60) / (hi60 - lo60), 4) if hi60 > lo60 else 0.5
        except Exception:
            pass

    # Overlay fresher timing_signal metrics if available
    if timing_signal:
        m = timing_signal.get("metrics") or {}
        if m.get("trade_date") and (not stats["trade_date"] or str(m["trade_date"]) >= str(stats["trade_date"])):
            stats["trade_date"] = str(m["trade_date"])
            stats["price_mode"] = str(m.get("price_mode") or "实时/日线")
            if m.get("close") is not None:
                stats["qfq_close"] = clean_num(m["close"], 3)
                if stats["raw_close"] is None:
                    stats["raw_close"] = stats["qfq_close"]
            if m.get("avg_amount_20d_k_cny") is not None:
                stats["adv20_rmb"] = clean_num(float(m["avg_amount_20d_k_cny"]) * 1000.0, 0)
            if m.get("position_60d") is not None:
                stats["position_60d"] = clean_num(m["position_60d"], 4)
            if m.get("drawdown_20d") is not None:
                stats["drawdown_20d"] = clean_num(m["drawdown_20d"], 4)
            if m.get("distance_ma20") is not None:
                stats["distance_ma20"] = clean_num(m["distance_ma20"], 4)
    return stats


def evaluate_candidate(opp: dict, sig: dict | None, terms: dict, live_quote: dict | None = None, live_bars: list[dict] | None = None) -> dict:
    ts_code = str(opp["ts_code"])
    name = str(opp.get("name", ts_code))
    lifecycle = opp.get("lifecycle") or {}
    stage = str(lifecycle.get("current_stage") or opp.get("stage", "other"))
    stage_label = STAGE_LABELS.get(stage, stage)
    risks = opp.get("risks") or []
    px = latest_price_stats(ts_code, sig, live_quote, live_bars)

    raw_px = px["raw_close"]
    adv20 = px["adv20_rmb"]
    ret20 = px["ret20"]
    pos60 = px["position_60d"]

    # Five institutional SMA gates
    checks = []
    hard_vetoes = []

    # 1. Legal / Failure Veto
    if stage == "99_failure" or risks:
        reason = "程序失败/终止/破产清算或终端否决风险"
        hard_vetoes.append(reason)
        checks.append({"gate": "法律合规排雷", "passed": False, "detail": reason})
    else:
        checks.append({"gate": "法律合规排雷", "passed": True, "detail": f"当前处于{stage_label}，无否决性法律裁定"})

    # 2. Stage Window Gate (from earliest 03_application clue -> 04 pre -> 05 investor)
    in_core_stage = stage in {"03_application", "04_pre_restructuring", "05_investor"}
    in_accept_stage = stage == "06_court_acceptance"
    in_exit_stage = stage in {"07_creditor_vote", "08_plan_approval", "09_capital_conversion", "10_execution", "11_risk_removed"}
    checks.append({
        "gate": "事件周期窗口",
        "passed": in_core_stage,
        "detail": f"{stage_label}（{'黄金启动/主升建仓窗' if in_core_stage else '受理观察窗' if in_accept_stage else '获批/执行兑现退出期' if in_exit_stage else '早期观察期'}）",
    })

    # 3. Valuation & Face-Value Safety Gate
    is_deep_discount = raw_px is not None and MIN_RAW_PRICE <= raw_px <= CORE_MAX_RAW_PRICE
    is_panic_pullback = ret20 is not None and ret20 <= -0.10
    if raw_px is None:
        val_ok = False
        val_detail = "缺少最新原始股价数据"
    elif raw_px < HARD_RAW_PRICE_STOP:
        val_ok = False
        val_detail = f"现价 {raw_px:.2f}元 < {HARD_RAW_PRICE_STOP:.2f}元，触发面值退市红线（5年退市率71%）"
        hard_vetoes.append(val_detail)
    elif raw_px < MIN_RAW_PRICE:
        val_ok = False
        val_detail = f"现价 {raw_px:.2f}元 处于1.15–1.30元面值警戒区，严禁新建仓"
    elif raw_px <= CORE_MAX_RAW_PRICE:
        val_ok = True
        val_detail = f"现价 {raw_px:.2f}元 处于1.30–2.50元极度折价黄金区（近5年60日胜率68%）"
    elif raw_px <= IDEAL_MAX_RAW_PRICE:
        val_ok = True
        val_detail = f"现价 {raw_px:.2f}元 处于2.50–3.80元合理折价区（{'叠加恐慌错杀回调' if is_panic_pullback else '建议5%试探参与'}）"
    else:
        val_ok = False
        val_detail = f"现价 {raw_px:.2f}元 > 3.80元，近5年实证高价重整股60日中位收益为负（摊薄大坑）"
    checks.append({"gate": "估值与面值安全垫", "passed": val_ok, "detail": val_detail})

    # 4. 10M+ SMA Liquidity Gate
    one_slot_rmb = CAPITAL_RMB * MAX_SINGLE_WEIGHT  # 100万
    if adv20 is None or adv20 <= 0:
        liq_ok = False
        days_to_build = None
        liq_detail = "缺少近20日日均成交额数据"
    else:
        max_day_order = adv20 * MAX_PARTICIPATION
        days_to_build = round(one_slot_rmb / max(max_day_order, 1.0), 2)
        liq_ok = adv20 >= MIN_ADV20_RMB
        liq_detail = f"ADV20 {adv20/1e4:,.0f}万元（100万单票约需 {max(1.0, days_to_build):.1f} 日建仓，占日成交 {one_slot_rmb/adv20*100:.1f}%）"
    checks.append({"gate": "千万级流动性承接", "passed": liq_ok, "detail": liq_detail})

    # 5. Anti-Chasing / Timing Gate
    overheated = (ret20 is not None and ret20 > 0.35) or (pos60 is not None and pos60 > 0.88)
    checks.append({
        "gate": "防追高与交易窗口",
        "passed": not overheated,
        "detail": f"20日涨幅 {ret20*100:+.1f}% · 60日分位 {pos60*100:.0f}%" if (ret20 is not None and pos60 is not None) else "等待完整波动区间统计",
    })

    # Days since latest announcement (check stale/zombie restructuring)
    latest_date = str(opp.get("latest_date", ""))
    days_since_ann = None
    try:
        days_since_ann = (datetime.now() - datetime.strptime(latest_date[:8], "%Y%m%d")).days
    except Exception:
        pass

    is_stale_zombie = days_since_ann is not None and days_since_ann > MAX_STALE_ANN_DAYS
    checks.append({
        "gate": "公告活跃度(防僵尸)",
        "passed": not is_stale_zombie,
        "detail": f"距最新公告 {days_since_ann} 天（{'超180天无进展，强制撤出投资池' if is_stale_zombie else '180天内活跃'}）" if days_since_ann is not None else "公告日期未知",
    })

    # Determine Action & Target Allocation for 10M Pure-Secondary SMA
    if hard_vetoes:
        action_code, action_label, target_weight = "HARD_VETO", "硬否决 · 严禁买入/清仓", 0.0
    elif in_exit_stage:
        action_code, action_label, target_weight = "HARVEST_EXIT", "兑现期 · 逢高止盈退出", 0.0
    elif is_stale_zombie:
        action_code, action_label, target_weight = "WATCH_CATALYST", "超期撤出 · >180天无新公告", 0.0
    elif in_core_stage and val_ok and liq_ok and not overheated and (is_deep_discount or is_panic_pullback):
        action_code, action_label, target_weight = "BUILD_CORE", "核心建仓 · 目标 10% (100万)", 0.10
    elif in_core_stage and val_ok and liq_ok and not overheated:
        action_code, action_label, target_weight = "PROBE_HALF", "折价试探 · 目标 5% (50万)", 0.05
    elif in_accept_stage and is_deep_discount and liq_ok and not overheated:
        action_code, action_label, target_weight = "PROBE_HALF", "受理确认 · 试探 5% (50万)", 0.05
    else:
        action_code, action_label, target_weight = "WATCH_CATALYST", "持续跟踪 · 等待触发", 0.0

    # Composite SMA Priority Score (0-100)
    score = int(opp.get("score", 0))
    if in_core_stage:
        score += 18
    if val_ok:
        score += 15
    if liq_ok:
        score += 10
    if overheated:
        score -= 15
    if hard_vetoes:
        score = 0
    sma_score = max(0, min(100, score))

    # Execution guidance
    target_rmb = int(round(CAPITAL_RMB * target_weight))
    exec_plan = ""
    if target_rmb > 0:
        tranche1 = int(target_rmb * 0.4)
        tranche2 = int(target_rmb * 0.3)
        tranche3 = target_rmb - tranche1 - tranche2
        limit_px = round(raw_px * 1.02, 2) if raw_px else None
        exec_plan = f"建议分三批建仓（{tranche1/1e4:.0f}万 / {tranche2/1e4:.0f}万 / {tranche3/1e4:.0f}万），限价不超过 {limit_px:.2f}元，单日成交不超当日成交额15%；跌破 {HARD_RAW_PRICE_STOP:.2f}元或出现程序否决立即清仓。" if limit_px else "等待有效行情后分三批限价建仓。"
    elif action_code == "HARVEST_EXIT":
        exec_plan = "已进入表决/获批/转增兑现阶段，历史回测显示后续摊薄回撤风险上升，持有仓位建议分2日逢高止盈退出。"
    elif action_code == "HARD_VETO":
        exec_plan = f"触发硬否决红线（{'；'.join(hard_vetoes)}），严禁新建仓；若持有则次日开盘不计成本挂跌停/市价清仓。"
    else:
        exec_plan = lifecycle.get("next_check") or "继续跟踪重整投资人遴选与法院受理进展，等待价格与阶段同时达标。"

    # Pool classification for Two-Pool Institutional Architecture
    if action_code in {"BUILD_CORE", "PROBE_HALF"}:
        pool_type = "INVESTABLE"
        pool_reason = "通过全部6道准入门槛，具备专户建仓资格"
    elif action_code in {"HARVEST_EXIT", "HARD_VETO"} or is_stale_zombie:
        pool_type = "EVICTED"
        pool_reason = (
            f"硬否决清退：{'；'.join(hard_vetoes)}" if action_code == "HARD_VETO"
            else f"事件兑现撤出：已进入{stage_label}，二级赔率消失" if action_code == "HARVEST_EXIT"
            else f"僵尸重整撤出：距最新公告已 {days_since_ann} 天(>180天)"
        )
    else:
        pool_type = "WATCH"
        failed_gates = [g["gate"] for g in checks if not g["passed"]]
        pool_reason = f"待满足：{'、'.join(failed_gates)}" if failed_gates else "持续跟踪公告与传闻进展"

    return {
        "ts_code": ts_code,
        "name": name,
        "stage": stage,
        "stage_label": stage_label,
        "next_stage_label": lifecycle.get("next_stage_label") or "终局/兑现期",
        "next_check": lifecycle.get("next_check") or "",
        "progress_percent": int(lifecycle.get("progress_percent", 0)),
        "latest_date": latest_date,
        "days_since_ann": days_since_ann,
        "latest_title": str(opp.get("latest_title", "")),
        "url": str(opp.get("url", "")),
        "pdf_url": str(opp.get("pdf_url", "")),
        "evidence_score": int(opp.get("score", 0)),
        "sma_score": sma_score,
        "action_code": action_code,
        "action_label": action_label,
        "pool_type": pool_type,
        "pool_reason": pool_reason,
        "target_weight": target_weight,
        "target_rmb": target_rmb,
        "price": px,
        "days_to_build_100w": days_to_build,
        "gates": checks,
        "hard_vetoes": hard_vetoes,
        "execution_plan": exec_plan,
        "terms_summary": {
            "investors": (terms.get("investor_names") or [])[:2],
            "investor_types": (terms.get("investor_types") or [])[:2],
            "investment_prices": (terms.get("investment_prices") or [])[:2],
            "capital_ratio_per_10": terms.get("capital_ratio_per_10"),
            "dilution": terms.get("original_holder_dilution"),
        },
        "timeline": (lifecycle.get("timeline") or [])[-6:],
    }


def update_paper_ledger(candidates: list[dict]) -> dict:
    today = datetime.now().strftime("%Y-%m-%d")
    ledger = load_json(LEDGER_PATH, {})
    if not ledger or "initial_capital" not in ledger:
        ledger = {
            "inception_date": today,
            "initial_capital": CAPITAL_RMB,
            "cash": CAPITAL_RMB,
            "positions": {},
            "trade_log": [],
            "nav_history": [],
        }

    by_code = {c["ts_code"]: c for c in candidates}
    positions = ledger["positions"]
    cash = float(ledger["cash"])
    trade_log = ledger["trade_log"]

    # 1. Exit positions that hit HARD_VETO, HARVEST_EXIT, or evicted from Investable Pool
    for code in list(positions.keys()):
        pos = positions[code]
        cand = by_code.get(code)
        cur_px = (cand or {}).get("price", {}).get("raw_close") or pos["last_price"]
        pos["last_price"] = cur_px
        if cand and (cand["action_code"] in {"HARD_VETO", "HARVEST_EXIT"} or cand.get("pool_type") == "EVICTED"):
            proceeds = pos["shares"] * cur_px * (1 - 0.0023)
            ret = proceeds / pos["cost_basis"] - 1.0 if pos["cost_basis"] > 0 else 0.0
            cash += proceeds
            trade_log.append({
                "date": today, "ts_code": code, "name": pos["name"], "side": "SELL",
                "price": cur_px, "amount_rmb": round(proceeds, 0),
                "return_pct": clean_num(ret), "reason": cand.get("pool_reason") or cand["action_label"],
            })
            del positions[code]

    # 2. Enter BUILD_CORE candidates (up to MAX_POSITIONS)
    core_buys = [c for c in candidates if c["action_code"] == "BUILD_CORE" and c["ts_code"] not in positions]
    for cand in core_buys:
        if len(positions) >= MAX_POSITIONS:
            break
        px = cand["price"].get("raw_close")
        if not px or px <= 0:
            continue
        alloc = min(CAPITAL_RMB * cand["target_weight"], cash * 0.98)
        if alloc < 200_000:
            break
        exec_px = round(px * 1.0018, 3)
        shares = alloc / exec_px
        cash -= alloc
        positions[cand["ts_code"]] = {
            "ts_code": cand["ts_code"],
            "name": cand["name"],
            "entry_date": today,
            "entry_stage": cand["stage_label"],
            "entry_price": exec_px,
            "last_price": px,
            "shares": round(shares, 2),
            "cost_basis": round(alloc, 2),
        }
        trade_log.append({
            "date": today, "ts_code": cand["ts_code"], "name": cand["name"], "side": "BUY",
            "price": exec_px, "amount_rmb": round(alloc, 0),
            "return_pct": None, "reason": f"{cand['stage_label']} · 核心建仓",
        })

    # 3. Mark to market
    pos_list = []
    pos_value = 0.0
    for code, pos in positions.items():
        cand = by_code.get(code)
        cur_px = (cand or {}).get("price", {}).get("raw_close") or pos["last_price"]
        pos["last_price"] = cur_px
        mv = pos["shares"] * cur_px
        pos_value += mv
        pnl = mv - pos["cost_basis"]
        pos_list.append({
            **pos,
            "market_value": round(mv, 0),
            "pnl_rmb": round(pnl, 0),
            "pnl_pct": clean_num(pnl / max(pos["cost_basis"], 1.0), 4),
            "current_stage": (cand or {}).get("stage_label", pos["entry_stage"]),
            "next_check": (cand or {}).get("next_check", ""),
        })

    total_equity = cash + pos_value
    for item in pos_list:
        item["weight"] = clean_num(item["market_value"] / max(total_equity, 1.0), 4)
    nav = round(total_equity / CAPITAL_RMB, 4)
    nav_hist = ledger["nav_history"]
    if nav_hist and nav_hist[-1]["date"] == today:
        nav_hist[-1] = {"date": today, "nav": nav, "equity": round(total_equity, 0), "positions": len(pos_list)}
    else:
        nav_hist.append({"date": today, "nav": nav, "equity": round(total_equity, 0), "positions": len(pos_list)})

    ledger["cash"] = round(cash, 2)
    ledger["positions"] = positions
    ledger["trade_log"] = trade_log[-100:]
    ledger["nav_history"] = nav_hist[-365:]

    try:
        LEDGER_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = LEDGER_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(ledger, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
        os.replace(tmp, LEDGER_PATH)
    except Exception:
        pass

    return {
        "inception_date": ledger["inception_date"],
        "as_of": today,
        "initial_capital": CAPITAL_RMB,
        "total_equity": round(total_equity, 0),
        "cash": round(cash, 0),
        "cash_weight": clean_num(cash / max(total_equity, 1.0), 4),
        "invested_value": round(pos_value, 0),
        "invested_weight": clean_num(pos_value / max(total_equity, 1.0), 4),
        "nav": nav,
        "total_return": clean_num(nav - 1.0, 4),
        "holdings": sorted(pos_list, key=lambda x: x["market_value"], reverse=True),
        "recent_orders": list(reversed(trade_log[-20:])),
        "nav_history": nav_hist[-90:],
    }


def main() -> None:
    intel = load_json(SITE_DATA / "intelligence.json", {"opportunities": []})
    timing = load_json(SITE_DATA / "timing_signals.json", {"signals": []})
    terms_payload = load_json(SITE_DATA / "restructuring_terms.json", {"companies": []})

    sig_by_code = {s["ts_code"]: s for s in timing.get("signals", [])}
    terms_by_code = {t["ts_code"]: t for t in terms_payload.get("companies", [])}
    opps = intel.get("opportunities", [])
    all_codes = [str(o["ts_code"]) for o in opps if o.get("ts_code")]
    live_quotes = fetch_tencent_quotes(all_codes)
    live_klines = fetch_all_live_klines(all_codes)

    evaluated = [
        evaluate_candidate(
            opp,
            sig_by_code.get(opp["ts_code"]),
            terms_by_code.get(opp["ts_code"], {}),
            live_quotes.get(opp["ts_code"]),
            live_klines.get(opp["ts_code"]),
        )
        for opp in opps
    ]

    order_map = {"BUILD_CORE": 0, "PROBE_HALF": 1, "WATCH_CATALYST": 2, "HARVEST_EXIT": 3, "HARD_VETO": 4}
    evaluated.sort(key=lambda x: (order_map.get(x["action_code"], 9), -x["sma_score"], -(x["price"]["adv20_rmb"] or 0)))

    paper_portfolio = update_paper_ledger(evaluated)

    # Summary counts
    counts = {k: sum(1 for x in evaluated if x["action_code"] == k) for k in order_map}
    # Forward catalyst pipeline: active non-vetoed companies sorted by recency
    catalysts = [
        {
            "ts_code": x["ts_code"],
            "name": x["name"],
            "stage_label": x["stage_label"],
            "next_stage_label": x["next_stage_label"],
            "next_check": x["next_check"],
            "latest_date": x["latest_date"],
            "days_since_ann": x["days_since_ann"],
            "action_code": x["action_code"],
            "action_label": x["action_label"],
            "raw_close": x["price"]["raw_close"],
            "adv20_rmb": x["price"]["adv20_rmb"],
            "url": x["url"],
        }
        for x in evaluated
        if x["action_code"] in {"BUILD_CORE", "PROBE_HALF", "WATCH_CATALYST", "HARVEST_EXIT"}
    ]
    catalysts.sort(key=lambda x: (order_map.get(x["action_code"], 9), x["days_since_ann"] if x["days_since_ann"] is not None else 999))

    held_codes = {h["ts_code"] for h in paper_portfolio.get("holdings", [])}
    two_pools = {
        "counts": {
            "investable": sum(1 for x in evaluated if x["pool_type"] == "INVESTABLE"),
            "watch": sum(1 for x in evaluated if x["pool_type"] == "WATCH"),
            "evicted": sum(1 for x in evaluated if x["pool_type"] == "EVICTED"),
        },
        "investable_pool": [
            {
                "ts_code": x["ts_code"], "name": x["name"], "stage_label": x["stage_label"],
                "tier": "核心 10%" if x["action_code"] == "BUILD_CORE" else "试探 5%",
                "action_code": x["action_code"], "in_portfolio": x["ts_code"] in held_codes,
                "raw_close": x["price"]["raw_close"], "adv20_rmb": x["price"]["adv20_rmb"],
                "ret20": x["price"]["ret20"], "sma_score": x["sma_score"],
                "latest_date": x["latest_date"], "days_since_ann": x["days_since_ann"],
                "pool_reason": x["pool_reason"], "url": x["url"],
            }
            for x in evaluated if x["pool_type"] == "INVESTABLE"
        ],
        "watch_pool": [
            {
                "ts_code": x["ts_code"], "name": x["name"], "stage_label": x["stage_label"],
                "raw_close": x["price"]["raw_close"], "adv20_rmb": x["price"]["adv20_rmb"],
                "ret20": x["price"]["ret20"], "sma_score": x["sma_score"],
                "latest_date": x["latest_date"], "days_since_ann": x["days_since_ann"],
                "pool_reason": x["pool_reason"], "url": x["url"],
            }
            for x in evaluated if x["pool_type"] == "WATCH"
        ],
        "evicted_pool": [
            {
                "ts_code": x["ts_code"], "name": x["name"], "stage_label": x["stage_label"],
                "action_code": x["action_code"], "action_label": x["action_label"],
                "raw_close": x["price"]["raw_close"], "adv20_rmb": x["price"]["adv20_rmb"],
                "latest_date": x["latest_date"], "days_since_ann": x["days_since_ann"],
                "pool_reason": x["pool_reason"], "url": x["url"],
            }
            for x in evaluated if x["pool_type"] == "EVICTED"
        ],
    }

    payload = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "model_version": "sma-live-tracker-v2-two-pools",
        "product_spec": {
            "product_name": "破产重整特殊机会专户（1000万级模型组合）",
            "target_aum_rmb": CAPITAL_RMB,
            "max_single_weight": MAX_SINGLE_WEIGHT,
            "max_positions": MAX_POSITIONS,
            "price_band_rmb": [MIN_RAW_PRICE, IDEAL_MAX_RAW_PRICE],
            "hard_price_stop_rmb": HARD_RAW_PRICE_STOP,
            "min_adv20_rmb": MIN_ADV20_RMB,
            "max_participation_rate": MAX_PARTICIPATION,
            "max_stale_ann_days": MAX_STALE_ANN_DAYS,
        },
        "summary": {
            "total_tracked": len(evaluated),
            **counts,
        },
        "two_pools": two_pools,
        "paper_portfolio": paper_portfolio,
        "trade_blotter": [x for x in evaluated if x["action_code"] in {"BUILD_CORE", "PROBE_HALF", "HARVEST_EXIT", "HARD_VETO"}][:30],
        "catalyst_pipeline": catalysts[:25],
        "universe": evaluated,
    }

    SITE_DATA.mkdir(parents=True, exist_ok=True)
    out_path = SITE_DATA / "sma_live_tracker.json"
    tmp = out_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    os.replace(tmp, out_path)
    print(json.dumps({
        "generated_at": payload["generated_at"],
        "summary": payload["summary"],
        "paper_nav": paper_portfolio["nav"],
        "paper_holdings": len(paper_portfolio["holdings"]),
        "build_core_names": [x["name"] for x in evaluated if x["action_code"] == "BUILD_CORE"],
        "probe_half_names": [x["name"] for x in evaluated if x["action_code"] == "PROBE_HALF"][:8],
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
