from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path

import requests


ROOT = Path(__file__).resolve().parents[1]
SITE_DATA = Path(os.environ.get("SITE_DATA_DIR", ROOT / "outputs" / "restructuring-site" / "data"))
API_URL = os.environ.get("MINIMAX_API_URL", "https://api.minimaxi.com/v1/chat/completions")
MODEL = os.environ.get("MINIMAX_MODEL", "MiniMax-M2.7")
SYSTEM_PROMPT = """你是持续运行的A股上市公司破产重整研究智能体。你的职责是根据给定的公开公告证据形成研究优先级，不承诺收益，不臆造公告中没有的事实。

原则：
1. 区分已发生事实、条件性风险提示和推测。
2. 缺少转增价格、投资人身份、法院裁定或债权人会议结果时，必须降低置信度。
3. 只能输出“重点研究、等待核验、排除”三类研究结论，不输出买卖、仓位或收益承诺。
4. 只能从输入候选中选择，不得新增股票。
5. 输出严格JSON，不要Markdown。"""


def compact_candidate(item: dict) -> dict:
    evidence = {key: values[:2] for key, values in item.get("evidence", {}).items() if values}
    return {
        "ts_code": item["ts_code"], "name": item["name"], "latest_date": item["latest_date"],
        "stage": item["stage"], "rule_score": item["score"], "rule_action": item["action"],
        "score_components": item["components"], "evidence": evidence, "risks": item.get("risks", []),
        "terms_summary": item.get("terms_summary", {}),
    }


def attach_terms(candidates: list[dict], terms_payload: dict) -> list[dict]:
    terms_by_code = {row.get("ts_code"): row for row in [*terms_payload.get("companies", []), *terms_payload.get("benchmarks", [])]}
    fields = (
        "extraction_confidence", "investor_names", "investor_types", "investment_prices",
        "capital_ratio_per_10", "lockup_months", "original_holder_dilution", "requires_human_review",
    )
    for candidate in candidates:
        source = terms_by_code.get(candidate.get("ts_code"), {})
        candidate["terms_summary"] = {key: source.get(key) for key in fields if key in source}
    return candidates


def build_prompt(candidates: list[dict]) -> str:
    schema = {
        "research_overview": "一句话概括当前重整研究池",
        "actions": [{
            "ts_code": "000000.SZ", "name": "公司", "decision": "重点研究|等待核验|排除",
            "confidence": 0.0, "review_priority": 0, "reason": "基于证据的结论",
            "evidence_basis": ["已核验事实"], "catalysts": ["下一关键验证点"], "risks": ["主要风险"],
        }],
        "watch_next": ["未来24小时需要检查的事项"],
    }
    return "请分析以下候选并按给定结构输出JSON。至少覆盖前5名，最多10名。\n输出结构：" + json.dumps(schema, ensure_ascii=False) + "\n候选：" + json.dumps(candidates, ensure_ascii=False)


def parse_json(content: str) -> dict:
    content = content.strip()
    content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content, flags=re.I)
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", content, re.S)
        if not match:
            raise
        return json.loads(match.group(0))


def apply_risk_guard(raw: dict, universe: dict[str, dict], usage: dict | None = None) -> dict:
    actions = []
    for row in raw.get("actions", []):
        code = str(row.get("ts_code", ""))
        if code not in universe:
            continue
        aliases = {"等待": "等待核验", "回避": "排除"}
        requested_decision = aliases.get(row.get("decision"), row.get("decision"))
        decision = requested_decision if requested_decision in {"重点研究", "等待核验", "排除"} else "等待核验"
        confidence = max(0.0, min(1.0, float(row.get("confidence", 0))))
        review_priority = max(0, min(100, int(float(row.get("review_priority", 0)))))
        source = universe[code]
        actions.append({
            "ts_code": code, "name": source["name"], "decision": decision,
            "confidence": round(confidence, 2), "review_priority": review_priority,
            "reason": str(row.get("reason", ""))[:300],
            "evidence_basis": [str(x)[:160] for x in row.get("evidence_basis", [])[:4]],
            "catalysts": [str(x)[:120] for x in row.get("catalysts", [])[:4]],
            "risks": [str(x)[:120] for x in row.get("risks", [])[:4]],
            "human_review_required": True, "rule_score": source["score"],
        })
    actions.sort(key=lambda row: (-row["review_priority"], -row["confidence"], -row["rule_score"]))
    return {
        "status": "active", "provider": "MiniMax", "model": MODEL,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "research_overview": str(raw.get("research_overview") or raw.get("market_view", ""))[:500],
        "actions": actions, "watch_next": [str(x)[:160] for x in raw.get("watch_next", [])[:8]],
        "usage": usage or {},
        "guardrails": {"mode": "research_only", "trade_instructions": False, "target_weights": False, "human_review_required": True},
    }


