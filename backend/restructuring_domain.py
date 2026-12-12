from __future__ import annotations

import re


STAGE_LABELS = {
    "01_distress": "经营与偿债困境",
    "02_risk_warning": "风险警示",
    "03_application": "重整/清算申请",
    "04_pre_restructuring": "预重整",
    "05_investor": "投资人进展",
    "06_court_acceptance": "法院正式受理",
    "07_creditor_vote": "债权人/出资人表决",
    "08_plan_approval": "重整计划获批",
    "09_capital_conversion": "转增与资金执行",
    "10_execution": "计划执行",
    "11_risk_removed": "风险警示撤销",
    "99_failure": "程序失败/终止",
    "other": "其他",
}

STAGE_ALIASES = {
    "pre": "04_pre_restructuring",
    "investor": "05_investor",
    "accept": "06_court_acceptance",
    "plan": "08_plan_approval",
    "execute": "10_execution",
}

STAGE_SEQUENCE = (
    "01_distress",
    "02_risk_warning",
    "03_application",
    "04_pre_restructuring",
    "05_investor",
    "06_court_acceptance",
    "07_creditor_vote",
    "08_plan_approval",
    "09_capital_conversion",
    "10_execution",
    "11_risk_removed",
)

NEXT_CHECKS = {
    "01_distress": "核验持续经营、到期债务、资产冻结和审计意见是否继续恶化。",
    "02_risk_warning": "等待公司或债权人正式提出重整/预重整申请，并核对申请主体。",
    "03_application": "核对法院是否决定启动预重整、指定临时管理人或作出受理裁定。",
    "04_pre_restructuring": "跟踪投资人招募、报名、保证金、遴选结果和协议约束。",
    "05_investor": "等待法院正式裁定受理；临时管理人或预重整启动不能替代正式受理。",
    "06_court_acceptance": "核对债权申报、管理人工作、重整计划草案和各表决组会议安排。",
    "07_creditor_vote": "核对各表决组结果以及法院是否裁定批准重整计划。",
    "08_plan_approval": "核对投资款到账、资本公积转增、清偿和控制权变更是否按计划执行。",
    "09_capital_conversion": "核对管理人监督报告、计划执行完毕及法院终结程序裁定。",
    "10_execution": "跟踪风险警示撤销、经营恢复、稀释兑现和重整后持续经营能力。",
    "11_risk_removed": "程序结果已确认，继续观察经营恢复、治理变化和中长期价值兑现。",
    "99_failure": "核验失败裁定是否生效、是否申诉或重启程序，以及是否转入破产清算或退市。",
    "other": "回到公告原文确认主体、法律动作和下一项可验证程序节点。",
}

FAILURE_CHECKS = {
    "early": (
        "法院不予受理或驳回申请",
        "预重整久拖未决或公司撤回申请",
        "持续经营恶化并触发终止上市风险",
    ),
    "investor": (
        "投资人招募失败、退出或协议未生效",
        "法院未正式受理或转入破产清算",
        "关键经济条款无法获得债权人支持",
    ),
    "plan": (
        "债权人或出资人表决未通过",
        "法院未批准重整计划",
        "投资款、转增或债权清偿无法落实",
    ),
    "execution": (
        "重整计划无法按期执行或被终止",
        "资金与股份交割未按公告完成",
        "经营未恢复并再次触发退市风险",
    ),
    "failure": (
        "失败裁定已经生效",
        "转入破产清算或被决定终止上市",
        "没有可验证的重启、申诉或替代方案",
    ),
}

# 研究范围只包含上市公司自身事项。子公司和股东的重整不能因为公告由上市公司
# 发布就自动归入上市公司重整样本。
SUBJECT_NOISE = re.compile(
    r"控股股东|间接控股股东|实际控制人|原控股股东|"
    r"全资子公司|控股子公司|子公司|全资孙公司|控股孙公司|孙公司|"
    r"下属公司|参股公司|联营公司|关联方|"
    r"参与.{0,20}重整|拟参与.{0,20}(?:重整|投资)"
)

