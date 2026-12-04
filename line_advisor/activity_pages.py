from html import escape

from fastapi.responses import HTMLResponse

from .activity import ForecastScorecard, ResearchActivity, author_code, company_tickers, locked_estimates
from .links import display_time
from .pages import document
from .research import DISCLAIMER


def scorecard_page(card: ForecastScorecard) -> HTMLResponse:
    rows = []
    backtests = {}
    for row in card.rows:
        lock = row.lock
        assert lock.settlement is not None
        if history := lock.settlement.revenue_backtest:
            if history.mdape is not None:
                backtests.setdefault(lock.ticker, lock.backtest_text())
        count_note = '<p><small>同一公司同一期已有較早的鎖定紀錄，這筆不計入中位數。</small></p>' if row.ape is not None and not row.included else ''
        source = escape(lock.fact.url, quote=True)
        actual_source = escape(lock.actual_source)
        if not lock.simulated:
            actual_source = f'<a href="{source}">{actual_source}</a>'
        rows.append(f'<section><h2>{escape(lock.ticker)} · {escape(lock.fact.period)} 季度 EPS</h2>'
                    f'<p>鎖定 {escape(lock.value_text)} · {escape(display_time(lock.locked_at))}<br>'
                    f'鎖定來源 <a href="{source}">{escape(lock.fact.source)}</a></p>'
                    f'<p>實際 {row.actual.actual:f} {escape(lock.fact.unit)} · 公布日 {row.actual.reported_on}<br>'
                    f'實際來源 {actual_source}<br>對帳時間 {escape(display_time(row.actual.checked_at))}</p>'
                    f'<p>誤差（鎖定－實際）{escape(lock.error_text())}</p>{count_note}</section>')
    methodology = ('同一聊天室內，每檔股票的每一期算一次已對帳。誤差中位數採同一期最早鎖定且實際值非零的絕對百分比誤差。'
                   '清單保留每筆對帳。')
    summary = f'<section><h2>{escape(card.badge)}</h2><p>{methodology}</p></section>'
    empty = '<section><p>目前沒有已對帳的預估。</p></section>'
    history = ''.join(f'<li>{escape(ticker)} · {escape(detail)}</li>' for ticker, detail in sorted(backtests.items()))
    backtest_section = (f'<section><h2>營收歷史回測</h2><ul>{history}</ul>'
                        '<p>來源為 Domain Alpha 的 <code>accuracyReport</code>（<code>check_accuracy</code>）。</p></section>') if history else ''
    title = 'AlphaDesk 預估成績單 · 模擬' if card.simulated else 'AlphaDesk 預估成績單'
    return activity_document(title, summary + (''.join(rows) or empty) + backtest_section)


def research_history_page(activity: ResearchActivity) -> HTMLResponse:
    title = '我的研究清單' if activity.anchor.conversation is None else '團隊研究清單'
    if activity.anchor.simulated:
        title += ' · 模擬'
    rows = []
    for case in reversed(activity.published):
        tickers = '、'.join(company_tickers(case)) or '未標記個股'
        estimates = '、'.join(f'{lock.ticker} {lock.fact.period} EPS {lock.value_text}' for lock in locked_estimates(case))
        rows.append(f'<section><h2>{escape(tickers)}</h2><p>{escape(display_time(case.created_at))} · '
                    f'發問者代號 {author_code(case)}</p>'
                    f'<p>{escape(f"鎖定預估 {estimates}" if estimates else "當時未鎖定預估")}</p></section>')
    return activity_document(title, ''.join(rows) or '<section><p>目前沒有已核准的研究。</p></section>')


def activity_document(title: str, content: str) -> HTMLResponse:
    response = document(title, f'{content}<section><small>{DISCLAIMER}</small></section>', synthetic=False)
    response.headers['X-Robots-Tag'] = 'noindex, nofollow'
    return response
