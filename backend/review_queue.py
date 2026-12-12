from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path

try:
    from .restructuring_domain import STAGE_SEQUENCE
except ImportError:
    from restructuring_domain import STAGE_SEQUENCE


ROOT = Path(__file__).resolve().parents[1]
SITE_DATA = Path(os.environ.get("SITE_DATA_DIR", ROOT / "outputs" / "restructuring-site" / "data"))
RESEARCH_DB = Path(os.environ.get("RESEARCH_DB_PATH", ROOT / ".local" / "research.db"))
FIELD_LABELS = {
    "investor_names": "重整投资人",
    "investment_prices": "投资/认购价格",
    "lockup_months": "锁定期",
    "capital_ratio_per_10": "每10股转增比例",
    "original_holder_dilution": "原股东稀释",
}


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def stage_index(stage: str) -> int:
    if stage == "99_failure":
        return len(STAGE_SEQUENCE)
    return STAGE_SEQUENCE.index(stage) if stage in STAGE_SEQUENCE else -1


def evidence_links(company: dict, fields: list[str], fallback: dict) -> list[dict]:
    links = []
    seen = set()
    for field in fields:
        for record in company.get("field_evidence", {}).get(field, []):
            url = str(record.get("url", ""))
            if not url or url in seen:
                continue
            links.append({"label": str(record.get("title", "公告原文")), "url": url, "ann_date": str(record.get("ann_date", ""))})
            seen.add(url)
    fallback_url = str(fallback.get("url", ""))
    if fallback_url and fallback_url not in seen:
        links.append({"label": str(fallback.get("latest_title", "最新公告")), "url": fallback_url, "ann_date": str(fallback.get("latest_date", ""))})
    return links[:4]


def build_item(opportunity: dict, company: dict) -> dict:
    lifecycle = opportunity.get("lifecycle", {})
    current_stage = str(lifecycle.get("current_stage") or opportunity.get("stage", "other"))
    index = stage_index(current_stage)
    reasons = []
    related_fields = []

    def add(code: str, label: str, severity: int, field: str | None = None) -> None:
        reasons.append({"code": code, "label": label, "severity": severity})
        if field and field not in related_fields:
            related_fields.append(field)

    if current_stage == "99_failure":
        add("terminal_fact", "已识别终局失败事件，需核对裁定/摘牌原文和生效状态", 45)
    if int(company.get("text_documents", 0)) < int(company.get("documents", 0)):
        add("parse_gap", "存在尚未形成可核查正文的公告", 32)
    versioned = list(company.get("versioned_fields", []))
    if versioned and current_stage != "99_failure":
        names = "、".join(FIELD_LABELS.get(field, field) for field in versioned)
        add("version_conflict", f"不同公告中的{names}存在版本变化", 35)
        related_fields.extend(field for field in versioned if field not in related_fields)

    required_fields = []
    if index >= STAGE_SEQUENCE.index("05_investor") and current_stage != "99_failure":
        required_fields.extend(("investor_names", "investment_prices", "lockup_months"))
    if index >= STAGE_SEQUENCE.index("07_creditor_vote") and current_stage != "99_failure":
        required_fields.extend(("capital_ratio_per_10", "original_holder_dilution"))
    for field in required_fields:
        value = company.get(field)
        missing = value is None or value == []
        if missing:
            add(f"missing_{field}", f"当前阶段尚未提取到{FIELD_LABELS[field]}", 12, field)

    confidence = float(company.get("extraction_confidence", 0) or 0)
    if confidence < 0.5 and current_stage != "99_failure":
        add("low_confidence", f"条款抽取覆盖度仅 {round(confidence * 100)}%", 15)
    if "待核验" in company.get("investor_types", []) and current_stage != "99_failure":
        add("investor_type_uncertain", "投资人类型包含未核验分类", 8, "investor_types")
    if not reasons:
        add("routine_review", "关键字段较完整，等待例行原文复核", 8)

    missing_weight = min(30, sum(reason["severity"] for reason in reasons if reason["code"].startswith("missing_")))
    other_weight = sum(reason["severity"] for reason in reasons if not reason["code"].startswith("missing_"))
    score = min(100, round(10 + missing_weight + other_weight + int(opportunity.get("score", 0)) * 0.12))
    if any(reason["code"] == "terminal_fact" for reason in reasons):
        score = max(score, 85)
    level = "紧急" if score >= 75 else "优先" if score >= 50 else "常规"
    codes = ",".join(sorted(reason["code"] for reason in reasons))
    task_id = hashlib.sha256(f"{opportunity['ts_code']}|{opportunity.get('latest_date')}|{codes}".encode("utf-8")).hexdigest()[:16]
    return {
        "task_id": task_id,
        "ts_code": opportunity["ts_code"],
        "name": opportunity["name"],
        "priority": score,
        "level": level,
        "current_stage": current_stage,
        "current_stage_label": lifecycle.get("current_stage_label", current_stage),
        "latest_date": str(opportunity.get("latest_date", "")),
        "next_stage_label": lifecycle.get("next_stage_label"),
        "next_check": lifecycle.get("next_check", ""),
        "reasons": sorted(reasons, key=lambda reason: reason["severity"], reverse=True),
        "source_links": evidence_links(company, related_fields, opportunity),
    }


