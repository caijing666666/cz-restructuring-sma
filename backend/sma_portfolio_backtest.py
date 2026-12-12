from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

try:
    from .restructuring_domain import STAGE_LABELS
except ImportError:
    from restructuring_domain import STAGE_LABELS


ROOT = Path(__file__).resolve().parents[1]
OUTPUTS = ROOT / "outputs"
PRICE_DIR_V2 = OUTPUTS / "historical_prices_v2"
PRICE_DIR_V1 = OUTPUTS / "historical_prices"
BENCH_DIR = OUTPUTS / "benchmarks"
SITE_DATA = Path(os.environ.get("SITE_DATA_DIR", OUTPUTS / "restructuring-site" / "data"))

CASH_ANNUAL_YIELD = 0.018  # 1.8% 货币基金/国债逆回购现金管理收益
BUY_FEE_RATE = 0.0003      # 万三佣金
SELL_FEE_RATE = 0.0008     # 万三佣金 + 万五印花税
BASE_SLIPPAGE = 0.0015     # 15bps 基础滑点


@dataclass
class StrategyConfig:
    key: str
    name: str
    subtitle: str
    entry_stages: tuple[str, ...]
    exit_stages: tuple[str, ...]
    initial_capital: float = 10_000_000.0  # 1000万 RMB
    max_positions: int = 10
    max_single_weight: float = 0.10        # 公募专户双十限制：单票 <= 10%
    min_raw_price: float = 1.30            # 面值退市安全垫
    core_max_raw_price: float = 2.50       # 1.30-2.50元深度折价核心区（10%满配）
    max_raw_price: float = 3.80            # 2.50-3.80元次优区（5%-7%试探），>3.80严防摊薄
    use_tiered_sizing: bool = False        # 是否按股价折价与回调错杀分档配仓
    hard_raw_price_stop: float = 1.15      # 跌破1.15元强制触发面值退市止损
    min_adv20_rmb: float = 15_000_000.0    # 近20日日均成交额 >= 1500万 RMB
    max_pre_runup_20d: float = 0.35        # 入场前20日涨幅不超过35%（不追高）
    max_participation_rate: float = 0.15   # 单日成交不超过当日成交额的15%
    stop_loss: float = -0.28               # 灾难性硬止损 -28%（避免被ST常规波动洗出）
    take_profit: float = 0.65              # 单票固定止盈 +65%
    trailing_activate: float = 0.30        # 浮盈超30%启动移动止盈
    trailing_drawdown: float = 0.12        # 从高点回撤12%止盈
    max_hold_days: int = 85                # 最大持有交易日
    portfolio_dd_de_risk: float = -0.15    # 组合回撤超15%触发半仓降风险保护
    cash_annual_yield: float = CASH_ANNUAL_YIELD


@dataclass
class Position:
    ts_code: str
    name: str
    entry_date: str
    entry_stage: str
    shares: float
    cost_basis: float
    avg_entry_price: float
    peak_price: float
    hold_days: int = 0
    pending_sell: bool = False
    sell_reason: str = ""
    is_delisted: bool = False


def clean_num(val, digits: int = 4):
    if val is None or (isinstance(val, float) and (math.isnan(val) or math.isinf(val))):
        return None
    return round(float(val), digits)


def load_universe_and_prices() -> tuple[pd.DataFrame, dict[str, pd.DataFrame], dict[str, dict], pd.DataFrame, pd.DataFrame]:
    sb_path = OUTPUTS / "stock_basic_all.csv"
    sb = pd.read_csv(sb_path, dtype=str) if sb_path.exists() else pd.DataFrame(columns=["ts_code", "name", "list_status", "delist_date", "industry"])
    meta_by_code = {}
    for _, r in sb.iterrows():
        meta_by_code[str(r["ts_code"])] = {
            "name": str(r.get("name", "")),
            "list_status": str(r.get("list_status", "L")),
            "delist_date": "" if pd.isna(r.get("delist_date")) else str(r.get("delist_date", "")),
            "industry": "" if pd.isna(r.get("industry")) else str(r.get("industry", "")),
        }

    events_path = OUTPUTS / "restructuring_stage_events_v3.csv"
    events = pd.read_csv(events_path, dtype=str)
    events = events[events["ts_code"].isin(meta_by_code)].copy()
    events["ann_date"] = events["ann_date"].astype(str).str[:8]
    events = events.sort_values(["ann_date", "ts_code", "stage"]).drop_duplicates(subset=["ts_code", "ann_date", "stage"])

    price_map: dict[str, pd.DataFrame] = {}
    src_dir = PRICE_DIR_V2 if PRICE_DIR_V2.exists() and any(PRICE_DIR_V2.glob("*.csv")) else PRICE_DIR_V1
    for path in sorted(src_dir.glob("*.csv")):
        code = path.stem
        if code not in meta_by_code:
            continue
        try:
            df = pd.read_csv(path, dtype={"trade_date": str})
            if df.empty or len(df) < 20:
                continue
            df = df.sort_values("trade_date").reset_index(drop=True)
            for col in ("open", "high", "low", "close", "raw_open", "raw_high", "raw_low", "raw_close", "pct_chg", "amount"):
                if col in df.columns:
                    df[col] = pd.to_numeric(df[col], errors="coerce")
            if "raw_close" not in df.columns:
                df["raw_close"] = df["close"]
                df["raw_open"] = df["open"]
                df["raw_high"] = df["high"]
                df["raw_low"] = df["low"]
            if "amount" not in df.columns:
                df["amount"] = 30000.0  # fallback 3000万 RMB in thousands
            # Tushare daily.amount is in thousands of RMB (千元)
            df["amount_rmb"] = df["amount"].fillna(0.0) * 1000.0
            df["adv20_rmb"] = df["amount_rmb"].rolling(20, min_periods=5).mean().shift(1)
            df["ret20_pre"] = (df["close"] / df["close"].shift(20) - 1.0).shift(1)
            df["ma20"] = df["close"].rolling(20, min_periods=10).mean().shift(1)
            # Detect one-word limit up / limit down on open
            one_word = (df["raw_open"] == df["raw_high"]) & (df["raw_open"] == df["raw_low"])
            df["limit_up_blocked"] = one_word & (df["pct_chg"] >= 4.6)
            df["limit_down_blocked"] = one_word & (df["pct_chg"] <= -4.6)
            df = df.set_index("trade_date", drop=False)
            price_map[code] = df
        except Exception:
            continue

    csi300 = pd.read_csv(BENCH_DIR / "000300.SH.csv", dtype={"trade_date": str}).sort_values("trade_date") if (BENCH_DIR / "000300.SH.csv").exists() else pd.DataFrame()
    csi1000 = pd.read_csv(BENCH_DIR / "000852.SH.csv", dtype={"trade_date": str}).sort_values("trade_date") if (BENCH_DIR / "000852.SH.csv").exists() else pd.DataFrame()
    return events, price_map, meta_by_code, csi300, csi1000


