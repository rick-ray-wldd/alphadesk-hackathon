from html import escape

from fastapi.responses import HTMLResponse

from demo_core.models import Receipt

from .links import display_time
from .number_display import show_money_in_text
from .organism import REPORTS_URL
from .research import DISCLAIMER
from .segment_focus import ATTRIBUTION
from .workflow import Case

EVENT_LABELS = {
    "assigned": "派工", "sources_attached": "來源登錄", "review_returned": "覆核退回",
    "research_rewritten": "研究稿改寫", "review_checked": "再次覆核", "confirmation_issued": "發出確認卡",
    "review_unavailable": "覆核未完成", "research_unavailable": "研究未完成",
    "confirmation_approved": "理專按下確認", "confirmation_expired": "確認卡過期",
    "confirmation_denied": "核准遭拒",
    "forecast_locked": "預測鎖定", "forecast_skipped": "未鎖定預測", "forecast_unavailable": "鎖定工具暫不可用",
    "forecast_reconciled": "財報對帳", "simulation_seeded": "載入固定模擬情境",
    "report_published": "產生客戶摘要", "push_disabled": "推播未開放",
    "customer_share_marked": "理專確認已轉傳客戶稿",
    "push_accepted": "推播請求已接受", "push_retry_expired": "推播重試已到期",
    "customer_draft_offered": "備妥客戶訊息稿", "customer_draft_reply_accepted": "LINE 接受訊息稿回覆請求",
    "segment_focus_selected": "理專送出重點業務",
    "core_news_question": "理專設定預期差問題",
    "core_question_selected": "理專選擇核心問題",
    "research_flow_opened": "開啟逐步研究",
    "research_flow_back": "返回研究步驟",
    "income_factors_opened": "開始設定四項因子",
    "income_scenario_checked": "損益表試算規則核對",
    "income_factor_checked": "理專確認試算因子區間",
    "income_assumptions_presented": "已列出全部假設",
    "income_assumptions_confirmed": "理專確認全部假設",
    "income_scenario_locked": "鎖定損益表區間",
    "voice_summary_linked": "本機錄音摘要帶入核心問題",
}
ACTOR_LABELS = {"A": "A · 已驗證的 LINE 理專", "B": "B · 行員備稿", "C": "C · 內部代理", "D": "D · 來源資料"}
HEADERS = {
    "Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'",
}


def document(title: str, content: str, *, synthetic: bool = True) -> HTMLResponse:
    label = escape(title)
    subtitle = "LINE 理專研究助手 · 合成資料" if synthetic else "LINE 理專研究助手"
    return HTMLResponse(f"""<!doctype html><html lang="zh-Hant"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{label}</title>
<style>
body{{background:#f0f3ed;color:#182b25;margin:0;font:16px/1.6 system-ui,sans-serif}}
main{{max-width:840px;margin:auto;padding:24px 18px}} header{{padding:22px;background:#182b25;color:white;border-radius:14px}}
h1,h2,p{{margin:0 0 8px}} h1{{font-size:clamp(1.5rem,6vw,2.2rem)}} h2{{font-size:1.15rem}}
section{{margin-top:14px;padding:16px;background:#fffefa;border:1px solid #dce3d9;border-radius:10px}}
li{{overflow-wrap:anywhere;margin-bottom:12px}} code{{overflow-wrap:anywhere;font-size:.78rem}} small{{color:#4c6157}}
</style><main><header><h1>{label}</h1><p>{subtitle}</p></header>{content}</main></html>""",
                        headers=HEADERS)


def sources_list(case: Case, *, include_background: bool = True) -> str:
    rows = []
    if case.vetted:
        for ref, row in case.vetted.evidence.items():
            captured = f" · 快照 {display_time(row.snapshot_at)}" if row.snapshot_at else ""
            rows.append(f'<li><strong>{escape(ref)}</strong>　{escape(row.label)} · '
                        f'<a href="{escape(row.fact.url)}">{escape(row.fact.source)}</a>{escape(captured)}</li>')
        if include_background:
            for ref, item in case.vetted.background.items():
                rows.append(f'<li><strong>{escape(ref)}</strong>　<a href="{REPORTS_URL}">{escape(item.citation)}</a></li>')
    else:
        rows = [f"<li><strong>{escape(key)}</strong>　{escape(value)}</li>" for key, value in case.sources.items()]
    return f"<ul>{''.join(rows)}</ul>"