def error_payload(message: str) -> dict:
    return {
        "status": "degraded", "provider": "MiniMax", "model": MODEL,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "message": message[:300], "actions": [], "watch_next": [],
        "guardrails": {"mode": "research_only", "trade_instructions": False, "target_weights": False},
    }


def deterministic_payload(candidates: list[dict], message: str = "") -> dict:
    decision_map = {"重点研究": "重点研究", "排除/复核": "排除"}
    actions = []
    for candidate in candidates[:10]:
        risks = [str(item.get("label", "")) for item in candidate.get("risks", []) if item.get("label")]
        actions.append(
            {
                "ts_code": candidate["ts_code"],
                "name": candidate["name"],
                "decision": decision_map.get(candidate.get("action"), "等待核验"),
                "confidence": round(min(0.9, max(0.2, float(candidate.get("score", 0)) / 100)), 2),
                "review_priority": int(candidate.get("score", 0)),
                "reason": str(candidate.get("advice", "按规则证据分排序，等待人工核验。"))[:300],
                "evidence_basis": [
                    f"当前阶段：{candidate.get('stage', 'other')}",
                    f"当前证据分：{candidate.get('score', 0)}",
                    f"已解析公告：{candidate.get('parse_ok', 0)}/{candidate.get('documents', 0)}",
                ],
                "catalysts": ["下一项法院、投资人或重整方案公开证据"],
                "risks": risks[:4],
                "human_review_required": True,
                "rule_score": int(candidate.get("score", 0)),
            }
        )
    counts = {decision: sum(row["decision"] == decision for row in actions) for decision in ("重点研究", "等待核验", "排除")}
    return {
        "status": "deterministic",
        "provider": "Rule Engine",
        "model": "evidence-score-v2-current-state",
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "research_overview": f"规则复核覆盖 {len(actions)} 个项目：重点研究 {counts['重点研究']}，等待核验 {counts['等待核验']}，排除 {counts['排除']}。",
        "message": message[:300],
        "actions": actions,
        "watch_next": ["核对最新公告主体、法院程序状态、投资人身份及方案经济条款"],
        "usage": {},
        "guardrails": {"mode": "research_only", "trade_instructions": False, "target_weights": False, "human_review_required": True},
    }


def main() -> None:
    target = SITE_DATA / "ai_decision.json"
    try:
        intelligence = json.loads((SITE_DATA / "intelligence.json").read_text(encoding="utf-8"))
        terms_path = SITE_DATA / "restructuring_terms.json"
        terms_payload = json.loads(terms_path.read_text(encoding="utf-8")) if terms_path.exists() else {"companies": []}
        candidates = attach_terms(intelligence["opportunities"][:12], terms_payload)
        try:
            key = os.environ["MINIMAX_API_KEY"]
            response = requests.post(
                API_URL,
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={
                    "model": MODEL, "messages": [{"role": "system", "content": SYSTEM_PROMPT + "\n条款抽取置信度低于0.5或requires_human_review为真时，只能作为待核验线索，不得作为确定事实。估值判断必须说明相对重整投资价的溢价、投资人性质和原股东稀释风险。"}, {"role": "user", "content": build_prompt([compact_candidate(x) for x in candidates])}],
                    "temperature": 0.2, "max_tokens": 3500,
                }, timeout=180,
            )
            response.raise_for_status()
            response_data = response.json()
            content = response_data["choices"][0]["message"]["content"]
            raw = parse_json(content)
            payload = apply_risk_guard(raw, {x["ts_code"]: x for x in candidates}, response_data.get("usage", {}))
        except Exception as exc:
            payload = deterministic_payload(candidates, f"AI provider unavailable: {type(exc).__name__}")
    except Exception as exc:
        payload = error_payload(f"{type(exc).__name__}: {exc}")
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(".json.tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, target)
    print(json.dumps({"status": payload["status"], "model": payload["model"], "actions": len(payload["actions"]), "generated_at": payload["generated_at"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