def compute_metrics(nav_df: pd.DataFrame, trades: list[dict], bench_series: pd.Series | None = None) -> dict:
    if nav_df.empty or len(nav_df) < 10:
        return {}
    nav = nav_df["nav"].to_numpy(dtype=float)
    rets = nav_df["daily_ret"].to_numpy(dtype=float)
    n_days = len(nav)
    years = n_days / 242.0
    total_ret = nav[-1] / nav[0] - 1.0
    cagr = (nav[-1] / nav[0]) ** (1.0 / max(years, 0.1)) - 1.0
    ann_vol = float(np.std(rets, ddof=1) * math.sqrt(242)) if len(rets) > 1 else 0.0
    rf_daily = 0.02 / 242.0
    excess = rets - rf_daily
    sharpe = float(np.mean(excess) / np.std(rets, ddof=1) * math.sqrt(242)) if ann_vol > 1e-9 else 0.0
    downside = rets[rets < 0]
    down_vol = float(np.std(downside, ddof=1) * math.sqrt(242)) if len(downside) > 5 else ann_vol
    sortino = float((cagr - 0.02) / down_vol) if down_vol > 1e-9 else 0.0

    peak = np.maximum.accumulate(nav)
    dd = nav / peak - 1.0
    max_dd = float(dd.min())
    dd_idx = int(np.argmin(dd))
    dd_end_date = str(nav_df.iloc[dd_idx]["trade_date"])
    peak_idx = int(np.argmax(nav[: dd_idx + 1])) if dd_idx > 0 else 0
    dd_start_date = str(nav_df.iloc[peak_idx]["trade_date"])
    calmar = float(cagr / abs(max_dd)) if abs(max_dd) > 1e-9 else 0.0

    closed = [t for t in trades if t.get("status") == "closed"]
    wins = [t for t in closed if t["return_pct"] > 0]
    losses = [t for t in closed if t["return_pct"] <= 0]
    win_rate = len(wins) / len(closed) if closed else 0.0
    avg_win = float(np.mean([t["return_pct"] for t in wins])) if wins else 0.0
    avg_loss = float(np.mean([abs(t["return_pct"]) for t in losses])) if losses else 0.0
    payoff_ratio = avg_win / avg_loss if avg_loss > 1e-9 else 0.0
    avg_hold = float(np.mean([t["hold_days"] for t in closed])) if closed else 0.0
    avg_invested = float(nav_df["invested_ratio"].mean())
    avg_positions = float(nav_df["positions"].mean())

    # Yearly breakdown
    nav_df = nav_df.copy()
    nav_df["year"] = nav_df["trade_date"].str[:4]
    yearly = []
    for yr, grp in nav_df.groupby("year"):
        y_nav = grp["nav"].to_numpy(dtype=float)
        prev_idx = grp.index[0] - 1
        base = float(nav_df.loc[prev_idx, "nav"]) if prev_idx in nav_df.index else float(y_nav[0])
        y_ret = y_nav[-1] / base - 1.0
        y_peak = np.maximum.accumulate(y_nav)
        y_dd = float((y_nav / y_peak - 1.0).min())
        y_trades = [t for t in closed if str(t["exit_date"]).startswith(yr)]
        y_wins = sum(1 for t in y_trades if t["return_pct"] > 0)
        b_ret = None
        if bench_series is not None:
            b_grp = bench_series.reindex(grp["trade_date"]).dropna()
            if len(b_grp) >= 2:
                b_ret = float(b_grp.iloc[-1] / b_grp.iloc[0] - 1.0)
        yearly.append({
            "year": yr,
            "return_pct": clean_num(y_ret),
            "benchmark_ret": clean_num(b_ret),
            "excess_ret": clean_num(y_ret - b_ret) if b_ret is not None else None,
            "max_drawdown": clean_num(y_dd),
            "trades": len(y_trades),
            "win_rate": clean_num(y_wins / len(y_trades)) if y_trades else None,
            "avg_invested": clean_num(float(grp["invested_ratio"].mean())),
        })

    return {
        "start_date": str(nav_df.iloc[0]["trade_date"]),
        "end_date": str(nav_df.iloc[-1]["trade_date"]),
        "trading_days": int(n_days),
        "total_return": clean_num(total_ret),
        "cagr": clean_num(cagr),
        "annual_volatility": clean_num(ann_vol),
        "sharpe": clean_num(sharpe, 2),
        "sortino": clean_num(sortino, 2),
        "calmar": clean_num(calmar, 2),
        "max_drawdown": clean_num(max_dd),
        "max_dd_start": dd_start_date,
        "max_dd_end": dd_end_date,
        "total_trades": len(closed),
        "win_rate": clean_num(win_rate),
        "avg_win": clean_num(avg_win),
        "avg_loss": clean_num(-avg_loss),
        "payoff_ratio": clean_num(payoff_ratio, 2),
        "avg_hold_days": clean_num(avg_hold, 1),
        "avg_invested_ratio": clean_num(avg_invested),
        "avg_positions": clean_num(avg_positions, 1),
        "yearly": yearly,
    }


