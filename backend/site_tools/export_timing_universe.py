import json
from pathlib import Path

import pandas as pd


ROOT = Path(__file__).resolve().parents[2]
OUTPUTS = ROOT / "outputs"
TARGET = OUTPUTS / "restructuring-site" / "data" / "timing_universe.json"
LEGACY_STAGE = {"pre": "04_pre_restructuring", "investor": "05_investor", "accept": "06_court_acceptance", "plan": "08_plan_approval", "execute": "10_execution"}


def stage_from_title(title: str) -> str:
    if any(x in title for x in ("不予受理", "驳回", "终止预重整", "终止重整", "宣告破产", "终止上市")):
        return "99_failure"
    if any(x in title for x in ("撤销风险警示", "撤销退市风险", "摘星", "摘帽")):
        return "11_risk_removed"
    if any(x in title for x in ("执行完毕", "执行情况", "终结重整程序")):
        return "10_execution"
    if any(x in title for x in ("资本公积", "转增股本", "投资款到账", "重整投资款")):
        return "09_capital_conversion"
    if any(x in title for x in ("批准重整计划", "裁定批准")):
        return "08_plan_approval"
    if any(x in title for x in ("债权人会议", "表决重整计划", "出资人组会议")):
        return "07_creditor_vote"
    if any(x in title for x in ("裁定受理", "受理重整", "指定管理人")):
        return "06_court_acceptance"
    if any(x in title for x in ("确定重整投资人", "重整投资协议", "产业投资人", "财务投资人", "招募重整投资人")):
        return "05_investor"
    if "预重整" in title or "庭外重组" in title:
        return "04_pre_restructuring"
    if "申请重整" in title or "申请破产清算" in title:
        return "03_application"
    return "other"


def main() -> None:
    history = pd.read_csv(OUTPUTS / "restructuring_self_events_8y.csv", dtype=str)
    current_events_path = OUTPUTS / "restructuring_self_events_v2.csv"
    if current_events_path.exists():
        current_events = pd.read_csv(current_events_path, dtype=str)
        common = [x for x in ["ann_date", "ts_code", "name", "title", "url"] if x in current_events.columns]
        history = pd.concat([history, current_events[common]], ignore_index=True).drop_duplicates(subset=["ts_code", "ann_date", "title"])
    intelligence = json.loads((OUTPUTS / "restructuring-site" / "data" / "intelligence.json").read_text(encoding="utf-8"))
    records = []
    codes = {x["ts_code"] for x in intelligence.get("opportunities", [])} | {"300159.SZ"}
    for code in sorted(codes):
        rows = history[history["ts_code"] == code].sort_values("ann_date")
        current = next((x for x in intelligence.get("opportunities", []) if x["ts_code"] == code), None)
        if rows.empty and not current:
            continue
        latest = rows.iloc[-1].to_dict() if not rows.empty else {}
        inferred = [(stage_from_title(str(row["title"])), row) for _, row in rows.iterrows()]
        stage_rank = {"other": 0, "03_application": 3, "04_pre_restructuring": 4, "05_investor": 5, "06_court_acceptance": 6, "07_creditor_vote": 7, "08_plan_approval": 8, "09_capital_conversion": 9, "10_execution": 10, "11_risk_removed": 11, "99_failure": 99}
        stage = max((x[0] for x in inferred), key=lambda x: stage_rank[x], default="other")
        records.append({
            "ts_code": code, "name": (current or {}).get("name") or latest.get("name") or code,
            "first_signal_date": str(rows.iloc[0]["ann_date"]) if not rows.empty else (current or {}).get("latest_date"),
            "latest_date": (current or {}).get("latest_date") or latest.get("ann_date"),
            "latest_title": (current or {}).get("latest_title") or latest.get("title", ""),
            "stage": stage if stage != "other" else LEGACY_STAGE.get((current or {}).get("stage"), (current or {}).get("stage", "other")),
            "source": "current_opportunity" if current else "benchmark_case",
        })
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    TARGET.write_text(json.dumps({"companies": records}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(TARGET, len(records))


if __name__ == "__main__":
    main()
