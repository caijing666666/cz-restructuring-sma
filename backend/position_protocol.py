from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from datetime import datetime
from pathlib import Path

try:
    from .restructuring_domain import STAGE_LABELS, STAGE_SEQUENCE
except ImportError:
    from restructuring_domain import STAGE_LABELS, STAGE_SEQUENCE


ROOT = Path(__file__).resolve().parents[1]
SITE_DATA = Path(os.environ.get("SITE_DATA_DIR", ROOT / "outputs" / "restructuring-site" / "data"))
MODEL_VERSION = "position-research-protocol-v1-provisional"
PRICE_SCHEMA_VERSION = "qfq-ohlc-v1"
MIN_STAGE_SAMPLE = 20
MAX_PRICE_AGE_DAYS = 5
STAGE_LIMITS = {
    "04_pre_restructuring": 25,
    "05_investor": 25,
    "06_court_acceptance": 50,
    "07_creditor_vote": 60,
    "08_plan_approval": 60,
    "09_capital_conversion": 40,
    "10_execution": 25,
    "11_risk_removed": 0,
}
ENTRY_SIGNALS = {"高优先研究", "次优先研究"}
PRICE_RISK_SIGNALS = {"价格风险", "结果期风险"}


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def load_json(data_dir: Path, name: str, fallback: dict | None = None) -> dict:
    path = data_dir / name
    if not path.exists() and fallback is not None:
        return fallback
    return json.loads(path.read_text(encoding="utf-8"))


def stage_index(stage: str) -> int:
    return STAGE_SEQUENCE.index(stage) if stage in STAGE_SEQUENCE else -1


def days_old(value: str, as_of: str) -> int | None:
    try:
        current = datetime.strptime(str(as_of)[:8], "%Y%m%d")
        observed = datetime.strptime(str(value)[:8], "%Y%m%d")
        return (current - observed).days
    except (TypeError, ValueError):
        return None


def missing(value) -> bool:
    return value is None or value == [] or value == ""


def review_for(queue: dict, ts_code: str) -> dict | None:
    return next((item.get("review") for item in queue.get("items", []) if item.get("ts_code") == ts_code), None)


def backtest_for(payload: dict, stage: str) -> dict | None:
    return next((row for row in payload.get("stages", []) if row.get("stage") == stage), None)


