from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import time
from datetime import datetime
from pathlib import Path

import requests


ROOT = Path(__file__).resolve().parents[1]
TEXT_DIR = ROOT / "work" / "cache" / "restructuring_text"
SITE_DATA = Path(os.environ.get("SITE_DATA_DIR", ROOT / "outputs" / "restructuring-site" / "data"))
QUOTA_STATE_PATH = Path(os.environ.get("ZHIPU_QUOTA_STATE_PATH", "/var/lib/restructuring-agent/zhipu_quota_state.json"))

ZHIPU_API_KEY = os.environ.get("ZHIPU_API_KEY", "").strip()
ZHIPU_API_BASE = os.environ.get("ZHIPU_API_BASE", "https://open.bigmodel.cn/api/coding/paas/v4/chat/completions").strip()
ZHIPU_PRIMARY_MODEL = os.environ.get("ZHIPU_MODEL", "glm-4.7").strip()
FALLBACK_MODELS = [m for m in [ZHIPU_PRIMARY_MODEL, "glm-4.5-air", "glm-4.5", "glm-4.6"] if m]
QUOTA_WINDOW_SECONDS = 5 * 3600       # 智谱 Coding Plan 5小时滚动限额窗口
MIN_CALL_INTERVAL_SECONDS = 4.8 * 3600  # 同一5小时窗口内最多调用1次（避免重复消耗）


def load_json(path: Path, default: dict) -> dict:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def save_json_atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    os.replace(tmp, path)


def read_pdf_excerpt(item: dict, max_chars: int = 380) -> str:
    timeline = item.get("timeline") or []
    if not timeline:
        return ""
    latest_aid = str(timeline[-1].get("announcement_id") or "")
    if not latest_aid:
        return ""
    p = TEXT_DIR / f"{latest_aid}.txt"
    if not p.exists():
        return ""
    text = re.sub(r"\s+", " ", p.read_text(encoding="utf-8", errors="ignore")).strip()
    return text[:max_chars]


def extract_json_object(raw: str) -> dict:
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", (raw or "").strip(), flags=re.S).strip()
    try:
        return json.loads(text)
    except Exception:
        match = re.search(r"\{.*\}", text, flags=re.S)
        if match:
            return json.loads(match.group(0))
        raise


def call_zhipu(prompt: str) -> tuple[dict | None, str, dict, str]:
    """Call Zhipu GLM Coding Plan with thinking disabled for compact 5-hour quota usage."""
    if not ZHIPU_API_KEY:
        return None, "none", {}, "ZHIPU_API_KEY 未配置"

    headers = {"Authorization": f"Bearer {ZHIPU_API_KEY}", "Content-Type": "application/json"}
    last_err = ""
    seen = []
    for model in FALLBACK_MODELS:
        if model in seen:
            continue
        seen.append(model)
        for attempt in range(2):
            try:
                body = {
                    "model": model,
                    "messages": [
                        {
                            "role": "system",
                            "content": (
                                "你是中国A股破产重整特殊机会公募专户（1000万级纯二级组合）的首席投研与风控官。"
                                "严格基于提供的公告与行情数据输出客观研判：不喊买卖、不承诺收益，每只标的必须同时给出"
                                "看多催化逻辑（bull_case）和打脸/否决红线（bear_veto）。严格只返回合法JSON，不要输出markdown代码块或多余解释。"
                            ),
                        },
                        {"role": "user", "content": prompt},
                    ],
                    "temperature": 0.2,
                    "max_tokens": 2000,
                    "thinking": {"type": "disabled"},
                }
                resp = requests.post(ZHIPU_API_BASE, headers=headers, json=body, timeout=75)
                if resp.status_code == 200:
                    data = resp.json()
                    msg = data["choices"][0]["message"]
                    content = (msg.get("content") or "").strip()
                    if not content and msg.get("reasoning_content"):
                        content = msg["reasoning_content"].strip()
                    parsed = extract_json_object(content)
                    return parsed, model, data.get("usage") or {}, ""
                err_text = resp.text[:220]
                last_err = f"{model} HTTP {resp.status_code}: {err_text}"
                if '"1305"' in err_text and attempt == 0:
                    time.sleep(3)
                    continue
                break
            except Exception as exc:
                last_err = f"{model}: {type(exc).__name__}: {exc}"[:220]
                break
    return None, "deterministic-fallback", {}, last_err


