from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pandas as pd
import requests
try:
    from pypdf import PdfReader
except ImportError:  # Allows rule and scoring tests without the optional PDF runtime.
    PdfReader = None

try:
    from .restructuring_domain import (
        STAGE_LABELS,
        STAGE_SEQUENCE,
        find_terminal_risks,
        infer_stage as infer_lifecycle_stage,
        is_subject_noise,
        lifecycle_guidance,
    )
except ImportError:
    from restructuring_domain import (
        STAGE_LABELS,
        STAGE_SEQUENCE,
        find_terminal_risks,
        infer_stage as infer_lifecycle_stage,
        is_subject_noise,
        lifecycle_guidance,
    )


ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "work" / "cache"
PDF_DIR = CACHE / "restructuring_pdfs"
TEXT_DIR = CACHE / "restructuring_text"
OUTPUTS = ROOT / "outputs"
SITE_DATA = OUTPUTS / "restructuring-site" / "data"
CNINFO = "https://www.cninfo.com.cn"
HEADERS = {"User-Agent": "Mozilla/5.0", "Referer": "https://www.cninfo.com.cn/"}

FIELD_PATTERNS = {
    "investors": [
        r"确定[^。；\n]{2,100}(?:为|作为)(?:产业|财务|重整)投资人",
        r"(?:产业|财务|重整)投资人[^。；\n]{0,50}(?:签署|签订)[^。；\n]{0,80}(?:协议|合同)",
    ],
    "capital_price": [
        r"(?:转增股票|转增股份|重整投资)[^。；\n]{0,80}?(?:价格|对价)[^0-9]{0,12}([0-9]+(?:\.[0-9]+)?)\s*元[/／]?股",
        r"每股[^0-9]{0,12}([0-9]+(?:\.[0-9]+)?)\s*元[^。；\n]{0,30}(?:受让|认购)",
    ],
    "capital_ratio": [
        r"每\s*10\s*股[^。；\n]{0,40}?转增\s*([0-9]+(?:\.[0-9]+)?)\s*股",
    ],
    "debt_reduction": [
        r"(?:债务|债权)[^。；\n]{0,80}?(?:豁免|削减|减免|清偿)[^。；\n]{0,100}",
        r"普通债权[^。；\n]{0,120}(?:清偿率|清偿比例)[^。；\n]{0,40}",
    ],
    "creditor_meeting": [
        r"(?:第一次|第二次|第[一二三四五六七八九十]+次)?债权人会议[^。；\n]{0,120}",
    ],
    "court_progress": [
        r"(?:人民法院|法院)[^。；\n]{0,100}?(?:决定|裁定|指定|批准|受理|终止)[^。；\n]{0,100}",
    ],
}

STAGE_SCORE = {"01_distress": 5, "02_risk_warning": 5, "03_application": 10, "04_pre_restructuring": 15, "05_investor": 24, "06_court_acceptance": 28, "07_creditor_vote": 31, "08_plan_approval": 35, "09_capital_conversion": 35, "10_execution": 32, "11_risk_removed": 30, "99_failure": 0, "pre": 15, "accept": 28, "investor": 24, "plan": 35, "execute": 32, "other": 5}