def load_review_statuses(db_path: Path) -> dict[str, dict]:
    if not db_path.exists():
        return {}
    try:
        db = sqlite3.connect(db_path)
        db.row_factory = sqlite3.Row
        columns = {row[1] for row in db.execute("PRAGMA table_info(reviews)")}
        if "task_id" not in columns:
            return {}
        rows = db.execute(
            """SELECT task_id,decision,note,reviewer,created_at,updated_at
            FROM reviews WHERE task_id IS NOT NULL ORDER BY updated_at DESC"""
        )
        return {row["task_id"]: dict(row) for row in rows}
    except sqlite3.Error:
        return {}
    finally:
        if "db" in locals():
            db.close()


def build_queue(intelligence: dict, terms: dict, reviews: dict[str, dict] | None = None) -> dict:
    companies = {company["ts_code"]: company for company in terms.get("companies", [])}
    items = [
        build_item(opportunity, companies.get(opportunity["ts_code"], {}))
        for opportunity in intelligence.get("opportunities", [])
    ]
    review_map = reviews or {}
    for item in items:
        if item["task_id"] in review_map:
            item["review"] = review_map[item["task_id"]]
    items.sort(
        key=lambda item: ("review" not in item, item["priority"], item["latest_date"]),
        reverse=True,
    )
    reason_counts = {}
    for item in items:
        for reason in item["reasons"]:
            reason_counts[reason["code"]] = reason_counts.get(reason["code"], 0) + 1
    reviewed = sum("review" in item for item in items)
    decision_counts = {}
    for item in items:
        decision = item.get("review", {}).get("decision")
        if decision:
            decision_counts[decision] = decision_counts.get(decision, 0) + 1
    return {
        "generated_at": now_text(),
        "model_version": "human-review-queue-v2",
        "counts": {
            "tasks": len(items),
            "pending": len(items) - reviewed,
            "reviewed": reviewed,
            "urgent": sum(item["level"] == "紧急" for item in items),
            "priority": sum(item["level"] == "优先" for item in items),
            "routine": sum(item["level"] == "常规" for item in items),
        },
        "reason_counts": reason_counts,
        "decision_counts": decision_counts,
        "items": items,
        "disclaimer": "核验队列按证据缺口和程序风险排序；完成核验必须回到公告原文，不代表投资建议。",
    }


def atomic_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the evidence-gap human review queue")
    parser.add_argument("--data-dir", type=Path, default=SITE_DATA)
    parser.add_argument("--db", type=Path, default=RESEARCH_DB)
    args = parser.parse_args()
    intelligence = json.loads((args.data_dir / "intelligence.json").read_text(encoding="utf-8"))
    terms = json.loads((args.data_dir / "restructuring_terms.json").read_text(encoding="utf-8"))
    payload = build_queue(intelligence, terms, load_review_statuses(args.db))
    atomic_json(args.data_dir / "review_queue.json", payload)
    print(json.dumps({"counts": payload["counts"], "reason_counts": payload["reason_counts"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