def audit_page(case: Case, receipts: list[Receipt], *, retention_url: str | None = None) -> HTMLResponse:
    timeline = []
    for event in receipts:
        actor = "D · 群聊成員" if event.kind == "confirmation_denied" else ACTOR_LABELS[event.level]
        detail = event.detail
        if event.kind == "confirmation_approved" and not retention_url:
            detail = detail.partition(" 核准人代號 ")[0]
        timeline.append(f"""<li><strong>{escape(EVENT_LABELS.get(event.kind, event.kind))}</strong>
<div><small>{escape(display_time(event.at))} · {escape(actor)}</small></div>
<div>{escape(detail)}</div><div>收據指紋 <code>{escape(event.fingerprint or '')}</code></div></li>""")
    requester = f"<p>發問者代號 <code>{escape(case.requester_alias)}</code></p>" if case.requester_alias else ""
    title = "研究案件稽核 · 模擬" if case.simulated else "研究案件稽核"
    simulation_notice = '<p><strong>固定模擬情境，不計入真實帳本或準確率。</strong></p>' if case.simulated else ""
    retention = ""
    if retention_url:
        url = escape(retention_url, quote=True)
        retention = (f'<details><summary>匯出這個案件的留存紀錄</summary>'
                     f'<a href="{url}">下載 JSON</a> · <a href="{url}&amp;format=html">下載 HTML</a></details>')
    elif case.conversation is not None and not case.simulated:
        retention = f"<p>理專可在官方帳號的私訊輸入 <code>留存 {escape(case.id)}</code> 開啟留存匯出。</p>"
    workflow_credit = f"<p>{ATTRIBUTION}</p><p>{DISCLAIMER}</p>" if case.segment_focus is not None else ""
    return document(title, f"""<section>{simulation_notice}<h2>{escape(case.topic)}</h2>
<p>案件 <code>{escape(case.id)}</code></p>{requester}{retention}{workflow_credit}</section>
<section><h2>研究資料出處</h2>{sources_list(case)}</section>
<section><h2>完整時間軸</h2><ol>{''.join(timeline)}</ol></section>""",
                    synthetic=case.vetted is None and case.research_message is None)


def report_page(case: Case) -> HTMLResponse:
    summary = case.published
    if summary is None:
        raise ValueError("The customer report must be approved first.")
    facts = "".join(f"<li>{escape(fact.label)} <strong>{escape(show_money_in_text(fact.value))}</strong>"
                    f"{escape(fact.source_label)}</li>" for fact in summary.facts)
    metadata = ""
    background = ""
    narrative = summary.narrative
    if case.vetted:
        metadata = f"<p>{escape(case.vetted.review_label)}</p>"
        if notice := case.vetted.snapshot_notice():
            metadata += f"<p>{escape(notice)}</p>"
        if case.vetted.background:
            entries = "".join(f'<p>{escape(item.summary)} <a href="{REPORTS_URL}">{escape(item.citation)}</a></p>'
                              for item in case.vetted.background.values())
            background = f"<section><h2>產業背景</h2>{entries}</section>"
    else:
        narrative = f"{narrative}\n{DISCLAIMER}"
    financial = f"<section><h2>數字出處</h2>{sources_list(case, include_background=False)}</section>" if facts else ""
    forecast = ""
    if case.forecasts:
        rows = []
        for lock in case.forecasts:
            badge = "（模擬）" if lock.simulated else ""
            rows.append(f"<li>{escape(lock.ticker)} {escape(lock.fact.period)} EPS 共識 "
                        f"{escape(lock.value_text)}〔{escape(lock.ref)}〕{badge}</li>")
        forecast = f"<section><h2>預測鎖定</h2><ul>{''.join(rows)}</ul></section>"
    elif case.forecast_notice:
        forecast = f"<section><h2>預測鎖定</h2><p>{escape(case.forecast_notice)}</p></section>"
    narrative_paragraphs = "".join(f"<p>{escape(line)}</p>" for line in narrative.splitlines())
    fact_list = f"<ul>{facts}</ul>" if facts else ""
    title = "理專研究摘要 · 模擬" if case.simulated else "理專研究摘要"
    return document(title, f"""<section><h2>{escape(summary.topic)}</h2>
{metadata}{narrative_paragraphs}{fact_list}</section>{financial}{forecast}{background}""", synthetic=case.vetted is None)