def compact(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def announcement_id(url: str) -> str | None:
    return parse_qs(urlparse(str(url)).query).get("announcementId", [None])[0]


def resolve_pdf(session: requests.Session, row: pd.Series) -> str:
    aid = announcement_id(row["url"])
    if not aid:
        raise ValueError("announcementId missing")
    response = session.post(
        f"{CNINFO}/new/announcement/bulletin_detail",
        params={"announceId": aid, "flag": "true", "announceTime": str(row["ann_date"])},
        timeout=25,
    )
    response.raise_for_status()
    adjunct = response.json()["announcement"]["adjunctUrl"]
    return f"https://static.cninfo.com.cn/{adjunct.lstrip('/')}"


def read_pdf_text(path: Path) -> str:
    if PdfReader is None:
        raise RuntimeError("pypdf is required to extract PDF text")
    reader = PdfReader(str(path))
    return "\n".join(page.extract_text() or "" for page in reader.pages)


def extract_fields(text: str) -> dict:
    result = {}
    for field, patterns in FIELD_PATTERNS.items():
        hits = []
        for pattern in patterns:
            for match in re.finditer(pattern, text, re.I):
                value = compact(match.group(1) if match.lastindex == 1 else match.group(0))
                if value and value not in hits:
                    hits.append(value[:180])
        result[field] = hits[:5]
    return result


def infer_stage(title: str, text: str) -> str:
    return infer_lifecycle_stage(title, text)


def score_evidence(stage: str, fields: dict, title: str, text: str) -> dict:
    stage_points = STAGE_SCORE.get(stage, 5)
    strong_investor = bool(re.search(r"确定.*投资人|遴选确定|签订.*重整投资协议", title))
    investor_points = 20 if strong_investor else min(8, 4 * len(fields["investors"]))
    economics_points = min(20, 8 * bool(fields["capital_price"]) + 5 * bool(fields["capital_ratio"]) + 7 * bool(fields["debt_reduction"]))
    process_points = min(15, 7 * bool(fields["creditor_meeting"]) + 8 * bool(fields["court_progress"]))
    penalties = find_terminal_risks(title, text)
    risk_penalty = min(50, sum(x["points"] for x in penalties))
    total = max(0, min(100, stage_points + investor_points + economics_points + process_points - risk_penalty))
    return {
        "total": total,
        "components": {
            "stage": stage_points,
            "investor": investor_points,
            "economics": economics_points,
            "process": process_points,
            "risk": -risk_penalty,
        },
        "risks": penalties,
    }


def action_for(score: int, stage: str, risks: list) -> tuple[str, str]:
    if stage == "99_failure" or risks or score < 25:
        return "排除/复核", "存在否决性风险或证据不足；先核对原文与后续程序进展。"
    if stage in {"07_creditor_vote", "08_plan_approval", "09_capital_conversion", "10_execution", "11_risk_removed", "plan", "execute"}:
        return "兑现期复核", "已进入方案兑现或执行阶段；重点核对方案完成度、稀释和经营兑现。"
    if score >= 60 and stage in {"05_investor", "06_court_acceptance", "investor", "accept"}:
        return "重点研究", "已进入优先研究区；继续核对转增成本、停复牌、主体与价格数据。"
    if score >= 55:
        return "等待核验", "重整正在实质推进；等待下一项法院、投资人或方案证据确认。"
    return "持续观察", "已有重整信号但关键条款不足；等待法院受理、投资人或方案公告。"


def process_pdfs(limit: int | None = None, incremental: bool = False) -> pd.DataFrame:
    events = pd.read_csv(OUTPUTS / "restructuring_self_events_v2.csv", dtype={"ann_date": str})
    events = events.drop_duplicates(subset=["url"]).sort_values("ann_date", ascending=False)
    events = events[~events["title"].fillna("").astype(str).map(is_subject_noise)].copy()
    evidence_path = OUTPUTS / "restructuring_pdf_evidence.csv"
    existing = pd.read_csv(evidence_path, dtype={"ann_date": str}) if incremental and evidence_path.exists() else pd.DataFrame()
    if incremental and not existing.empty:
        events = events[~events["url"].isin(set(existing["url"].astype(str)))].copy()
    if limit:
        events = events.head(limit)
    PDF_DIR.mkdir(parents=True, exist_ok=True)
    TEXT_DIR.mkdir(parents=True, exist_ok=True)
    session = requests.Session()
    session.headers.update(HEADERS)
    records = []
    for _, row in events.iterrows():
        aid = announcement_id(row["url"]) or hashlib.sha1(row["url"].encode()).hexdigest()[:16]
        pdf_path = PDF_DIR / f"{aid}.pdf"
        text_path = TEXT_DIR / f"{aid}.txt"
        status, error, pdf_url, text = "ok", "", "", ""
        try:
            pdf_url = resolve_pdf(session, row)
            if not pdf_path.exists():
                response = session.get(pdf_url, timeout=35)
                response.raise_for_status()
                if not response.content.startswith(b"%PDF"):
                    raise ValueError("download is not a PDF")
                pdf_path.write_bytes(response.content)
                time.sleep(0.15)
            if text_path.exists():
                text = text_path.read_text(encoding="utf-8")
            else:
                text = read_pdf_text(pdf_path)
                text_path.write_text(text, encoding="utf-8")
            if len(compact(text)) < 80:
                status = "ocr_required"
        except Exception as exc:
            status, error = "error", str(exc)[:240]
        fields = extract_fields(text)
        supplied_stage = str(row.get("stage", ""))
        stage = infer_stage(str(row["title"]), text)
        if stage == "other" and supplied_stage.startswith(("01_", "02_", "03_", "04_", "05_", "06_", "07_", "08_", "09_", "10_", "11_", "99_")):
            stage = supplied_stage
        score = score_evidence(stage, fields, str(row["title"]), text)
        action, advice = action_for(score["total"], stage, score["risks"])
        records.append({
            "ann_date": row["ann_date"], "ts_code": row["ts_code"], "name": row["name"],
            "title": row["title"], "url": row["url"], "announcement_id": aid, "pdf_url": pdf_url,
            "parse_status": status, "parse_error": error, "text_chars": len(text), "stage": stage,
            "investors": json.dumps(fields["investors"], ensure_ascii=False),
            "capital_price": json.dumps(fields["capital_price"], ensure_ascii=False),
            "capital_ratio": json.dumps(fields["capital_ratio"], ensure_ascii=False),
            "debt_reduction": json.dumps(fields["debt_reduction"], ensure_ascii=False),
            "creditor_meeting": json.dumps(fields["creditor_meeting"], ensure_ascii=False),
            "court_progress": json.dumps(fields["court_progress"], ensure_ascii=False),
            "score": score["total"], "score_components": json.dumps(score["components"], ensure_ascii=False),
            "risks": json.dumps(score["risks"], ensure_ascii=False), "action": action, "advice": advice,
        })
        print(f"{len(records)}/{len(events)} {row['ts_code']} {aid} {status} score={score['total']}")
    new = pd.DataFrame(records)
    out = pd.concat([existing, new], ignore_index=True) if not existing.empty else new
    if out.empty and evidence_path.exists():
        return pd.read_csv(evidence_path, dtype={"ann_date": str})
    out = out.drop_duplicates(subset=["url"], keep="last").sort_values(["ann_date", "ts_code"])
    temp = evidence_path.with_suffix(".csv.tmp")
    out.to_csv(temp, index=False, encoding="utf-8-sig")
    os.replace(temp, evidence_path)
    return out


def reclassify_existing_evidence(evidence: pd.DataFrame) -> pd.DataFrame:
    """Apply the current domain and scoring rules to already parsed documents."""

    if evidence.empty:
        return evidence.copy()
    migrated = evidence[~evidence["title"].fillna("").astype(str).map(is_subject_noise)].copy()
    for index, row in migrated.iterrows():
        aid = str(row.get("announcement_id", ""))
        text_path = TEXT_DIR / f"{aid}.txt"
        text = text_path.read_text(encoding="utf-8", errors="ignore") if text_path.exists() else ""
        fields = extract_fields(text)
        stage = infer_stage(str(row.get("title", "")), text)
        supplied_stage = str(row.get("stage", ""))
        if stage == "other" and supplied_stage.startswith(("01_", "02_", "03_", "04_", "05_", "06_", "07_", "08_", "09_", "10_", "11_", "99_")):
            stage = supplied_stage
        score = score_evidence(stage, fields, str(row.get("title", "")), text)
        action, advice = action_for(score["total"], stage, score["risks"])
        migrated.at[index, "stage"] = stage
        migrated.at[index, "score"] = score["total"]
        migrated.at[index, "score_components"] = json.dumps(score["components"], ensure_ascii=False)
        migrated.at[index, "risks"] = json.dumps(score["risks"], ensure_ascii=False)
        migrated.at[index, "action"] = action
        migrated.at[index, "advice"] = advice
        for field, values in fields.items():
            migrated.at[index, field] = json.dumps(values, ensure_ascii=False)
    return migrated.sort_values(["ann_date", "ts_code"])


def persist_evidence(evidence: pd.DataFrame) -> None:
    target = OUTPUTS / "restructuring_pdf_evidence.csv"
    temp = target.with_suffix(".csv.tmp")
    evidence.to_csv(temp, index=False, encoding="utf-8-sig")
    os.replace(temp, target)


def json_list(value) -> list:
    try:
        parsed = json.loads(value) if pd.notna(value) else []
        return parsed if isinstance(parsed, list) else []
    except Exception:
        return []


def build_project_lifecycle(group: pd.DataFrame) -> dict:
    ordered = group.sort_values(["ann_date", "announcement_id"]).copy()
    timeline = []
    observed = {}
    for _, item in ordered.iterrows():
        stage = str(item.get("stage", "other"))
        date = str(item.get("ann_date", ""))
        stage_observation = observed.setdefault(
            stage,
            {"stage": stage, "stage_label": STAGE_LABELS.get(stage, stage), "first_date": date, "last_date": date, "events": 0},
        )
        stage_observation["last_date"] = date
        stage_observation["events"] += 1
        timeline.append(
            {
                "announcement_id": "" if pd.isna(item.get("announcement_id")) else str(item.get("announcement_id", "")),
                "ann_date": date,
                "title": "" if pd.isna(item.get("title")) else str(item.get("title", "")),
                "url": "" if pd.isna(item.get("url")) else str(item.get("url", "")),
                "pdf_url": "" if pd.isna(item.get("pdf_url")) else str(item.get("pdf_url", "")),
                "stage": stage,
                "stage_label": STAGE_LABELS.get(stage, stage),
                "score": int(float(item.get("score", 0))) if pd.notna(item.get("score")) else 0,
                "parse_status": "" if pd.isna(item.get("parse_status")) else str(item.get("parse_status", "unknown")),
                "risks": json_list(item.get("risks")),
            }
        )

    latest_stage = timeline[-1]["stage"] if timeline else "other"
    normal_stages = [stage for stage in observed if stage in STAGE_SEQUENCE]
    reached_stage = max(normal_stages, key=STAGE_SEQUENCE.index) if normal_stages else "other"
    effective_stage = "99_failure" if latest_stage == "99_failure" else reached_stage
    guidance = lifecycle_guidance(effective_stage)
    observed_stages = sorted(
        observed.values(),
        key=lambda value: STAGE_SEQUENCE.index(value["stage"]) if value["stage"] in STAGE_SEQUENCE else len(STAGE_SEQUENCE),
    )
    progress = 0 if reached_stage == "other" else round((STAGE_SEQUENCE.index(reached_stage) + 1) / len(STAGE_SEQUENCE) * 100)
    return {
        "latest_event_stage": latest_stage,
        "reached_stage": reached_stage,
        "reached_stage_label": STAGE_LABELS.get(reached_stage, STAGE_LABELS["other"]),
        "progress_percent": progress,
        "observed_stages": observed_stages,
        "timeline": timeline,
        **guidance,
    }


def export_site(evidence: pd.DataFrame) -> None:
    rows = []
    for code, group in evidence.sort_values("ann_date").groupby("ts_code"):
        latest = group.iloc[-1]
        merged = {key: [] for key in FIELD_PATTERNS}
        for _, item in group.iterrows():
            for key in merged:
                for value in json_list(item[key]):
                    if value not in merged[key]:
                        merged[key].append(value)
        components = json_list(latest["score_components"])
        if not components:
            try:
                components = json.loads(latest["score_components"])
            except Exception:
                components = {}
        risks = json_list(latest["risks"])
        risk_history = []
        for value in group["risks"]:
            for risk in json_list(value):
                if risk not in risk_history:
                    risk_history.append(risk)
        current_score = int(float(latest["score"]))
        action, advice = action_for(current_score, str(latest["stage"]), risks)
        rows.append({
            "ts_code": str(code), "name": "" if pd.isna(latest["name"]) else str(latest["name"]), "latest_date": str(latest["ann_date"]),
            "latest_title": "" if pd.isna(latest["title"]) else str(latest["title"]), "url": "" if pd.isna(latest["url"]) else str(latest["url"]), "pdf_url": "" if pd.isna(latest["pdf_url"]) else str(latest["pdf_url"]),
            "stage": "" if pd.isna(latest["stage"]) else str(latest["stage"]), "score": current_score, "components": components,
            "action": action, "advice": advice, "risks": risks, "risk_history": risk_history,
            "score_as_of": str(latest["ann_date"]),
            "lifecycle": build_project_lifecycle(group),
            "evidence": {key: values[:4] for key, values in merged.items()},
            "documents": int(len(group)), "parse_ok": int((group["parse_status"] == "ok").sum()),
        })
    rows.sort(key=lambda x: (x["score"], x["latest_date"]), reverse=True)
    history_path = OUTPUTS / "restructuring_cycles_8y.csv"
    history = pd.read_csv(history_path) if history_path.exists() else pd.DataFrame()
    payload = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "model_version": "evidence-score-v2-current-state",
        "coverage": {
            "companies": len(rows), "documents": len(evidence), "parsed": int((evidence.parse_status == "ok").sum()),
            "history_companies": int(len(history)), "history_start": str(history["first_ann_date"].min()) if not history.empty else None,
            "history_end": str(history["last_ann_date"].max()) if not history.empty else None,
        },
        "score_definition": [
            {"key": "stage", "label": "程序确定性", "max": 35},
            {"key": "investor", "label": "投资人证据", "max": 20},
            {"key": "economics", "label": "方案经济性", "max": 20},
            {"key": "process", "label": "会议与法院进展", "max": 15},
            {"key": "risk", "label": "否决性风险", "max": 0},
        ],
        "opportunities": rows,
        "disclaimer": "评分用于整理公开信息和研究优先级，不构成收益承诺或证券投资建议，也不输出买卖指令或目标仓位。",
    }
    SITE_DATA.mkdir(parents=True, exist_ok=True)
    temp = SITE_DATA / "intelligence.json.tmp"
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    os.replace(temp, SITE_DATA / "intelligence.json")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int)
    parser.add_argument("--export-only", action="store_true")
    parser.add_argument("--incremental", action="store_true")
    args = parser.parse_args()
    path = OUTPUTS / "restructuring_pdf_evidence.csv"
    evidence = pd.read_csv(path, dtype={"ann_date": str}) if args.export_only and path.exists() else process_pdfs(args.limit, args.incremental)
    evidence = reclassify_existing_evidence(evidence)
    persist_evidence(evidence)
    export_site(evidence)


if __name__ == "__main__":
    main()
