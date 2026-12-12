from __future__ import annotations

import json
import os
import re
from datetime import datetime
from pathlib import Path

import pandas as pd


ROOT = Path(__file__).resolve().parents[1]
OUTPUTS = ROOT / "outputs"
TEXT_DIR = Path(os.environ.get("RESTRUCTURING_TEXT_DIR", ROOT / "work" / "cache" / "restructuring_text"))
SITE_DATA = Path(os.environ.get("SITE_DATA_DIR", OUTPUTS / "restructuring-site" / "data"))


def numbers(text: str, patterns: list[str], limit=20) -> list[float]:
    values = []
    for pattern in patterns:
        for match in re.finditer(pattern, text, re.I):
            try:
                value = float(match.group(1).replace(",", ""))
                if value > 0 and value not in values:
                    values.append(value)
            except Exception:
                continue
    return values[:limit]


def money_values(text: str) -> list[float]:
    values = []
    pattern = r"(?:投资款|现金对价|支付|出资|债权金额|债务)[^。；\n]{0,40}?([0-9][0-9,]*(?:\.[0-9]+)?)\s*(亿元|万元|元)"
    scale = {"亿元": 1e8, "万元": 1e4, "元": 1}
    for amount, unit in re.findall(pattern, text):
        value = float(amount.replace(",", "")) * scale[unit]
        if 1e6 <= value <= 1e12 and value not in values:
            values.append(value)
    return values[:30]


def investor_names(text: str) -> list[str]:
    names = []
    patterns = [
        r"产业投资人(?:为|：|系|确定为)?\s*([^，。；\n]{4,60}(?:有限公司|集团|合伙企业))",
        r"财务投资人(?:为|：|包括)?\s*([^，。；\n]{4,60}(?:有限公司|合伙企业|信托计划|基金))",
        r"重整投资人(?:为|：|系|确定为)?\s*([^，。；\n]{4,60}(?:有限公司|集团|合伙企业))",
    ]
    for pattern in patterns:
        for name in re.findall(pattern, text):
            name = re.sub(r"^(?:甲方|乙方|即|分别为)", "", name).strip()
            if name and name not in names:
                names.append(name)
    return names[:12]


def classify_investor(text: str, names: list[str]) -> list[str]:
    source = " ".join(names) + " " + text[:30000]
    types = []
    if re.search(r"国务院国资委|中央企业|央企|中央国有", source):
        types.append("央企/中央国资")
    if re.search(r"(?:省|市|自治区|区|县).*国资委|人民政府国有资产|地方国有|国有独资|国资控股", source):
        types.append("地方国资")
    if re.search(r"产业投资人", source) and not types:
        types.append("民营/产业投资人")
    if re.search(r"信托|私募|基金|资产管理|证券|银行", " ".join(names)):
        types.append("财务投资人")
    return list(dict.fromkeys(types)) or ["待核验"]


def extract_terms(text: str) -> dict:
    prices = numbers(text, [r"(?:按照|以|对价为|认购价格为)[^0-9]{0,12}([0-9]+(?:\.[0-9]+)?)\s*元\s*/?\s*股", r"每股(?:价格|对价)?[^0-9]{0,10}([0-9]+(?:\.[0-9]+)?)\s*元"])
    market_refs = numbers(text, [r"市场参考价[^0-9]{0,20}([0-9]+(?:\.[0-9]+)?)\s*元", r"股票交易均价[^0-9]{0,20}([0-9]+(?:\.[0-9]+)?)\s*元"])
    ratios = numbers(text, [r"每\s*10\s*股[^。；\n]{0,30}?转增\s*([0-9]+(?:\.[0-9]+)?)\s*股"])
    lockups = numbers(text, [r"(?:锁定期|自取得[^。；\n]{0,30}?之日起)[^0-9]{0,15}([0-9]+)\s*个月"])
    pre_shares = numbers(text, [r"转增前(?:公司)?总股本(?:为)?\s*([0-9,]+)\s*股"])
    post_shares = numbers(text, [r"转增后(?:公司)?总股本(?:为|将增至)?\s*([0-9,]+)\s*股"])
    names = investor_names(text)
    return {
        "investor_names": names,
        "investor_types": classify_investor(text, names),
        "investment_prices": prices, "market_reference_prices": market_refs,
        "capital_ratio_per_10": ratios, "lockup_months": lockups,
        "pre_shares": pre_shares[:3], "post_shares": post_shares[:3],
        "money_amounts": money_values(text),
    }


def extract_document(row: pd.Series) -> dict | None:
    aid = str(row["announcement_id"])
    path = TEXT_DIR / f"{aid}.txt"
    if not path.exists():
        return None
    text = path.read_text(encoding="utf-8", errors="ignore")
    return {
        "announcement_id": aid,
        "ann_date": str(row["ann_date"]),
        "title": str(row.get("title", "")),
        "url": str(row.get("url", "")),
        "fields": extract_terms(text),
    }


def unique_values(documents: list[dict], field: str) -> list:
    values = []
    for document in documents:
        for value in document["fields"].get(field, []):
            if value not in values:
                values.append(value)
    return values