def project_protocol(
    opportunity: dict,
    signal: dict | None,
    terms: dict,
    review: dict | None,
    stage_backtest: dict,
    timing_quality: dict,
    as_of: str,
) -> dict:
    lifecycle = opportunity.get("lifecycle", {})
    stage = str(lifecycle.get("current_stage") or opportunity.get("stage", "other"))
    hard_blocks: list[dict] = []
    warnings: list[str] = []

    def block(code: str, label: str, category: str) -> None:
        if not any(item["code"] == code for item in hard_blocks):
            hard_blocks.append({"code": code, "label": label, "category": category})

    terminal = stage == "99_failure"
    if terminal:
        block("terminal_failure", "已出现程序失败、清算或终止上市等终局事实", "法律与退市")
    if stage not in STAGE_LIMITS and not terminal:
        block("stage_too_early", "尚未进入可定义仓位路径的重整节点", "程序阶段")

    review_decision = (review or {}).get("decision")
    if review_decision != "已核验":
        label = "人工复核标记为需修正" if review_decision == "需修正" else "关键事实尚未完成人工原文核验"
        block("human_review", label, "证据质量")

    if not signal:
        block("missing_price_signal", "没有与项目匹配的价格观察", "行情质量")
        metrics = {}
    else:
        metrics = signal.get("metrics", {})
        schema = str(metrics.get("price_adjustment") or timing_quality.get("price_schema_version") or "")
        if not timing_quality.get("decision_eligible") or schema != PRICE_SCHEMA_VERSION:
            block("unverified_price_schema", "价格不是可验证的前复权 OHLC 口径", "行情质量")
        age = days_old(metrics.get("trade_date", ""), as_of)
        if age is None or age < 0 or age > MAX_PRICE_AGE_DAYS:
            block("stale_price", "行情观察已过期或日期无效", "行情质量")
        if int(metrics.get("bar_count", 0) or 0) < 60:
            block("insufficient_price_history", "不足 60 个交易日，无法判断位置与波动", "行情质量")
        if metrics.get("avg_amount_20d_k_cny") in (None, ""):
            block("missing_liquidity", "缺少近 20 日成交额，无法制定可成交批次", "流动性")

    stage_stats = backtest_for(stage_backtest, stage)
    priced_sample = int((stage_stats or {}).get("priced_companies", 0) or 0)
    if priced_sample < MIN_STAGE_SAMPLE:
        block("uncalibrated_stage", f"当前阶段前复权历史样本仅 {priced_sample} 家，低于 {MIN_STAGE_SAMPLE} 家门槛", "历史验证")

    index = stage_index(stage)
    if index >= stage_index("05_investor") and not terminal:
        if missing(terms.get("investor_names")):
            block("missing_investor", "投资人身份尚未形成可核验证据", "方案经济性")
        if missing(terms.get("investment_prices")):
            block("missing_investment_price", "重整投资价格尚未形成可核验证据", "方案经济性")
    if index >= stage_index("07_creditor_vote") and not terminal:
        if missing(terms.get("capital_ratio_per_10")):
            block("missing_capital_ratio", "转增比例尚未形成可核验证据", "方案经济性")
        if missing(terms.get("original_holder_dilution")):
            block("missing_dilution", "原股东稀释尚未完成同文档测算", "方案经济性")

    signal_name = str((signal or {}).get("signal", ""))
    gain = float(metrics.get("gain_from_signal", 0) or 0)
    position60 = float(metrics.get("position_60d", 0) or 0)
    crowded = signal_name in PRICE_RISK_SIGNALS or gain >= 0.50 or position60 >= 0.80
    if signal_name not in ENTRY_SIGNALS and not terminal:
        block("price_window_closed", "尚未同时满足阶段、回撤、趋势和价格拥挤度条件", "机会窗口")
    if crowded:
        warnings.append("事件预期可能已被价格计入，禁止追涨并进入兑现/减仓复核")

    non_window_blocks = [item for item in hard_blocks if item["code"] != "price_window_closed"]
    if terminal:
        state_code, state_label, target = "exit_review", "退出/回避复核", 0
    elif crowded and not non_window_blocks:
        state_code, state_label, target = "reduce_review", "兑现/减仓复核", min(int(STAGE_LIMITS.get(stage, 0)), 25)
    elif hard_blocks:
        state_code, state_label, target = "entry_blocked", "禁止新建仓", 0
    else:
        target = int(STAGE_LIMITS.get(stage, 0))
        if target <= 25:
            state_code, state_label = "probe_candidate", "试探仓候选"
        else:
            state_code, state_label = "build_candidate", "确认/加仓候选"

    # Missing evidence is not itself proof that the security is high risk. Keep
    # research readiness separate from the underlying investment-risk label.
    risk_level = "极高" if terminal else "高" if crowded else "不可判定" if hard_blocks else "中高"
    source_links = []
    for event in lifecycle.get("timeline", [])[-3:]:
        if event.get("url"):
            source_links.append({"label": event.get("title", "公告原文"), "date": event.get("ann_date", ""), "url": event["url"]})

    target_text = f"单项目风险上限的 {target}%" if state_code not in {"entry_blocked", "exit_review"} else "新仓 0%"
    return {
        "ts_code": opportunity["ts_code"],
        "name": opportunity["name"],
        "stage": stage,
        "stage_label": STAGE_LABELS.get(stage, stage),
        "state_code": state_code,
        "state_label": state_label,
        "risk_level": risk_level,
        "target_pct_of_project_limit": target,
        "target_label": target_text,
        "hard_blocks": hard_blocks,
        "warnings": warnings,
        "opportunity": {
            "signal": signal_name or "无价格观察",
            "reason": (signal or {}).get("reason", "等待合格价格数据"),
            "certainty_score": (signal or {}).get("certainty_score"),
            "odds_score": (signal or {}).get("odds_score"),
            "price_date": metrics.get("trade_date"),
            "next_stage_label": lifecycle.get("next_stage_label"),
            "next_check": lifecycle.get("next_check", ""),
        },
        "entry_plan": {
            "unit": "用户预先批准的单项目风险上限",
            "tranches": [40, 30, 30] if target else [],
            "rule": "首批只验证可成交性；第二批等待价格稳定；第三批必须等待新的法律或方案证据。",
        },
        "exit_plan": {
            "hard_exit": ["法院不予受理、驳回或终止重整", "投资人退出且无替代方案", "表决未通过或法院不批准计划", "转入清算或被决定终止上市"],
            "de_risk": ["相对首信号涨幅达到 50% 或处于 60 日价格区间顶部", "方案稀释、投资价或控制权安排显著劣于原假设", "执行完成后经营与现金流没有按期改善"],
            "normal_tranches": [50, 50],
        },
        "review": review,
        "priced_stage_sample": priced_sample,
        "source_links": source_links,
    }


