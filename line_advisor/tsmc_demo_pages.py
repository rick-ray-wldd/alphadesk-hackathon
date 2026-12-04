from html import escape
from decimal import Decimal
from urllib.parse import urlsplit

from fastapi.responses import HTMLResponse

from .pages import document
from .research import DISCLAIMER
from .segment_focus import ATTRIBUTION
from .tsmc_demo import result_title
from .tsmc_demo_data import DemoContent, DemoSession, QuarterlyStatement, QuarterValue

STYLE = """
<style>
.demo-note{font-weight:750;color:#733713}.metric{margin:14px 0 0}.measure{margin:10px 0 18px}
.reading{display:flex;justify-content:space-between;flex-wrap:wrap;gap:2px 12px}
.track{margin-top:4px;height:12px;border-radius:5px;background:#e9eee8;overflow:hidden}.bar{height:100%;border-radius:5px;background:#536fa5}
.bar.selected{background:#176648}.responses li{overflow-wrap:anywhere}
figcaption{color:#4a5b53;font-size:.85rem}.amounts{font-variant-numeric:tabular-nums}
.quarter-table{overflow-x:auto;margin:12px 0}.quarter-table table{width:100%;border-collapse:collapse;font-size:.85rem}
.quarter-table :is(th,td){border:1px solid #d6e2d9;padding:7px 9px;white-space:nowrap}
.quarter-table thead{background:#edf5ef}.quarter-table tbody th{text-align:left;background:#fbfdfb}
.quarter-table td{text-align:right;font-variant-numeric:tabular-nums}.quarter-source{color:#4a5b53;font-size:.85rem}
</style>
"""


def bars_chart(points: list[tuple[str, Decimal, str]], unit: str, caption: str) -> str:
    limit = max(abs(value) for _, value, _ in points) or 1
    bars = []
    for label, value, emphasis in points:
        width = abs(value) / limit * 100
        bars.append(f'<div class="measure"><div class="reading"><span>{label}</span><span class="amounts">{value:+f}{unit}</span></div>'
                    f'<div class="track" aria-hidden="true"><div class="bar{emphasis}" style="width:{width:.3f}%"></div></div></div>')
    return f'<figure class="metric"><figcaption>{escape(caption)}</figcaption>{"".join(bars)}</figure>'


def growth_chart(content: DemoContent, *, advisor: bool) -> str:
    data = content.analysis
    points = [("下緣", data.growth_low, "")]
    if advisor:
        points.append(("研究取用值", data.growth_selected, " selected"))
    points.append(("上緣", data.growth_high, ""))
    return bars_chart(points, "%", f"{content.period} 年美元營收成長情境 · 來源為隊友的台積電核心問題拆解")


def sources(content: DemoContent) -> str:
    entries = []
    for source in content.sources.values():
        label = escape(source.name)
        if source.url:
            parts = urlsplit(source.url)
            if parts.scheme == "https" and parts.hostname and not parts.username:
                label = f'<a href="{escape(source.url, quote=True)}">{label}</a>'
        entries.append(f"<li>{label}（{escape(source.date)}）</li>")
    return f"<ul>{''.join(entries)}</ul>"


def finish(title: str, content: str) -> HTMLResponse:
    footer = f"<p><small>{ATTRIBUTION}<br>{DISCLAIMER}</small></p>"
    page = document(title, f'<div class="demo-note">示範資料</div>{STYLE}{content}{footer}', synthetic=False)
    page.headers["X-Robots-Tag"] = "noindex, nofollow"
    return page


def quarter_display(value: QuarterValue, unit: str) -> str:
    if isinstance(value, Decimal):
        if unit == "percent":
            return f"{value * 100:.1f}%"
        if unit == "amount_1":
            return f"{value:,.1f}"
        if unit == "eps":
            return f"{value:.2f}"
        return f"{value:,.2f}"
    return {None: "—", "待協調者填": "待填"}.get(value, value)


def quarterly_table(statement: QuarterlyStatement) -> str:
    actual = "".join(f'<th rowspan="2" scope="col">{escape(quarter)}<br>財報實際</th>'
                     for quarter in statement.historical_periods)
    forecast = "".join(f'<th scope="col">{heading}</th>' for heading in ("我的預估", "共識", "公司財測", "財報實際"))
    rows = []
    for row in statement.rows:
        cells = "".join(f'<td>{escape(quarter_display(value, row.unit))}</td>' for value in row.values)
        rows.append(f'<tr data-workbook-row="{row.source_row}"><th scope="row">{escape(row.label)}</th>{cells}</tr>')
    notes = "".join(f"<li>{escape(note)}</li>" for note in statement.notes)
    return (f'<section id="quarterly-statement"><h2>最近五季的損益數字是多少？</h2><p><strong>簡明損益表</strong></p>'
            f'<div class="quarter-table" role="region" aria-label="季度簡明損益表" tabindex="0"><table><thead>'
            f'<tr><th rowspan="2" scope="col">項目</th>{actual}'
            f'<th scope="colgroup" colspan="4">{escape(statement.forecast_period)}</th></tr>'
            f'<tr>{forecast}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
            f'<p class="quarter-source">{escape(statement.source)}</p><ul>{notes}</ul></section>')


def report(session: DemoSession) -> HTMLResponse:
    content = session.content
    sections = "".join(f"<section><h2>{escape(row.title)}</h2><p><strong>{escape(row.text)}</strong></p></section>"
                       for row in content.report_sections)
    entries = []
    for factor in content.analysis.factors:
        entries.append(f"<section><h2>{escape(factor.name)}的區間怎麼定？</h2><p><strong>{escape(factor.range)}</strong></p>"
                       f"<ul><li>{escape(factor.excluded)}</li><li>{escape(factor.source)}</li></ul></section>")
    answers = ""
    if session.advisor_answers:
        rows = "".join(f"<li>{escape(label)}<br>{escape(session.advisor_answers.get(str(i), '待理專填寫'))}</li>"
                       for i, label in enumerate(content.analysis.answer_fields, 1))
        answers = f'<section class="responses"><h2>理專怎麼回答？</h2><ol>{rows}</ol></section>'
    order = content.order_scenario
    if order and session.order_judgment:
        choice = order.options[session.order_judgment]
        answers += (f'<section><h2>理專認列多少新增營收？</h2><p><strong>{escape(choice.label)}</strong></p>'
                    f'<p>{escape(choice.explanation)}</p></section>')
    quarters = quarterly_table(content.quarterly_statement) if content.quarterly_statement is not None else ""
    return finish(f"{content.company} {content.ticker}｜{content.period} 年營收能長多少？",
                  f"{sections}<section><h2>情境區間是多少？</h2><p><strong>{escape(result_title(content))}</strong></p>"
                  f"{growth_chart(content, advisor=True)}</section>{quarters}{''.join(entries)}{answers}"
                  f"<section><h2>資料從哪裡來？</h2>{sources(content)}</section>")


def customer(session: DemoSession) -> HTMLResponse:
    content = session.content
    summary = "".join(f"<p>{escape(row)}</p>" for row in content.customer_summary)
    if order := content.order_scenario:
        chart = bars_chart([("無新增", Decimal(0), ""), ("全數新增", order.annual_usd_100m, " selected")],
                           " 億美元", "訂單分三年認列的示範假設。試算出處為隊友簡明損益表。")
    else:
        chart = growth_chart(content, advisor=False)
    return finish(f"{content.company} {content.ticker}｜研究摘要",
                  f'<section><h2>情報若屬實，{escape(content.period)} 年營收影響區間</h2>'
                  f'{summary}{chart}</section>')