def latest_same_document_calculation(documents: list[dict], left: str, right: str, calculate) -> tuple[float | None, dict | None]:
    candidates = []
    for document in documents:
        left_values = document["fields"].get(left, [])
        right_values = document["fields"].get(right, [])
        if not left_values or not right_values:
            continue
        value = calculate(left_values, right_values)
        if value is not None:
            candidates.append((value, document))
    if not candidates:
        return None, None
    value, document = candidates[-1]
    return round(value, 4), {
        "announcement_id": document["announcement_id"],
        "ann_date": document["ann_date"],
        "url": document["url"],
        "pairing_rule": "same_document",
    }


def extract_company(group: pd.DataFrame) -> dict:
    documents = []
    for _, row in group.sort_values("ann_date").iterrows():
        document = extract_document(row)
        if document:
            documents.append(document)

    field_names = (
        "investor_names", "investor_types", "investment_prices", "market_reference_prices",
        "capital_ratio_per_10", "lockup_months", "pre_shares", "post_shares", "money_amounts",
    )
    fields = {field: unique_values(documents, field) for field in field_names}

    discount, discount_source = latest_same_document_calculation(
        documents,
        "investment_prices",
        "market_reference_prices",
        lambda prices, references: 1 - min(prices) / references[0] if references[0] > 0 else None,
    )
    dilution, dilution_source = latest_same_document_calculation(
        documents,
        "pre_shares",
        "post_shares",
        lambda before, after: 1 - before[0] / after[0] if after[0] >= before[0] > 0 else None,
    )

    versioned_fields = []
    for field in ("investment_prices", "market_reference_prices", "capital_ratio_per_10", "pre_shares", "post_shares"):
        versions = {
            tuple(document["fields"].get(field, []))
            for document in documents
            if document["fields"].get(field, [])
        }
        if len(versions) > 1:
            versioned_fields.append(field)

    present = sum(bool(fields[field]) for field in field_names if field != "investor_types")
    confidence = min(1.0, present / 6)
    field_evidence = {
        field: [
            {
                "announcement_id": document["announcement_id"],
                "ann_date": document["ann_date"],
                "title": document["title"],
                "url": document["url"],
                "values": document["fields"][field],
            }
            for document in documents
            if document["fields"].get(field, [])
        ]
        for field in field_names
    }
    return {
        "ts_code": group.iloc[-1]["ts_code"], "name": group.iloc[-1]["name"],
        "latest_date": str(group["ann_date"].astype(str).max()), "documents": int(len(group)),
        "text_documents": len(documents), "extraction_confidence": round(confidence, 2), **fields,
        "max_price_discount": discount,
        "original_holder_dilution": dilution,
        "calculation_sources": {"max_price_discount": discount_source, "original_holder_dilution": dilution_source},
        "field_evidence": field_evidence,
        "versioned_fields": versioned_fields,
        "requires_human_review": confidence < 0.5 or "待核验" in fields["investor_types"] or bool(versioned_fields),
    }


def atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)


def main() -> None:
    evidence = pd.read_csv(OUTPUTS / "restructuring_pdf_evidence.csv", dtype={"ann_date": str, "announcement_id": str})
    companies = [extract_company(group.sort_values("ann_date")) for _, group in evidence.groupby("ts_code")]
    benchmarks = []
    benchmark_path = SITE_DATA / "xinyan_case.json"
    if benchmark_path.exists():
        case = json.loads(benchmark_path.read_text(encoding="utf-8"))
        terms = case["terms"]
        benchmarks.append({
            "ts_code": "300159.SZ", "name": "新研股份", "latest_date": case["as_of"], "documents": 4,
            "text_documents": 4, "extraction_confidence": 1.0,
            "investor_names": [terms["industry_investor"]], "investor_types": ["地方国资", "财务投资人"],
            "investment_prices": [terms["industry_price"], terms["financial_price"]], "market_reference_prices": [],
            "max_price_discount": None, "capital_ratio_per_10": [12.0], "lockup_months": [36.0, 12.0],
            "pre_shares": [terms["pre_shares"]], "post_shares": [terms["post_shares"]],
            "original_holder_dilution": terms["original_holder_dilution"], "money_amounts": [terms["investment_cash"]],
            "requires_human_review": False, "record_type": "curated_benchmark",
            "provenance": {"source": "xinyan_case.json", "sources": case.get("sources", [])},
        })
    companies.sort(key=lambda x: (x["extraction_confidence"], x["latest_date"]), reverse=True)
    payload = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "model": "restructuring-terms-v2-evidence-linked",
        "coverage": {"companies": len(companies), "with_price": sum(bool(x["investment_prices"]) for x in companies), "with_investor": sum(bool(x["investor_names"]) for x in companies), "review_required": sum(x["requires_human_review"] for x in companies)},
        "companies": companies, "benchmarks": benchmarks,
        "disclaimer": "正则抽取结果用于研究筛选；衍生计算只配对同一公告中的字段，所有结论必须回到公告PDF核验。",
    }
    atomic(SITE_DATA / "restructuring_terms.json", payload)
    atomic(OUTPUTS / "restructuring_terms.json", payload)
    print(json.dumps(payload["coverage"], ensure_ascii=False))


if __name__ == "__main__":
    main()
