from __future__ import annotations

import html
import json
import os
import smtplib
import sys
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path


DATA_DIR = Path(os.environ.get("SITE_DATA_DIR", "/var/www/restructuring-site/data"))
SMTP_HOST = os.environ.get("SMTP_HOST", "smtpdm.aliyun.com")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "465"))
FROM_ADDRESS = os.environ["SMTP_USERNAME"]
SMTP_PASSWORD = os.environ["SMTP_PASSWORD"]
TO_ADDRESS = os.environ["REPORT_TO"]
REPLY_TO = os.environ.get("REPORT_REPLY_TO", "")
SITE_URL = os.environ.get("SITE_URL", "https://cz.becoming.fund")
PERIOD_NAMES = {"morning": "早报", "noon": "午报", "evening": "晚报", "test": "测试报告"}


def pct(value):
    return f"{float(value or 0):.0%}"


def esc(value):
    return html.escape(str(value or ""))


def load(name):
    return json.loads((DATA_DIR / name).read_text(encoding="utf-8"))


def load_optional(name, default):
    path = DATA_DIR / name
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def research_progress_section(terms, backfill):
    coverage = terms.get("coverage", {})
    target = backfill.get("target", {})
    companies = int(coverage.get("companies", 0))
    with_price = int(coverage.get("with_price", 0))
    with_investor = int(coverage.get("with_investor", 0))
    review_required = int(coverage.get("review_required", 0))
    completed_months = int(backfill.get("completed_months", 0))
    target_months = int(target.get("months", 60))
    early_signals = int(backfill.get("early_signals", 0))
    price_codes = int(backfill.get("price_codes", 0))
    target_codes = int(target.get("lifecycle_companies", 0))
    plain = (
        f"方案条款库：{companies}家公司，明确价格{with_price}家，已识别投资人{with_investor}家，"
        f"需人工核验{review_required}家；历史回填：{completed_months}/{target_months}个月，"
        f"早期风险信号{early_signals}条，行情覆盖{price_codes}/{target_codes}家公司。"
    )
    html_text = (
        "<h2 style='font-size:18px'>条款与历史回填</h2>"
        f"<p>{esc(plain)}</p>"
        "<p style='font-size:12px;color:#66727e'>低置信度条款仅作待核验线索；历史回填按夜间任务持续推进。</p>"
    )
    return html_text, plain


def signal_color(signal):
    return {
        "高优先研究": "#087f78", "次优先研究": "#2563eb", "价格风险": "#b7791f",
        "否决风险": "#b42318", "结果期风险": "#b42318", "等待验证": "#66727e",
        "持续跟踪": "#66727e", "兑现后观察": "#66727e",
    }.get(signal, "#66727e")


def timing_section(timing):
    signals = timing.get("signals", [])
    primary = [x for x in signals if x.get("signal") in {"高优先研究", "次优先研究", "否决风险", "结果期风险", "价格风险"}]
    fallback = [x for x in signals if x.get("signal") not in {"高优先研究", "次优先研究", "否决风险", "结果期风险", "价格风险"}]
    shown = (primary + fallback)[:8]
    rows = "".join(
        f"<div style='border:1px solid #dce2e7;border-left:4px solid {signal_color(x.get('signal'))};padding:12px 14px;margin:10px 0'>"
        f"<div><strong>{esc(x.get('name'))}</strong> <span style='color:#66727e'>{esc(x.get('ts_code'))}</span>"
        f"<strong style='float:right;color:{signal_color(x.get('signal'))}'>{esc(x.get('signal'))}</strong></div>"
        f"<div style='margin:6px 0;color:#334155'>{esc(x.get('reason'))}</div>"
        f"<div style='font-size:12px;color:#66727e'>{esc(x.get('metrics', {}).get('price_mode', '最新价'))} {esc(x.get('metrics', {}).get('close'))} · "
        f"首信号以来 {pct(x.get('metrics', {}).get('gain_from_signal'))} · "
        f"距20日高点 {pct(x.get('metrics', {}).get('drawdown_20d'))} · "
        f"确定性 {esc(x.get('certainty_score'))} · 价格赔率 {esc(x.get('odds_score'))} · "
        f"复核优先级 {esc(x.get('review_priority_score'))}</div></div>"
        for x in shown
    ) or "<p>本轮尚未生成动态择时信号，请检查行情任务。</p>"
    plain = "\n".join(f"{x.get('name')} {x.get('ts_code')}：{x.get('signal')}；{x.get('reason')}" for x in shown)
    return rows, plain