RELEVANT = re.compile(
    r"预重整|重整|破产清算|债权人申请|退市风险警示|实施风险警示|"
    r"净资产.*(?:为负|转负)|资不抵债|不能清偿到期债务|债务逾期|"
    r"资产.*(?:冻结|查封)|终止上市"
)

RISK_RULES = (
    (
        r"不予受理|驳回.{0,30}(?:申请|重整)",
        r"(?:法院|人民法院).{0,60}(?:裁定|决定).{0,20}(?:不予受理|驳回)|收到.{0,40}(?:裁定书|决定书).{0,160}(?:不予受理|驳回)",
        "法院不予受理/驳回",
        35,
    ),
    (
        r"终止.{0,20}(?:预重整|重整)|投资人.{0,20}退出",
        r"(?:法院|人民法院).{0,60}(?:裁定|决定).{0,20}终止.{0,20}(?:预重整|重整)|终止.{0,20}重整程序|投资人.{0,20}(?:决定|确认|公告).{0,15}退出",
        "程序终止或投资人退出",
        35,
    ),
    (r"裁定.{0,30}破产清算|宣告破产", r"(?:法院|人民法院).{0,60}(?:裁定.{0,30}破产清算|宣告.{0,20}破产)", "转入破产清算", 35),
    (
        r"决定终止上市|收到.{0,30}终止上市决定",
        r"(?:已被|已经被).{0,30}(?:交易所|本所).{0,50}决定终止上市|(?:交易所|本所).{0,20}(?:已|已经|于\d{4}.{0,12})决定.{0,20}(?:公司股票)?终止上市|收到.{0,30}终止上市决定",
        "已决定终止上市",
        40,
    ),
)