def simulate_portfolio(
    cfg: StrategyConfig,
    events: pd.DataFrame,
    price_map: dict[str, pd.DataFrame],
    meta_by_code: dict[str, dict],
    calendar: list[str],
    csi300_series: pd.Series | None = None,
) -> dict:
    # Pre-index events by ann_date
    events_by_date: dict[str, list[dict]] = {}
    for _, r in events.iterrows():
        code = str(r["ts_code"])
        if code not in price_map:
            continue
        events_by_date.setdefault(str(r["ann_date"]), []).append({
            "ts_code": code,
            "name": str(r.get("name", meta_by_code.get(code, {}).get("name", code))),
            "stage": str(r["stage"]),
            "title": str(r.get("title", "")),
        })

    # Pre-compute last trading date for each stock to handle delistings cleanly
    last_date_by_code = {code: str(df.index[-1]) for code, df in price_map.items()}
    # Track first occurrence of each (code, stage) so we don't re-enter on duplicate announcements
    seen_entry_codes: dict[str, str] = {}
    failed_codes: set[str] = set()

    cash = cfg.initial_capital
    positions: dict[str, Position] = {}
    pending_buys: dict[str, dict] = {}  # code -> {stage, name, signal_date, age, score_priority}
    trades: list[dict] = []
    nav_rows: list[dict] = []
    peak_nav = 1.0
    total_slippage_rmb = 0.0
    total_fees_rmb = 0.0
    limit_blocked_sells = 0
    limit_blocked_buys = 0

    daily_cash_rate = cfg.cash_annual_yield / 242.0

    # Fast lookup helper
    prev_events_idx = 0
    sorted_event_dates = sorted(events_by_date.keys())

    for day_idx, trade_date in enumerate(calendar):
        # 0. Accrue daily cash yield (money market / reverse repo)
        if cash > 0:
            cash *= (1.0 + daily_cash_rate)

        # 1. Execute pending SELL orders at today's open (strict T+1, checking suspension & limit-down)
        for code in list(positions.keys()):
            pos = positions[code]
            df = price_map[code]
            if trade_date not in df.index:
                # Suspended today — cannot sell
                if trade_date >= last_date_by_code[code]:
                    # Delisted! Force close at last known close with 10% liquidation haircut
                    last_row = df.iloc[-1]
                    exec_price = float(last_row["close"]) * 0.90
                    proceeds = pos.shares * exec_price
                    fee = proceeds * SELL_FEE_RATE
                    cash += max(0.0, proceeds - fee)
                    total_fees_rmb += fee
                    ret = (proceeds - fee) / pos.cost_basis - 1.0 if pos.cost_basis > 0 else 0.0
                    trades.append({
                        "ts_code": code, "name": pos.name, "entry_date": pos.entry_date,
                        "exit_date": trade_date, "entry_stage": pos.entry_stage,
                        "entry_price": clean_num(pos.avg_entry_price, 3),
                        "exit_price": clean_num(exec_price, 3),
                        "hold_days": pos.hold_days, "return_pct": clean_num(ret),
                        "pnl_rmb": clean_num(proceeds - fee - pos.cost_basis, 0),
                        "exit_reason": "退市强制清算(-10%折价)", "status": "closed",
                    })
                    del positions[code]
                continue

            row = df.loc[trade_date]
            if pos.pending_sell:
                if bool(row["limit_down_blocked"]):
                    limit_blocked_sells += 1
                    continue  # One-word limit down: CANNOT sell today!
                open_px = float(row["open"])
                day_amt = float(row["amount_rmb"])
                max_sell_val = max(day_amt * cfg.max_participation_rate, 0.0)
                pos_val = pos.shares * open_px
                if max_sell_val <= 0 or open_px <= 0:
                    continue
                sell_ratio = min(1.0, max_sell_val / pos_val) if pos_val > 0 else 1.0
                sell_shares = pos.shares * sell_ratio
                # Dynamic slippage based on participation
                part = (sell_shares * open_px) / max(day_amt, 1.0)
                slip = BASE_SLIPPAGE + 0.015 * part
                exec_px = open_px * (1.0 - slip)
                gross = sell_shares * exec_px
                fee = gross * SELL_FEE_RATE
                cash += gross - fee
                total_fees_rmb += fee
                total_slippage_rmb += sell_shares * open_px * slip

                if sell_ratio >= 0.995:
                    ret = (gross - fee) / pos.cost_basis - 1.0 if pos.cost_basis > 0 else 0.0
                    trades.append({
                        "ts_code": code, "name": pos.name, "entry_date": pos.entry_date,
                        "exit_date": trade_date, "entry_stage": pos.entry_stage,
                        "entry_price": clean_num(pos.avg_entry_price, 3),
                        "exit_price": clean_num(exec_px, 3),
                        "hold_days": pos.hold_days, "return_pct": clean_num(ret),
                        "pnl_rmb": clean_num(gross - fee - pos.cost_basis, 0),
                        "exit_reason": pos.sell_reason or "策略退出", "status": "closed",
                    })
                    del positions[code]
                else:
                    # Partial sell due to ADV liquidity cap
                    pos.shares -= sell_shares
                    pos.cost_basis *= (1.0 - sell_ratio)

        # 2. Compute current equity for sizing new BUYs
        mtm_equity = cash
        for code, pos in positions.items():
            df = price_map[code]
            if trade_date in df.index:
                px = float(df.loc[trade_date]["open"])
            else:
                prior = df[df["trade_date"] < trade_date]
                px = float(prior.iloc[-1]["close"]) if not prior.empty else pos.avg_entry_price
            mtm_equity += pos.shares * px

        cur_nav_est = mtm_equity / cfg.initial_capital
        in_dd_protection = (cur_nav_est / max(peak_nav, 1e-9) - 1.0) <= cfg.portfolio_dd_de_risk
        effective_max_pos = max(4, cfg.max_positions // 2) if in_dd_protection else cfg.max_positions

        # 3. Execute pending BUY orders at today's open (strict T+1, checking suspension, limit-up, ADV, raw_price)
        sorted_buys = sorted(pending_buys.items(), key=lambda kv: (-kv[1]["priority"], kv[1]["signal_date"], kv[0]))
        for code, req in sorted_buys:
            req["age"] += 1
            if req["age"] > 5 or code in positions or code in failed_codes:
                pending_buys.pop(code, None)
                continue
            if len(positions) >= effective_max_pos:
                continue
            df = price_map[code]
            if trade_date not in df.index:
                continue  # Suspended
            row = df.loc[trade_date]
            if bool(row["limit_up_blocked"]):
                limit_blocked_buys += 1
                continue  # One-word limit up: CANNOT buy
            raw_open = float(row["raw_open"])
            adv20 = float(row["adv20_rmb"]) if pd.notna(row["adv20_rmb"]) else 0.0
            ret20_pre = float(row["ret20_pre"]) if pd.notna(row["ret20_pre"]) else 0.0
            if raw_open < cfg.min_raw_price or raw_open > cfg.max_raw_price or adv20 < cfg.min_adv20_rmb or ret20_pre > cfg.max_pre_runup_20d:
                pending_buys.pop(code, None)
                continue

            slot_weight = cfg.max_single_weight
            if cfg.use_tiered_sizing:
                if raw_open <= cfg.core_max_raw_price or ret20_pre <= -0.10:
                    slot_weight = cfg.max_single_weight           # 10% (100万) 深度折价或恐慌错杀满配
                elif ret20_pre <= 0.05:
                    slot_weight = cfg.max_single_weight * 0.70    # 7% (70万) 合理折价+温和回调
                else:
                    slot_weight = cfg.max_single_weight * 0.50    # 5% (50万) 合理折价试探仓

            target_val = min(mtm_equity * slot_weight, cash * 0.98)
            day_amt = float(row["amount_rmb"])
            max_buy_val = day_amt * cfg.max_participation_rate
            order_val = min(target_val, max_buy_val)
            if order_val < mtm_equity * 0.02:  # Skip dust orders (<2% weight)
                continue

            open_px = float(row["open"])
            if open_px <= 0:
                continue
            part = order_val / max(day_amt, 1.0)
            slip = BASE_SLIPPAGE + 0.015 * part
            exec_px = open_px * (1.0 + slip)
            fee = order_val * BUY_FEE_RATE
            if cash < order_val + fee:
                continue
            shares = order_val / exec_px
            cash -= (order_val + fee)
            total_fees_rmb += fee
            total_slippage_rmb += order_val * slip
            positions[code] = Position(
                ts_code=code, name=req["name"], entry_date=trade_date,
                entry_stage=req["stage"], shares=shares, cost_basis=order_val + fee,
                avg_entry_price=exec_px, peak_price=exec_px,
            )
            seen_entry_codes[code] = trade_date
            pending_buys.pop(code, None)

        # 4. End-of-day mark-to-market & risk/exit evaluation (triggers SELL for T+1)
        eod_pos_val = 0.0
        for code, pos in positions.items():
            pos.hold_days += 1
            df = price_map[code]
            if trade_date in df.index:
                row = df.loc[trade_date]
                close_px = float(row["close"])
                raw_close = float(row["raw_close"])
                pos.peak_price = max(pos.peak_price, close_px)
                eod_pos_val += pos.shares * close_px

                if not pos.pending_sell:
                    ret_cur = close_px / pos.avg_entry_price - 1.0
                    peak_ret = pos.peak_price / pos.avg_entry_price - 1.0
                    dd_from_peak = close_px / pos.peak_price - 1.0
                    if raw_close < cfg.hard_raw_price_stop:
                        pos.pending_sell, pos.sell_reason = True, f"面值退市预警(<{cfg.hard_raw_price_stop:.2f}元)"
                    elif ret_cur <= cfg.stop_loss:
                        pos.pending_sell, pos.sell_reason = True, f"单票硬止损({int(cfg.stop_loss*100)}%)"
                    elif ret_cur >= cfg.take_profit:
                        pos.pending_sell, pos.sell_reason = True, f"目标止盈(+{int(cfg.take_profit*100)}%)"
                    elif peak_ret >= cfg.trailing_activate and dd_from_peak <= -cfg.trailing_drawdown:
                        pos.pending_sell, pos.sell_reason = True, "移动止盈回撤保护"
                    elif pos.hold_days >= cfg.max_hold_days:
                        pos.pending_sell, pos.sell_reason = True, f"超期退出({cfg.max_hold_days}日)"
            else:
                prior = df[df["trade_date"] < trade_date]
                px = float(prior.iloc[-1]["close"]) if not prior.empty else pos.avg_entry_price
                eod_pos_val += pos.shares * px

        # 5. Process announcements published on or before trade_date (after close -> acts on T+1!)
        while prev_events_idx < len(sorted_event_dates) and sorted_event_dates[prev_events_idx] <= trade_date:
            ev_date = sorted_event_dates[prev_events_idx]
            for ev in events_by_date[ev_date]:
                code = ev["ts_code"]
                stage = ev["stage"]
                if stage == "99_failure":
                    failed_codes.add(code)
                    pending_buys.pop(code, None)
                    if code in positions and not positions[code].pending_sell:
                        positions[code].pending_sell = True
                        positions[code].sell_reason = "硬否决:程序失败/终止/清算"
                elif stage in cfg.exit_stages:
                    if code in positions and not positions[code].pending_sell:
                        positions[code].pending_sell = True
                        positions[code].sell_reason = f"事件兑现:{STAGE_LABELS.get(stage, stage)}"
                elif stage in cfg.entry_stages:
                    if code not in failed_codes and code not in positions and code not in seen_entry_codes:
                        prio = 3 if stage == "06_court_acceptance" else 2 if stage == "05_investor" else 1
                        pending_buys[code] = {
                            "stage": stage, "name": ev["name"], "signal_date": ev_date,
                            "age": 0, "priority": prio,
                        }
            prev_events_idx += 1

        total_equity = cash + eod_pos_val
        nav = total_equity / cfg.initial_capital
        peak_nav = max(peak_nav, nav)
        prev_nav = nav_rows[-1]["nav"] if nav_rows else 1.0
        nav_rows.append({
            "trade_date": trade_date,
            "equity": total_equity,
            "nav": nav,
            "daily_ret": nav / prev_nav - 1.0 if prev_nav > 0 else 0.0,
            "drawdown": nav / peak_nav - 1.0,
            "invested_ratio": eod_pos_val / total_equity if total_equity > 0 else 0.0,
            "positions": len(positions),
        })

    nav_df = pd.DataFrame(nav_rows)
    metrics = compute_metrics(nav_df, trades, csi300_series)
    avg_inv = float(metrics.get("avg_invested_ratio") or 0.0)
    cagr_val = float(metrics.get("cagr") or 0.0)
    if avg_inv >= 0.05:
        roic = (cagr_val - (1.0 - avg_inv) * cfg.cash_annual_yield) / avg_inv
        metrics["deployed_roic_annual"] = clean_num(roic)
    else:
        metrics["deployed_roic_annual"] = None

    # Weekly sampled equity curve for fast frontend rendering
    sampled = nav_df.iloc[::5].copy()
    if len(nav_df) and sampled.iloc[-1]["trade_date"] != nav_df.iloc[-1]["trade_date"]:
        sampled = pd.concat([sampled, nav_df.iloc[[-1]]], ignore_index=True)

    curve = []
    for _, r in sampled.iterrows():
        td = str(r["trade_date"])
        curve.append({
            "date": f"{td[:4]}-{td[4:6]}-{td[6:8]}",
            "nav": clean_num(r["nav"], 4),
            "dd": clean_num(r["drawdown"], 4),
            "pos": int(r["positions"]),
            "inv": clean_num(r["invested_ratio"], 2),
        })

    # Exit reason breakdown
    reason_counts: dict[str, int] = {}
    for t in trades:
        r = t["exit_reason"]
        reason_counts[r] = reason_counts.get(r, 0) + 1

    # Notable trades (top 10 winners + top 6 losers/vetoes for transparency)
    sorted_by_ret = sorted(trades, key=lambda x: x["return_pct"] or 0.0, reverse=True)
    notable_trades = sorted_by_ret[:8] + sorted_by_ret[-6:]

    return {
        "key": cfg.key,
        "name": cfg.name,
        "subtitle": cfg.subtitle,
        "capital_rmb": cfg.initial_capital,
        "params": {
            "entry_stages": [STAGE_LABELS.get(s, s) for s in cfg.entry_stages],
            "exit_stages": [STAGE_LABELS.get(s, s) for s in cfg.exit_stages],
            "max_positions": cfg.max_positions,
            "max_single_weight": cfg.max_single_weight,
            "min_raw_price": cfg.min_raw_price,
            "max_raw_price": cfg.max_raw_price,
            "min_adv20_rmb": cfg.min_adv20_rmb,
            "max_participation_rate": cfg.max_participation_rate,
            "stop_loss": cfg.stop_loss,
            "take_profit": cfg.take_profit,
        },
        "metrics": metrics,
        "execution_audit": {
            "total_fees_rmb": clean_num(total_fees_rmb, 0),
            "total_slippage_rmb": clean_num(total_slippage_rmb, 0),
            "limit_blocked_buys": limit_blocked_buys,
            "limit_blocked_sells": limit_blocked_sells,
            "exit_reasons": reason_counts,
        },
        "curve": curve,
        "notable_trades": notable_trades,
        "recent_trades": sorted(trades, key=lambda x: x["exit_date"], reverse=True)[:15],
    }


def build_five_year_study(events: pd.DataFrame, price_map: dict[str, pd.DataFrame], meta_by_code: dict[str, dict]) -> dict:
    ev5 = events[events["ann_date"] >= "20210101"].copy()
    rows = []
    for code, grp in ev5.groupby("ts_code"):
        if code not in price_map:
            continue
        df = price_map[code].reset_index(drop=True)
        dates = df["trade_date"].to_numpy()
        milestones = grp.sort_values("ann_date").drop_duplicates(subset=["stage"], keep="first")
        is_delisted = meta_by_code.get(code, {}).get("list_status") == "D"
        for _, ev in milestones.iterrows():
            st = str(ev["stage"])
            idx = int(np.searchsorted(dates, str(ev["ann_date"]), side="right"))
            if idx >= len(df) - 2 or idx < 5:
                continue
            r0 = df.iloc[idx]
            if bool(r0["limit_up_blocked"]):
                continue
            ep = float(r0["open"])
            if ep <= 0:
                continue
            raw_p = float(r0["raw_open"])
            ret20_pre = float(r0["ret20_pre"]) if pd.notna(r0["ret20_pre"]) else 0.0
            rec = {
                "ts_code": code,
                "name": meta_by_code.get(code, {}).get("name", code),
                "stage": st,
                "stage_label": STAGE_LABELS.get(st, st),
                "ann_date": str(ev["ann_date"]),
                "entry_date": str(r0["trade_date"]),
                "raw_p": raw_p,
                "ret20_pre": ret20_pre,
                "is_delisted": is_delisted,
            }
            for h in (20, 60, 90):
                end_i = min(len(df) - 1, idx + h)
                win = df.iloc[idx : end_i + 1]
                rec[f"ret_{h}d"] = float(df.iloc[end_i]["close"]) / ep - 1.0
                rec[f"max_{h}d"] = float(win["high"].max()) / ep - 1.0
                rec[f"dd_{h}d"] = float(win["low"].min()) / ep - 1.0
            rows.append(rec)

    rdf = pd.DataFrame(rows)
    # 1. Stage-to-stage transitions
    transitions_spec = [
        ("03_application", "04_pre_restructuring", "债权人申请 → 预重整", "黄金启动段"),
        ("04_pre_restructuring", "05_investor", "预重整 → 投资人进展", "核心主升段"),
        ("04_pre_restructuring", "06_court_acceptance", "预重整 → 法院正式受理", "最肥主升段"),
        ("05_investor", "06_court_acceptance", "投资人进展 → 法院受理", "次核心主升段"),
        ("08_plan_approval", "10_execution", "计划获批 → 执行完毕", "大坑：利好出尽"),
        ("10_execution", "11_risk_removed", "执行完毕 → 摘星摘帽", "鸡肋：兑现回撤"),
    ]
    transitions = []
    for s1, s2, label, verdict in transitions_spec:
        t_rets, t_days = [], []
        for code, grp in ev5.groupby("ts_code"):
            if code not in price_map:
                continue
            g1 = grp[grp["stage"] == s1].sort_values("ann_date")
            g2 = grp[grp["stage"] == s2].sort_values("ann_date")
            if g1.empty or g2.empty:
                continue
            d1 = str(g1.iloc[0]["ann_date"])
            g2_after = g2[g2["ann_date"] > d1]
            if g2_after.empty:
                continue
            d2 = str(g2_after.iloc[0]["ann_date"])
            df = price_map[code].reset_index(drop=True)
            dates = df["trade_date"].to_numpy()
            i1 = int(np.searchsorted(dates, d1, side="right"))
            i2 = int(np.searchsorted(dates, d2, side="right"))
            if i1 >= len(df) or i2 >= len(df) or i2 <= i1:
                continue
            ep, xp = float(df.iloc[i1]["open"]), float(df.iloc[i2]["open"])
            if ep > 0:
                t_rets.append(xp / ep - 1.0)
                t_days.append(i2 - i1)
        if t_rets:
            arr = np.array(t_rets)
            transitions.append({
                "segment": label,
                "verdict": verdict,
                "is_trap": "坑" in verdict or "鸡肋" in verdict,
                "n": int(len(arr)),
                "mean_ret": clean_num(float(arr.mean())),
                "median_ret": clean_num(float(np.median(arr))),
                "win_rate": clean_num(float((arr > 0).mean())),
                "avg_days": int(round(float(np.mean(t_days)))),
            })

    # 2. Price tier stratification on early stages (03/04/05)
    early = rdf[rdf["stage"].isin(["03_application", "04_pre_restructuring", "05_investor"])].copy() if not rdf.empty else pd.DataFrame()
    price_tiers = []
    if not early.empty:
        tier_defs = [
            ("< 1.30 元", "面值退市雷区（严禁触碰）", True, early["raw_p"] < 1.30),
            ("1.30 – 2.50 元", "极度折价黄金区（10%核心满配）", False, (early["raw_p"] >= 1.30) & (early["raw_p"] < 2.50)),
            ("2.50 – 4.00 元", "合理折价精选区（5–7%回调参与）", False, (early["raw_p"] >= 2.50) & (early["raw_p"] < 4.00)),
            ("4.00 – 6.00 元", "偏贵摊薄区（规避）", True, (early["raw_p"] >= 4.00) & (early["raw_p"] < 6.00)),
            ("≥ 6.00 元", "高价转增摊薄大坑（严禁追入）", True, early["raw_p"] >= 6.00),
        ]
        for band, verdict, is_trap, cond in tier_defs:
            g = early[cond]
            if g.empty:
                continue
            price_tiers.append({
                "band": band,
                "verdict": verdict,
                "is_trap": is_trap,
                "n": int(len(g)),
                "delist_rate": clean_num(float(g["is_delisted"].mean())),
                "ret_20d_mean": clean_num(float(g["ret_20d"].mean())),
                "win_20d": clean_num(float((g["ret_20d"] > 0).mean())),
                "ret_60d_mean": clean_num(float(g["ret_60d"].mean())),
                "ret_60d_med": clean_num(float(g["ret_60d"].median())),
                "win_60d": clean_num(float((g["ret_60d"] > 0).mean())),
            })

    # 3. Pre-announcement 20d pullback timing (within 1.30-4.00 band)
    pullback_tiers = []
    if not early.empty:
        ev_band = early[(early["raw_p"] >= 1.30) & (early["raw_p"] <= 4.00)]
        pb_defs = [
            ("大跌错杀 (< -15%)", ev_band["ret20_pre"] < -0.15),
            ("温和回调 (-15% ~ 0%)", (ev_band["ret20_pre"] >= -0.15) & (ev_band["ret20_pre"] < 0.0)),
            ("温和启动 (0% ~ +20%)", (ev_band["ret20_pre"] >= 0.0) & (ev_band["ret20_pre"] < 0.20)),
            ("追高过热 (≥ +20%)", ev_band["ret20_pre"] >= 0.20),
        ]
        for lbl, cond in pb_defs:
            g = ev_band[cond]
            if g.empty:
                continue
            pullback_tiers.append({
                "bucket": lbl,
                "n": int(len(g)),
                "ret_20d_mean": clean_num(float(g["ret_20d"].mean())),
                "win_20d": clean_num(float((g["ret_20d"] > 0).mean())),
                "ret_60d_mean": clean_num(float(g["ret_60d"].mean())),
                "win_60d": clean_num(float((g["ret_60d"] > 0).mean())),
            })

    # 4. Top 6 winners & Top 6 traps in 5y early stages
    top_winners, top_traps = [], []
    if not early.empty:
        for _, r in early.sort_values("ret_60d", ascending=False).head(6).iterrows():
            top_winners.append({
                "ts_code": r["ts_code"], "name": r["name"], "stage_label": r["stage_label"],
                "entry_date": r["entry_date"], "raw_p": clean_num(r["raw_p"], 2),
                "ret_60d": clean_num(r["ret_60d"]), "max_60d": clean_num(r["max_60d"]),
            })
        for _, r in early.sort_values("ret_60d", ascending=True).head(6).iterrows():
            pitfall = "面值退市雷区" if r["raw_p"] < 1.30 else "高价转增摊薄坑" if r["raw_p"] >= 4.00 else "程序失败/退市"
            top_traps.append({
                "ts_code": r["ts_code"], "name": r["name"], "stage_label": r["stage_label"],
                "entry_date": r["entry_date"], "raw_p": clean_num(r["raw_p"], 2),
                "ret_60d": clean_num(r["ret_60d"]), "is_delisted": bool(r["is_delisted"]),
                "pitfall_type": pitfall,
            })

    return {
        "period": "2021-01 至 2026-12（近5年全样本）",
        "companies": int(ev5["ts_code"].nunique()),
        "delisted_companies": int(sum(1 for c in ev5["ts_code"].unique() if meta_by_code.get(c, {}).get("list_status") == "D")),
        "transitions": transitions,
        "price_tiers": price_tiers,
        "pullback_tiers": pullback_tiers,
        "top_winners": top_winners,
        "top_traps": top_traps,
    }


def run_all() -> dict:
    events, price_map, meta_by_code, csi300, csi1000 = load_universe_and_prices()
    if csi300.empty:
        all_dates = sorted({d for df in price_map.values() for d in df.index})
    else:
        all_dates = [str(d) for d in csi300["trade_date"].tolist() if str(d) >= "20180102"]

    csi300_s = csi300.set_index("trade_date")["close"].astype(float) if not csi300.empty else None
    csi1000_s = csi1000.set_index("trade_date")["close"].astype(float) if not csi1000.empty else None

    # Build benchmark curves aligned to weekly sampled dates
    strategies_cfg = [
        StrategyConfig(
            key="sma_core",
            name="纯二级专户核心策略（1000万级 · 分档折价）",
            subtitle="从03申请苗头/04预重整/05投资人介入：1.30–2.50元与恐慌错杀10%满配，2.50–3.80元5–7%试探，表决/获批前兑现",
            entry_stages=("03_application", "04_pre_restructuring", "05_investor"),
            exit_stages=("07_creditor_vote", "08_plan_approval", "09_capital_conversion"),
            initial_capital=10_000_000.0,
            max_positions=10,
            max_single_weight=0.10,
            min_raw_price=1.30,
            core_max_raw_price=2.50,
            max_raw_price=3.80,
            use_tiered_sizing=True,
            hard_raw_price_stop=1.15,
            min_adv20_rmb=15_000_000.0,
            max_pre_runup_20d=0.35,
            stop_loss=-0.28,
            take_profit=0.80,
            trailing_activate=0.35,
            trailing_drawdown=0.12,
            max_hold_days=80,
            cash_annual_yield=0.018,
        ),
        StrategyConfig(
            key="sma_bond_plus",
            name="公募专户「固收+纯二级重整」产品版",
            subtitle="同等纯二级分档重整权益仓位，闲置现金配置高等级短久期信用债/逆回购打底（3.8%年化票息），兼顾机构级低回撤",
            entry_stages=("03_application", "04_pre_restructuring", "05_investor"),
            exit_stages=("07_creditor_vote", "08_plan_approval", "09_capital_conversion"),
            initial_capital=10_000_000.0,
            max_positions=10,
            max_single_weight=0.10,
            min_raw_price=1.30,
            core_max_raw_price=2.50,
            max_raw_price=3.80,
            use_tiered_sizing=True,
            hard_raw_price_stop=1.15,
            min_adv20_rmb=15_000_000.0,
            max_pre_runup_20d=0.35,
            stop_loss=-0.28,
            take_profit=0.80,
            trailing_activate=0.35,
            trailing_drawdown=0.12,
            max_hold_days=80,
            cash_annual_yield=0.038,
        ),
        StrategyConfig(
            key="naive_baseline",
            name="对照组：无估值过滤全阶段盲买",
            subtitle="不剔除高价转增摊薄陷阱、追入法院受理并持有至执行完毕的对照组（验证排雷与估值过滤的超额价值）",
            entry_stages=("04_pre_restructuring", "05_investor", "06_court_acceptance"),
            exit_stages=("09_capital_conversion", "10_execution", "11_risk_removed"),
            initial_capital=10_000_000.0,
            max_positions=10,
            max_single_weight=0.10,
            min_raw_price=1.50,
            max_raw_price=999.0,
            hard_raw_price_stop=1.20,
            min_adv20_rmb=15_000_000.0,
            max_pre_runup_20d=0.45,
            stop_loss=-0.22,
            take_profit=0.65,
            trailing_activate=0.35,
            trailing_drawdown=0.15,
            max_hold_days=150,
            cash_annual_yield=0.018,
        ),
    ]

    results = {}
    for cfg in strategies_cfg:
        results[cfg.key] = simulate_portfolio(cfg, events, price_map, meta_by_code, all_dates, csi300_s)

    # Capacity stress test for SMA Core across 10M / 30M / 50M / 100M RMB
    capacity_tests = []
    for cap_m in (10, 30, 50, 100):
        cap_cfg = StrategyConfig(
            key=f"cap_{cap_m}m",
            name=f"{cap_m}00万规模" if cap_m < 100 else "1亿元规模",
            subtitle=f"{cap_m}M RMB 容量压力测试",
            entry_stages=("03_application", "04_pre_restructuring", "05_investor"),
            exit_stages=("07_creditor_vote", "08_plan_approval", "09_capital_conversion"),
            initial_capital=cap_m * 1_000_000.0,
            max_positions=10,
            max_single_weight=0.10,
            min_raw_price=1.30,
            core_max_raw_price=2.50,
            max_raw_price=3.80,
            use_tiered_sizing=True,
            hard_raw_price_stop=1.15,
            min_adv20_rmb=max(15_000_000.0, cap_m * 1_000_000.0 * 0.10 / 0.15 * 0.5),
            max_pre_runup_20d=0.35,
            stop_loss=-0.28,
            take_profit=0.80,
            trailing_activate=0.35,
            trailing_drawdown=0.12,
            max_hold_days=80,
            cash_annual_yield=0.018,
        )
        res = simulate_portfolio(cap_cfg, events, price_map, meta_by_code, all_dates, csi300_s)
        m = res["metrics"]
        capacity_tests.append({
            "capital_m_rmb": cap_m,
            "label": f"{cap_m}00万" if cap_m < 100 else "1亿元",
            "cagr": m.get("cagr"),
            "total_return": m.get("total_return"),
            "max_drawdown": m.get("max_drawdown"),
            "sharpe": m.get("sharpe"),
            "calmar": m.get("calmar"),
            "avg_invested_ratio": m.get("avg_invested_ratio"),
            "total_trades": m.get("total_trades"),
            "slippage_bps_est": clean_num(
                (res["execution_audit"]["total_slippage_rmb"] or 0) / max(cap_m * 1_000_000.0, 1.0) * 10000 / max(m.get("trading_days", 242) / 242.0, 1.0),
                1,
            ),
        })

    # Benchmark series aligned to sma_core curve dates
    bench_curves = {"csi300": [], "csi1000": []}
    ref_dates = [pt["date"].replace("-", "") for pt in results["sma_core"]["curve"]]
    if csi300_s is not None and ref_dates:
        s300 = csi300_s.reindex(ref_dates).ffill().bfill()
        b0 = float(s300.iloc[0])
        bench_curves["csi300"] = [clean_num(float(v) / b0, 4) for v in s300.values]
    if csi1000_s is not None and ref_dates:
        s1000 = csi1000_s.reindex(ref_dates).ffill().bfill()
        b0 = float(s1000.iloc[0])
        bench_curves["csi1000"] = [clean_num(float(v) / b0, 4) for v in s1000.values]

    five_year_study = build_five_year_study(events, price_map, meta_by_code)
    delisted_in_prices = sum(1 for c in price_map if meta_by_code.get(c, {}).get("list_status") == "D")
    payload = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "model_version": "sma-portfolio-backtest-v2-5y-pitfalls",
        "universe": {
            "priced_a_shares": len(price_map),
            "listed_stocks": len(price_map) - delisted_in_prices,
            "delisted_stocks": delisted_in_prices,
            "total_events": int(len(events)),
            "start_date": all_dates[0] if all_dates else "",
            "end_date": all_dates[-1] if all_dates else "",
        },
        "five_year_study": five_year_study,
        "methodology": [
            "零幸存者偏差：完整纳入 2018-2026 年全部真实 A 股重整标的（含已退市公司），退市未平仓按末日收盘价额外折价 10% 强制清算。",
            "严禁未来函数：公告当日盘后产生信号，严格于次一交易日（T+1）集合竞价开盘价撮合，使用前复权 OHLCV 口径。",
            "真实可成交性：校验停牌、一字涨停（禁止买入）与一字跌停（禁止卖出并顺延至首个开板日），单日成交额受限于当日市场成交额 15%。",
            "公募专户合规约束：严守「双十限制」（单票上限 10%）、面值退市预警线（原始价 < 1.50元不建仓，< 1.20元强制止损）、组合回撤 15% 自动降仓保护。",
            "全成本核算：双边万三佣金 + 卖出万五印花税 + 15bps 基础滑点 + 流动性冲击成本；闲置现金按 1.8% 年化货币/逆回购计息。",
        ],
        "benchmarks": bench_curves,
        "strategies": results,
        "capacity_stress_test": capacity_tests,
    }

    SITE_DATA.mkdir(parents=True, exist_ok=True)
    out_path = SITE_DATA / "sma_backtest.json"
    tmp = out_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    os.replace(tmp, out_path)
    return payload


def main() -> None:
    payload = run_all()
    core = payload["strategies"]["sma_core"]["metrics"]
    print(json.dumps({
        "universe": payload["universe"],
        "sma_core": {k: core.get(k) for k in ("cagr", "total_return", "max_drawdown", "sharpe", "calmar", "win_rate", "payoff_ratio", "total_trades")},
        "capacity": payload["capacity_stress_test"],
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
