from __future__ import annotations

import argparse
import html
import json
import os
import smtplib
from datetime import datetime, timedelta
from email.message import EmailMessage
from pathlib import Path

from incremental_announcement_pipeline import SUBJECT_NOISE, fetch, stage_from_title


DATA_DIR = Path(os.environ.get("SITE_DATA_DIR", "/var/www/restructuring-site/data"))
STATE_PATH = Path(os.environ.get("EMERGENCY_STATE_PATH", "/var/lib/restructuring-agent/emergency_seen.json"))
IMPORTANT = {"99_failure", "05_investor", "06_court_acceptance", "08_plan_approval", "09_capital_conversion"}
LABELS = {"99_failure": "否决/终止风险", "05_investor": "投资人关键进展", "06_court_acceptance": "法院正式受理", "08_plan_approval": "法院批准计划", "09_capital_conversion": "转增或资金到账"}


def relevant_codes() -> set[str]:
    path = DATA_DIR / "timing_universe.json"
    if not path.exists():
        return set()
    return {x["ts_code"] for x in json.loads(path.read_text(encoding="utf-8")).get("companies", [])}


def load_seen() -> set[str]:
    if not STATE_PATH.exists():
        return set()
    return set(json.loads(STATE_PATH.read_text(encoding="utf-8")).get("urls", []))


def save_seen(urls: set[str]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    target = {"updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "urls": sorted(urls)[-5000:]}
    temp = STATE_PATH.with_suffix(".json.tmp")
    temp.write_text(json.dumps(target, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, STATE_PATH)


def send_alert(rows: list[dict]) -> None:
    message = EmailMessage()
    message["From"] = f"重整Agent紧急告警 <{os.environ['SMTP_USERNAME']}>"
    message["To"] = os.environ["REPORT_TO"]
    message["Subject"] = f"[重整Agent告警] {len(rows)}项关键进展 · {datetime.now():%m-%d %H:%M}"
    plain = "\n\n".join(f"{x['name']} {x['ts_code']}｜{LABELS[x['stage']]}\n{x['title']}\n{x['url']}" for x in rows)
    body_rows = "".join(
        f"<div style='padding:12px;border:1px solid #dce2e7;border-left:4px solid {'#b42318' if x['stage']=='99_failure' else '#087f78'};margin:10px 0'>"
        f"<strong>{html.escape(x['name'])} {html.escape(x['ts_code'])}</strong> · {LABELS[x['stage']]}<br>"
        f"{html.escape(x['title'])}<br><a href='{html.escape(x['url'])}'>查看公告</a></div>" for x in rows
    )
    message.set_content(plain + "\n\n该告警来自公告标题快速识别，需打开PDF核实，不构成投资建议。")
    message.add_alternative(f"<html><body><h2>重整Agent关键事件告警</h2>{body_rows}<p style='font-size:12px;color:#66727e'>公告标题快速识别，需核对PDF原文；不构成投资建议。</p></body></html>", subtype="html")
    with smtplib.SMTP_SSL(os.environ.get("SMTP_HOST", "smtpdm.aliyun.com"), int(os.environ.get("SMTP_PORT", "465")), timeout=45) as smtp:
        smtp.login(os.environ["SMTP_USERNAME"], os.environ["SMTP_PASSWORD"])
        smtp.send_message(message)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--initialize", action="store_true")
    args = parser.parse_args()
    end = datetime.now().strftime("%Y%m%d")
    start = (datetime.now() - timedelta(days=2)).strftime("%Y%m%d")
    frame = fetch(start, end)
    codes = relevant_codes()
    candidates = []
    for row in frame.to_dict(orient="records"):
        title = str(row.get("title", ""))
        if SUBJECT_NOISE.search(title):
            continue
        stage = stage_from_title(title)
        if stage not in IMPORTANT:
            continue
        if row.get("ts_code") not in codes and "重整" not in title and "破产" not in title:
            continue
        candidates.append({**row, "stage": stage})
    seen = load_seen()
    urls = {str(x["url"]) for x in candidates}
    if args.initialize:
        save_seen(seen | urls)
        print(json.dumps({"initialized": len(urls)}, ensure_ascii=False))
        return
    unseen = [x for x in candidates if str(x["url"]) not in seen]
    if unseen:
        send_alert(unseen)
        seen.update(str(x["url"]) for x in unseen)
        save_seen(seen)
    print(json.dumps({"checked": len(frame), "important": len(candidates), "alerted": len(unseen)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