def position_section(protocol):
    summary = protocol.get("summary", {})
    quality = protocol.get("data_quality", {})
    projects = protocol.get("projects", [])
    shown = [x for x in projects if x.get("state_code") in {"exit_review", "reduce_review", "build_candidate", "probe_candidate"}][:6]
    if not shown:
        shown = projects[:3]
    rows = "".join(
        f"<li><strong>{esc(x.get('name'))}</strong> {esc(x.get('ts_code'))}："
        f"{esc(x.get('state_label'))}，{esc(x.get('target_label'))}；"
        f"{esc((x.get('hard_blocks') or [{}])[0].get('label', x.get('opportunity', {}).get('reason', '等待验证')))}</li>"
        for x in shown
    ) or "<li>当前没有项目。</li>"
    plain = (
        f"仓位协议：可建仓候选{int(summary.get('entry_candidates', 0))}，"
        f"减仓复核{int(summary.get('reduce_reviews', 0))}，退出复核{int(summary.get('exit_reviews', 0))}，"
        f"禁止新仓{int(summary.get('entry_blocked', 0))}；"
        f"前复权历史覆盖{int(quality.get('qfq_priced_companies', 0))}/{int(quality.get('qfq_target_companies', 0))}家公司。"
    )
    html_text = (
        "<h2 style='font-size:18px'>仓位研究协议</h2>"
        f"<div style='padding:12px 16px;background:#fff1ef;border-left:4px solid #b42318'><strong>{esc(plain)}</strong><br>"
        "所有比例仅表示人工预先批准的单项目风险上限使用进度；系统不会自动下单。</div>"
        f"<ul>{rows}</ul>"
    )
    return html_text, plain