def build_protocol(
    intelligence: dict,
    timing: dict,
    terms_payload: dict,
    review_queue: dict,
    stage_backtest: dict,
    backfill: dict,
    as_of: str | None = None,
) -> dict:
    as_of = as_of or datetime.now().strftime("%Y%m%d")
    signals = {item["ts_code"]: item for item in timing.get("signals", [])}
    terms = {item["ts_code"]: item for item in terms_payload.get("companies", [])}
    timing_quality = timing.get("data_quality", {})
    projects = [
        project_protocol(
            opportunity,
            signals.get(opportunity["ts_code"]),
            terms.get(opportunity["ts_code"], {}),
            review_for(review_queue, opportunity["ts_code"]),
            stage_backtest,
            timing_quality,
            as_of,
        )
        for opportunity in intelligence.get("opportunities", [])
    ]
    state_order = {"exit_review": 0, "reduce_review": 1, "build_candidate": 2, "probe_candidate": 3, "entry_blocked": 4}
    projects.sort(key=lambda row: (state_order.get(row["state_code"], 9), -len(row["hard_blocks"]), row["ts_code"]))
    states = Counter(project["state_code"] for project in projects)
    blockers = Counter(block["code"] for project in projects for block in project["hard_blocks"])
    reviewed = int(review_queue.get("counts", {}).get("reviewed", 0) or 0)
    priced = int(stage_backtest.get("coverage", {}).get("priced_companies", 0) or 0)
    classified = int(stage_backtest.get("coverage", {}).get("classified_companies", 0) or 0)
    return {
        "generated_at": now_text(),
        "as_of": as_of,
        "model_version": MODEL_VERSION,
        "mode": "human-approved-research-protocol",
        "calibration_status": "blocked" if not any(project["state_code"] in {"probe_candidate", "build_candidate"} for project in projects) else "provisional",
        "summary": {
            "projects": len(projects),
            "entry_candidates": states["probe_candidate"] + states["build_candidate"],
            "reduce_reviews": states["reduce_review"],
            "exit_reviews": states["exit_review"],
            "entry_blocked": states["entry_blocked"],
        },
        "kpis": {
            "decision_eligible_coverage": round((states["probe_candidate"] + states["build_candidate"]) / len(projects), 4) if projects else 0,
            "human_review_coverage": round(reviewed / len(projects), 4) if projects else 0,
            "qfq_company_coverage": round(priced / classified, 4) if classified else 0,
            "hard_block_violation_target": 0,
        },
        "data_quality": {
            "timing_model": timing.get("model"),
            "timing_decision_eligible": bool(timing_quality.get("decision_eligible")),
            "price_schema_version": timing_quality.get("price_schema_version"),
            "qfq_priced_companies": priced,
            "qfq_target_companies": int(backfill.get("target", {}).get("lifecycle_companies", classified) or classified),
            "reviewed_tasks": reviewed,
            "minimum_stage_sample": MIN_STAGE_SAMPLE,
        },
        "blocker_counts": dict(blockers.most_common()),
        "position_path": [
            {"label": "观察", "target_pct": 0, "trigger": "主体、阶段、风险和行情口径未闭环"},
            {"label": "试探", "target_pct": 25, "trigger": "预重整/投资人证据、人工核验和价格窗口同时通过"},
            {"label": "确认", "target_pct": 50, "trigger": "法院正式受理，价格与流动性仍可执行"},
            {"label": "上限", "target_pct": 60, "trigger": "表决/批准、方案经济性和历史样本均通过"},
            {"label": "兑现", "target_pct": 25, "trigger": "计划执行或价格已显著计入预期"},
            {"label": "退出", "target_pct": 0, "trigger": "风险撤销后价值兑现，或任何硬否决条件发生"},
        ],
        "execution_guardrails": [
            "所有比例均相对于用户预先批准的单项目风险上限，不是账户仓位建议。",
            "常规建仓按 40% / 30% / 30% 三批执行；每一批都必须重新检查公告、价格和流动性。",
            "单次计划成交金额不超过近 20 日平均成交额的 2%；该阈值为待回测的保守默认值。",
            "优先使用限价；涨跌停、停牌或无涨跌幅限制首日不得假设可以成交，未成交批次顺延。",
            "硬否决条件触发后停止加仓；清仓速度服从真实可成交性，不制造虚假回测成交。",
        ],
        "regulatory_basis": [
            {"title": "证监会上市公司监管指引第11号", "url": "https://www.csrc.gov.cn/csrc/c100028/c7544550/content.shtml", "effective": "2025-03-14"},
            {"title": "上交所破产重整指引第13号（2025年修订）", "url": "https://www.sse.com.cn/lawandrules/sselawsrules2025/stocks/mainipo/c/c_20250516_10779149.shtml", "effective": "2025-03-14"},
            {"title": "深交所破产重整指引第14号（2025年修订）", "url": "https://www.szse.cn/lawrules/rule/stock/supervision/currency/t20250314_612309.html", "effective": "2025-03-14"},
            {"title": "上交所交易规则（2026年修订）", "url": "https://www.sse.com.cn/aboutus/mediacenter/hotandd/c/c_20260424_10816474.shtml", "effective": "2026-07-06"},
            {"title": "深交所交易规则（2026年修订）", "url": "https://www.szse.cn/lawrules/rule/allrules/bussiness/t20260424_620190.html", "effective": "2026-07-06"},
        ],
        "projects": projects,
        "disclaimer": "本模块是待历史校准、需人工批准的仓位研究协议，不构成针对任何账户或证券的投资建议，也不会自动下单。",
    }


def atomic_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)


def main() -> None:
    parser = argparse.ArgumentParser(description="Build a gated restructuring position research protocol")
    parser.add_argument("--data-dir", type=Path, default=SITE_DATA)
    parser.add_argument("--as-of")
    args = parser.parse_args()
    payload = build_protocol(
        load_json(args.data_dir, "intelligence.json"),
        load_json(args.data_dir, "timing_signals.json", {"signals": [], "data_quality": {}}),
        load_json(args.data_dir, "restructuring_terms.json", {"companies": []}),
        load_json(args.data_dir, "review_queue.json", {"items": [], "counts": {}}),
        load_json(args.data_dir, "stage_backtest_v3.json", {"stages": [], "coverage": {}}),
        load_json(args.data_dir, "historical_backfill_status.json", {"target": {}}),
        args.as_of,
    )
    atomic_json(args.data_dir / "position_protocol.json", payload)
    print(json.dumps({"summary": payload["summary"], "kpis": payload["kpis"], "blockers": payload["blocker_counts"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