def build_deterministic_brief(live: dict, candidates: list[dict], err_msg: str) -> dict:
    summary = live.get("summary") or {}
    core = [x for x in candidates if x["action_code"] == "BUILD_CORE"]
    veto = [x for x in candidates if x["action_code"] == "HARD_VETO"]
    harvest = [x for x in candidates if x["action_code"] == "HARVEST_EXIT"]

    reviews = []
    for item in candidates[:10]:
        px = item.get("price") or {}
        raw_px = px.get("raw_close")
        adv_w = (px.get("adv20_rmb") or 0) / 1e4
        ret20 = px.get("ret20")
        ac = item["action_code"]
        verdict = "优先关注" if ac == "BUILD_CORE" else "折价试探" if ac == "PROBE_HALF" else "逢高兑现" if ac == "HARVEST_EXIT" else "严格回避"
        bull = (
            f"处于{item['stage_label']}黄金窗口，现价¥{raw_px:.2f}位于深度折价安全带，近20日均额{adv_w:,.0f}万满足1000万专户单票100万平滑承接。"
            if ac in {"BUILD_CORE", "PROBE_HALF"} and raw_px
            else f"已推进至{item['stage_label']}阶段，前期事件重估已逐步兑现。"
        )
        bear = (
            f"硬否决触发：{'；'.join(item.get('hard_vetoes') or ['程序风险'])}。"
            if ac == "HARD_VETO"
            else f"若原始股价跌破¥1.15面值红线、法院不予受理/投资人退出，或20日涨幅过热（当前{ret20*100:+.1f}%），则逻辑证伪。"
            if ret20 is not None
            else "若法院裁定不予受理、投资人退出或原始股价跌破¥1.15面值红线，则逻辑证伪。"
        )
        reviews.append({
            "ts_code": item["ts_code"],
            "name": item["name"],
            "stage_label": item["stage_label"],
            "ai_verdict": verdict,
            "confidence": min(92, max(45, int(item.get("sma_score", 60)))),
            "bull_case": bull,
            "bear_veto": bear,
        })

    return {
        "committee_headline": f"今日跟踪 {summary.get('total_tracked', 0)} 家重整标的：{summary.get('BUILD_CORE', 0)} 只核心建仓、{summary.get('PROBE_HALF', 0)} 只折价试探、{summary.get('HARD_VETO', 0)} 只硬否决排雷。",
        "market_regime": "纯二级专户严守1.30–2.50元极度折价满配与表决前兑现纪律；当前模拟组合满配10只分散标的，重点盯防面值红线与程序失败裁定。",
        "top_focus": [f"{x['name']}({x['ts_code']} · {x['stage_label']})" for x in core[:3]],
        "urgent_risks": [f"{x['name']}({x['ts_code']} · {x['stage_label']})" for x in veto[:3]] or [f"{x['name']}进入兑现期" for x in harvest[:2]],
        "stock_reviews": reviews,
        "fallback_note": err_msg,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--force", action="store_true", help="Ignore 5-hour quota cooldown and force an API call")
    args = parser.parse_args()

    live = load_json(SITE_DATA / "sma_live_tracker.json", {})
    universe = live.get("universe") or []
    if not universe:
        raise RuntimeError("sma_live_tracker.json is empty")

    # Pick top 6 BUILD_CORE + 2 PROBE_HALF + 2 HARD_VETO for compact single-batch review
    selected = (
        [x for x in universe if x["action_code"] == "BUILD_CORE"][:6]
        + [x for x in universe if x["action_code"] == "PROBE_HALF"][:2]
        + [x for x in universe if x["action_code"] == "HARD_VETO"][:2]
    )
    compact_inputs = []
    for item in selected:
        px = item.get("price") or {}
        compact_inputs.append({
            "ts_code": item["ts_code"],
            "name": item["name"],
            "stage": item["stage_label"],
            "action": item["action_label"],
            "raw_close": px.get("raw_close"),
            "adv20_wan": round((px.get("adv20_rmb") or 0) / 1e4, 0),
            "ret20_pct": round((px.get("ret20") or 0) * 100, 1) if px.get("ret20") is not None else None,
            "latest_title": item.get("latest_title", "")[:60],
            "pdf_excerpt": read_pdf_excerpt(item, 280),
        })

    input_hash = hashlib.sha256(json.dumps(compact_inputs, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
    quota_state = load_json(QUOTA_STATE_PATH, {})
    prev_brief = load_json(SITE_DATA / "zhipu_ai_brief.json", {})
    now_ts = time.time()
    last_ok_ts = float(quota_state.get("last_success_ts") or 0.0)
    elapsed = now_ts - last_ok_ts

    # 5-hour rolling quota guard: reuse active cached brief if within 4.8h window and no --force
    reuse_cached = (
        not args.force
        and prev_brief.get("status") == "active"
        and prev_brief.get("stock_reviews")
        and elapsed < MIN_CALL_INTERVAL_SECONDS
    )

    if reuse_cached:
        payload = {
            **prev_brief,
            "quota_policy": {
                "window_hours": 5,
                "mode": "cached_within_5h_window",
                "next_refresh_in_minutes": max(0, int((MIN_CALL_INTERVAL_SECONDS - elapsed) / 60)),
                "last_api_call_at": quota_state.get("last_success_at"),
                "calls_today": int(quota_state.get("calls_today", 1)),
            },
        }
        status = "active"
        model_used = prev_brief.get("model", ZHIPU_PRIMARY_MODEL)
    else:
        prompt = (
            "请基于以下今日A股破产重整专户重点标的（含最新公告PDF正文节选与流动性数据），生成一份JSON格式的《投委会每日研判》：\n"
            f"汇总统计：{json.dumps(live.get('summary', {}), ensure_ascii=False)}\n"
            f"重点标的：{json.dumps(compact_inputs, ensure_ascii=False)}\n\n"
            "请严格输出如下JSON结构（键名完全一致，不要markdown代码块）：\n"
            '{"committee_headline":"一句40字内今日总览","market_regime":"60字内组合仓位与风控节奏判断",'
            '"top_focus":["标的名称与核心理由1","标的名称与核心理由2","标的名称与核心理由3"],'
            '"urgent_risks":["风险标的与具体雷点1","风险标的与具体雷点2"],'
            '"stock_reviews":[{"ts_code":"代码","name":"名称","stage_label":"阶段","ai_verdict":"优先关注|折价试探|逢高兑现|严格回避","confidence":75,"bull_case":"40字内看多催化逻辑","bear_veto":"40字内打脸与硬否决红线"}]}'
        )
        parsed, model_used, usage, err_msg = call_zhipu(prompt)
        today_str = datetime.now().strftime("%Y-%m-%d")
        calls_today = int(quota_state.get("calls_today", 0)) if quota_state.get("calls_date") == today_str else 0

        if parsed and isinstance(parsed, dict) and "stock_reviews" in parsed:
            status = "active"
            calls_today += 1
            save_json_atomic(QUOTA_STATE_PATH, {
                "last_success_ts": now_ts,
                "last_success_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "last_input_hash": input_hash,
                "last_model": model_used,
                "calls_date": today_str,
                "calls_today": calls_today,
            })
            payload = {
                "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "provider": "Zhipu GLM Coding Plan",
                "model": model_used,
                "status": status,
                "usage": usage,
                "error": "",
                "quota_policy": {
                    "window_hours": 5,
                    "mode": "live_api_fresh",
                    "next_refresh_in_minutes": int(MIN_CALL_INTERVAL_SECONDS / 60),
                    "last_api_call_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "calls_today": calls_today,
                },
                **parsed,
            }
        elif prev_brief.get("status") == "active" and prev_brief.get("stock_reviews"):
            # Preserve previous real GLM analysis instead of overwriting with fallback during temporary 5h limit
            status = "active"
            model_used = prev_brief.get("model", ZHIPU_PRIMARY_MODEL)
            payload = {
                **prev_brief,
                "error": err_msg,
                "quota_policy": {
                    "window_hours": 5,
                    "mode": "preserved_on_rate_limit",
                    "last_api_call_at": quota_state.get("last_success_at"),
                    "calls_today": calls_today,
                },
            }
        else:
            status = "fallback"
            brief = build_deterministic_brief(live, selected, err_msg)
            payload = {
                "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "provider": "Zhipu GLM Coding Plan",
                "model": model_used,
                "status": status,
                "usage": usage,
                "error": err_msg,
                "quota_policy": {
                    "window_hours": 5,
                    "mode": "fallback",
                    "calls_today": calls_today,
                },
                **brief,
            }

    SITE_DATA.mkdir(parents=True, exist_ok=True)
    save_json_atomic(SITE_DATA / "zhipu_ai_brief.json", payload)

    # Emit unified machine-readable supervision snapshot for s9 Grok bot
    pp = live.get("paper_portfolio") or {}
    bt = load_json(SITE_DATA / "sma_backtest.json", {})
    core_m = (bt.get("strategies") or {}).get("sma_core", {}).get("metrics") or {}
    bond_m = (bt.get("strategies") or {}).get("sma_bond_plus", {}).get("metrics") or {}
    s9_payload = {
        "site": "https://cz.becoming.fund/",
        "repo": "https://github.com/caijing666666/cz-restructuring-sma",
        "supervisor": "s9",
        "generated_at": payload["generated_at"],
        "health": {
            "pipeline_ok": bool(live.get("generated_at")),
            "ai_status": status,
            "ai_model": model_used,
            "ai_error": payload["error"],
            "stale_threshold_hours": 18,
        },
        "portfolio_10m": {
            "nav": pp.get("nav"),
            "total_return": pp.get("total_return"),
            "total_equity_rmb": pp.get("total_equity"),
            "invested_weight": pp.get("invested_weight"),
            "holdings_count": len(pp.get("holdings") or []),
            "holdings": [{"ts_code": h["ts_code"], "name": h["name"], "pnl_pct": h.get("pnl_pct"), "stage": h.get("current_stage")} for h in (pp.get("holdings") or [])],
        },
        "signals_summary": live.get("summary") or {},
        "top_build_core": [{"ts_code": x["ts_code"], "name": x["name"], "stage": x["stage_label"], "price": (x.get("price") or {}).get("raw_close")} for x in universe if x["action_code"] == "BUILD_CORE"][:8],
        "hard_veto_alerts": [{"ts_code": x["ts_code"], "name": x["name"], "vetoes": x.get("hard_vetoes") or []} for x in universe if x["action_code"] == "HARD_VETO"][:8],
        "backtest_snapshot": {
            "pure_secondary_cagr": core_m.get("cagr"),
            "bond_plus_cagr": bond_m.get("cagr"),
            "deployed_roic_annual": core_m.get("deployed_roic_annual"),
            "sharpe": bond_m.get("sharpe"),
            "max_drawdown": core_m.get("max_drawdown"),
        },
        "endpoints": {
            "status": "https://cz.becoming.fund/data/s9_status.json",
            "live_tracker": "https://cz.becoming.fund/data/sma_live_tracker.json",
            "backtest": "https://cz.becoming.fund/data/sma_backtest.json",
            "ai_brief": "https://cz.becoming.fund/data/zhipu_ai_brief.json",
            "pipeline_health": "https://cz.becoming.fund/data/pipeline_health.json",
        },
    }
    s9_path = SITE_DATA / "s9_status.json"
    s9_tmp = s9_path.with_suffix(".json.tmp")
    s9_tmp.write_text(json.dumps(s9_payload, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    os.replace(s9_tmp, s9_path)

    print(json.dumps({
        "status": status,
        "model": model_used,
        "reviews": len(payload.get("stock_reviews", [])),
        "s9_status": "written",
        "error": payload["error"][:160],
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