def build(period):
    intelligence = load("intelligence.json")
    agent = load("ai_decision.json")
    timing = load_optional("timing_signals.json", {"signals": [], "summary": {}, "generated_at": "--"})
    learning = load_optional("learning_summary.json", {"counts": {}})
    stage_backtest = load_optional("stage_backtest_v3.json", {"stages": [], "coverage": {}})
    pipeline = load_optional("pipeline_health.json", {"status": "unknown", "generated_at": "--", "steps": []})
    daily_review = load_optional("daily_review.json", {"status": "missing", "reflection": {}, "evidence": {}})
    terms = load_optional("restructuring_terms.json", {"coverage": {}})
    backfill = load_optional("historical_backfill_status.json", {"target": {"months": 60, "lifecycle_companies": 0}})
    position = load_optional("position_protocol.json", {"summary": {}, "data_quality": {}, "projects": []})
    actions = agent.get("actions", [])
    opportunities = intelligence.get("opportunities", [])
    active = agent.get("status") in {"active", "deterministic"}
    status_text = "运行正常" if active else "降级运行"
    usage = agent.get("usage", {})
    timing_rows, timing_plain = timing_section(timing)
    summary = timing.get("summary", {})
    stage_map = {x.get("stage"): x for x in stage_backtest.get("stages", [])}
    stage_rows = "".join(
        f"<li><strong>{esc(stage_map[key].get('stage_label'))}</strong>：20日中位收益 {pct(stage_map[key].get('median_ret_20d'))}，胜率 {pct(stage_map[key].get('win_rate_20d'))}，样本 {int(stage_map[key].get('priced_companies', 0))} 家</li>"
        for key in ("04_pre_restructuring", "05_investor", "06_court_acceptance", "08_plan_approval", "11_risk_removed") if key in stage_map
    )
    review = daily_review.get("reflection", {})
    research_progress_html, research_progress_plain = research_progress_section(terms, backfill)
    position_html, position_plain = position_section(position)
    review_changed = "".join(f"<li>{esc(x)}</li>" for x in review.get("what_changed", [])[:6]) or "<li>本轮无重大变化。</li>"
    review_watch = "".join(f"<li>{esc(x)}</li>" for x in review.get("tomorrow_watch", [])[:6]) or "<li>继续执行既定观察清单。</li>"

    action_rows = "".join(
        f"<div style='border:1px solid #dce2e7;border-left:4px solid #087f78;padding:12px 14px;margin:10px 0'>"
        f"<div><strong>{esc(x.get('name'))}</strong> <span style='color:#66727e'>{esc(x.get('ts_code'))}</span></div>"
        f"<div style='margin:6px 0'><strong>{esc(x.get('decision'))}</strong>　置信度 {pct(x.get('confidence'))}　复核优先级 {esc(x.get('review_priority'))}</div>"
        f"<div style='color:#334155'>{esc(x.get('reason'))}</div></div>" for x in actions[:8]
    ) or "<p>本轮没有生成新的AI研究结论。</p>"
    priority_rows = "".join(
        f"<li><strong>{esc(x.get('name'))}</strong> {esc(x.get('ts_code'))}：{esc(x.get('action'))}，证据分 {esc(x.get('score'))}</li>"
        for x in opportunities[:5]
    )
    watch = "".join(f"<li>{esc(x)}</li>" for x in agent.get("watch_next", [])[:6]) or "<li>无新增观察事项。</li>"
    period_name = PERIOD_NAMES.get(period, "报告")
    subject = f"[重整研究{period_name}] {datetime.now():%Y-%m-%d %H:%M} · {status_text}"
    body = f"""<!doctype html><html><body style="font-family:Arial,'Microsoft YaHei',sans-serif;color:#17212b;line-height:1.55;max-width:900px;margin:auto">
    <h1 style="font-size:24px">破产重整研究工作台 · {esc(period_name)}</h1>
    <p><strong>系统状态：</strong>{status_text}　<strong>自动流水线：</strong>{esc(pipeline.get('status'))}　<strong>模型：</strong>{esc(agent.get('model'))}　<strong>AI更新时间：</strong>{esc(agent.get('generated_at'))}</p>
    <p><strong>本轮Token：</strong>{int(usage.get('total_tokens', 0)):,}　<strong>重点研究：</strong>{sum(x.get('decision') == '重点研究' for x in actions)}　<strong>待核验：</strong>{sum(x.get('decision') == '等待核验' for x in actions)}</p>
    <div style="padding:12px 16px;background:#eef6f6;border-left:4px solid #087f78">{esc(agent.get('research_overview') or agent.get('market_view') or agent.get('message') or '暂无研究总览。')}</div>
    {position_html}
    <h2 style="font-size:18px">动态研究优先级</h2>
    <p style="font-size:13px;color:#66727e">行情更新：{esc(timing.get('generated_at'))}　高优先 {int(summary.get('高优先研究', 0))}　次优先 {int(summary.get('次优先研究', 0))}　价格风险 {int(summary.get('价格风险', 0))}　否决风险 {int(summary.get('否决风险', 0))}</p>
    <div style="font-size:14px">{timing_rows}</div>
    <h2 style="font-size:18px">12阶段历史证据</h2><ul>{stage_rows}</ul>
    {research_progress_html}
    <h2 style="font-size:18px">Agent学习账本</h2>
    <p style="font-size:13px;color:#66727e">历史批次 {int(learning.get('counts', {}).get('runs', 0))}　研究快照 {int(learning.get('counts', {}).get('snapshots', 0))}　人工反馈 {int(learning.get('counts', {}).get('feedback', 0))}　已评估结果 {int(learning.get('counts', {}).get('outcomes', 0))}</p>
    <h2 style="font-size:18px">每日Agent复盘</h2>
    <div style="padding:12px 16px;background:#f5f7f8;border-left:4px solid #173b57"><strong>{esc(review.get('headline', '复盘尚未生成'))}</strong><br>{esc(review.get('rule_adjustment', '保持'))}：{esc(review.get('rule_reason', ''))}</div>
    <h3 style="font-size:15px">今日变化</h3><ul>{review_changed}</ul>
    <h3 style="font-size:15px">明日观察</h3><ul>{review_watch}</ul>
    <h2 style="font-size:18px">AI研究结论</h2><div style="font-size:14px">{action_rows}</div>
    <h2 style="font-size:18px">规则机会前五</h2><ol>{priority_rows}</ol>
    <h2 style="font-size:18px">下一步观察</h2><ul>{watch}</ul>
    <p><a href="{SITE_URL}">打开破产重整研究工作台</a></p>
    <hr><p style="font-size:12px;color:#66727e">本邮件仅整理公开信息、研究排序与需人工批准的仓位研究协议，不包含账户级买卖指令、自动下单或收益承诺。</p>
    </body></html>"""
    plain = f"破产重整研究工作台{period_name}\n系统状态：{status_text}\n模型：{agent.get('model')}\n本轮Token：{usage.get('total_tokens', 0)}\n\n{position_plain}\n\n{research_progress_plain}\n\n动态研究优先级：\n{timing_plain}\n\n网站：{SITE_URL}"
    return subject, plain, body


def main():
    period = sys.argv[1] if len(sys.argv) > 1 else "manual"
    subject, plain, body = build(period)
    message = EmailMessage()
    message["From"] = f"重整机会决策台 <{FROM_ADDRESS}>"
    message["To"] = TO_ADDRESS
    if REPLY_TO:
        message["Reply-To"] = REPLY_TO
    message["Subject"] = subject
    message.set_content(plain)
    message.add_alternative(body, subtype="html")
    with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=45) as smtp:
        smtp.login(FROM_ADDRESS, SMTP_PASSWORD)
        smtp.send_message(message)
    print(json.dumps({"sent": True, "period": period, "to": TO_ADDRESS, "at": datetime.now().isoformat(timespec="seconds")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