def compact(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def normalize_stage(stage: str) -> str:
    value = str(stage or "other")
    return STAGE_ALIASES.get(value, value if value in STAGE_LABELS else "other")


def lifecycle_guidance(stage: str) -> dict:
    """Describe the next verifiable node and failure checks for one lifecycle stage."""

    current = normalize_stage(stage)
    if current == "99_failure":
        group = "failure"
        next_stage = None
    elif current == "other":
        group = "early"
        next_stage = "01_distress"
    else:
        index = STAGE_SEQUENCE.index(current)
        next_stage = STAGE_SEQUENCE[index + 1] if index + 1 < len(STAGE_SEQUENCE) else None
        if index <= 3:
            group = "early"
        elif index <= 5:
            group = "investor"
        elif index <= 7:
            group = "plan"
        else:
            group = "execution"
    return {
        "current_stage": current,
        "current_stage_label": STAGE_LABELS[current],
        "next_stage": next_stage,
        "next_stage_label": STAGE_LABELS.get(next_stage) if next_stage else None,
        "next_check": NEXT_CHECKS[current],
        "failure_checks": list(FAILURE_CHECKS[group]),
    }


def is_subject_noise(title: str) -> bool:
    return bool(SUBJECT_NOISE.search(str(title or "")))


def is_relevant_self_title(title: str) -> bool:
    value = str(title or "")
    return bool(RELEVANT.search(value)) and not is_subject_noise(value)


def infer_stage(title: str, text: str = "") -> str:
    """Return one canonical lifecycle stage from title and, secondarily, body text.

    Formal acceptance deliberately requires explicit acceptance language. Starting a
    pre-restructuring procedure or appointing a *temporary* administrator remains a
    pre-restructuring event.
    """

    title = compact(title)
    body = compact(text)[:12000]
    source = f"{title} {body}"

    explicit_acceptance = re.search(
        r"(?:法院|人民法院).{0,40}(?:裁定|决定).{0,15}受理.{0,30}重整|裁定受理.{0,30}重整|受理.{0,15}重整申请",
        title,
    )
    failure_pattern = r"不予受理|驳回.{0,30}(?:申请|重整)|终止.{0,20}(?:预重整|重整)|投资人.{0,20}退出|宣告破产|决定终止上市"
    # 预重整会在正式受理时自然终止；“终止预重整并受理重整”不是失败事件。
    failure_title = title
    if explicit_acceptance:
        failure_title = re.sub(r"终止.{0,20}预重整", "", failure_title)
    if re.search(failure_pattern, failure_title, re.I):
        return "99_failure"

    # A meeting held *during pre-restructuring* is not the formal creditor vote
    # on a court-accepted reorganization plan. It can, however, establish an
    # investor-selection milestone when the title says so explicitly.
    if re.search(r"预重整.{0,20}(?:债权人会议|出资人组会议)|(?:债权人会议|出资人组会议).{0,20}预重整", title):
        if re.search(r"选定|确定|遴选|重整投资人", title):
            return "05_investor"
        return "04_pre_restructuring"
    if re.search(r"重整计划.{0,12}草案|出资人权益调整方案", title):
        if re.search(r"预案|预重整", title):
            return "04_pre_restructuring"
        return "07_creditor_vote"

    rules = (
        ("11_risk_removed", r"撤销.{0,20}(?:风险警示|退市风险)|摘星|摘帽"),
        ("10_execution", r"执行完毕|执行情况.{0,20}监督报告|终结.{0,20}重整程序"),
        ("09_capital_conversion", r"资本公积.{0,30}转增|转增股本|投资款.{0,20}到账|收到.{0,30}重整投资款"),
        ("08_plan_approval", r"裁定.{0,20}批准.{0,20}重整计划|批准.{0,20}重整计划"),
        ("07_creditor_vote", r"债权人会议|表决.{0,30}重整计划|出资人组会议"),
        ("05_investor", r"招募.{0,30}重整投资人|遴选.{0,30}重整投资人|确定.{0,30}重整投资人|产业投资人|财务投资人|重整投资协议"),
        ("06_court_acceptance", r"(?:法院|人民法院).{0,40}(?:裁定|决定).{0,15}受理.{0,30}重整|裁定受理.{0,30}重整|受理.{0,15}重整申请|指定(?!.{0,30}临时).{0,30}管理人"),
        ("04_pre_restructuring", r"启动.{0,20}预重整|决定.{0,20}预重整|预重整|庭外重组|临时管理人|预重整辅助机构"),
        ("03_application", r"被债权人申请|债权人.{0,30}申请.{0,20}(?:清算|重整)|申请.{0,20}破产清算|申请.{0,20}重整"),
        ("02_risk_warning", r"退市风险警示|实施.{0,20}风险警示|股票简称.{0,20}ST|可能被终止上市|终止上市.{0,12}风险提示"),
        ("01_distress", r"净资产.{0,20}(?:为负|转负)|资不抵债|不能清偿到期债务|债务逾期|资产.{0,20}(?:冻结|查封)"),
    )
    for stage, pattern in rules:
        # Title is authoritative. Body text is used only when it contains an explicit
        # court/process fact, not merely a generic mention in a disclaimer.
        if re.search(pattern, title, re.I):
            return stage
    for stage, pattern in rules:
        if stage in {"06_court_acceptance", "08_plan_approval", "10_execution"} and re.search(pattern, source, re.I):
            return stage
    if find_terminal_risks(title, body):
        return "99_failure"
    return "other"


def stage_from_title(title: str) -> str:
    return infer_stage(title, "")


def find_terminal_risks(title: str, text: str = "") -> list[dict]:
    risks = []
    seen = set()
    title_text = compact(title)
    document_text = compact(text)
    accepted = bool(re.search(r"(?:裁定|决定).{0,15}受理.{0,30}重整|受理.{0,15}重整申请", title_text))
    for source_name, source in (("title", title_text), ("document", document_text)):
        for title_pattern, document_pattern, label, points in RISK_RULES:
            pattern = title_pattern if source_name == "title" else document_pattern
            match = re.search(pattern, source, re.I)
            if not match or label in seen:
                continue
            if label == "程序终止或投资人退出" and accepted and "预重整" in match.group(0):
                continue
            start = max(0, match.start() - 36)
            end = min(len(source), match.end() + 54)
            risks.append(
                {
                    "label": label,
                    "points": points,
                    "source": source_name,
                    "evidence": source[start:end][:160],
                }
            )
            seen.add(label)
    return risks
