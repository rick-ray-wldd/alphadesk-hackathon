from html import escape
from urllib.parse import urlsplit

from fastapi.responses import HTMLResponse

from .pages import document
from .research import DISCLAIMER
from .segment_focus import ATTRIBUTION
from .tsmc_demo import result_title
from .tsmc_demo_data import DemoContent, DemoSession

STYLE = """
<style>
.demo-note{font-weight:750;color:#733713}.metric{margin:14px 0 0}.measure{margin:10px 0 18px}
.reading{display:flex;justify-content:space-between;flex-wrap:wrap;gap:2px 12px}
.track{margin-top:4px;height:12px;border-radius:5px;background:#e9eee8;overflow:hidden}.bar{height:100%;border-radius:5px;background:#536fa5}
.bar.selected{background:#176648}.responses li{overflow-wrap:anywhere}
figcaption{color:#4a5b53;font-size:.85rem}.amounts{font-variant-numeric:tabular-nums}
</style>
"""


def growth_chart(content: DemoContent, *, advisor: bool) -> str:
    data = content.analysis
    points = [("下緣", data.growth_low, "")]
    if advisor:
        points.append(("研究取用值", data.growth_selected, " selected"))
    points.append(("上緣", data.growth_high, ""))
    limit = max(abs(value) for _, value, _ in points) or 1
    bars = []
    for label, value, emphasis in points:
        width = abs(value) / limit * 100
        bars.append(f'<div class="measure"><div class="reading"><span>{label}</span><span class="amounts">{value:+f}%</span></div>'
                    f'<div class="track" aria-hidden="true"><div class="bar{emphasis}" style="width:{width:.3f}%"></div></div></div>')
    return (f'<figure class="metric"><figcaption>{escape(content.period)} 年美元營收成長情境 '
            f'· 來源為隊友的台積電核心問題拆解</figcaption>{"".join(bars)}</figure>')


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
    return finish(f"{content.company} {content.ticker}｜{content.period} 年營收能長多少？",
                  f"{sections}<section><h2>情境區間是多少？</h2><p><strong>{escape(result_title(content))}</strong></p>"
                  f"{growth_chart(content, advisor=True)}</section>{''.join(entries)}{answers}"
                  f"<section><h2>資料從哪裡來？</h2>{sources(content)}</section>")


def customer(session: DemoSession) -> HTMLResponse:
    content = session.content
    summary = "".join(f"<p>{escape(row)}</p>" for row in content.customer_summary)
    return finish(f"{content.company} {content.ticker}｜研究摘要",
                  f'<section><h2>情報若屬實，{escape(content.period)} 年營收影響區間</h2>'
                  f'{summary}{growth_chart(content, advisor=False)}</section>')
