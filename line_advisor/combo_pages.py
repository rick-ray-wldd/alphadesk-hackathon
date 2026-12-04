from html import escape
from urllib.parse import urlencode

from fastapi.responses import HTMLResponse

from .combo_policy import flagged, highlight
from .combo_review import summary_text
from .deep_research import DeepResearch, OPERATORS, STEP_LABELS
from .links import display_time
from .pages import HEADERS as ADVISOR_HEADERS, sources_list
from .research import DISCLAIMER, load_fixture, research_draft
from .segment_focus import ATTRIBUTION, NEWS_LABEL

HEADERS = {
    **ADVISOR_HEADERS,
    "Content-Security-Policy": ADVISOR_HEADERS["Content-Security-Policy"] + "; form-action 'self'",
}


def document(title: str, content: str, *, status_code: int = 200) -> HTMLResponse:
    title = escape(title)
    return HTMLResponse(f"""<!doctype html>
<html lang="zh-Hant"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} · AlphaDesk</title>
<style>
:root{{font:16px/1.65 system-ui,sans-serif;color:#192a24;background:#f1f5ef}}
*{{box-sizing:border-box}}
body{{margin:0}}
main{{max-width:1040px;margin:auto;padding:24px 18px 42px}}
header{{padding:22px;background:#17392e;color:#fff;border-radius:12px}}
h1,h2,h3,p{{margin:0 0 10px}} h1{{font-size:clamp(1.6rem,5vw,2.25rem)}} h2{{font-size:1.24rem}}
section{{margin-top:14px;padding:18px;background:#fffefa;border:1px solid #d5e1d8;border-radius:9px;min-width:0}}
.split,.inputs{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px}}
.redline{{color:#8d1d28;background:#f9dce0;text-decoration-thickness:2px}}
.original,.approved{{white-space:pre-wrap;overflow-wrap:anywhere}}
.notice{{color:#6b2430;background:#fff0f2;padding:10px 13px;border-radius:5px}}
.steps{{display:flex;flex-wrap:wrap;gap:10px 26px;margin:18px 0 10px;padding-left:26px}}
[aria-current=step]{{font-weight:700;color:#175d43}}
form,fieldset,label{{display:grid;gap:6px}} form{{gap:12px}}
fieldset{{border:1px solid #d5e1d8;min-width:0;margin:0}}
input,textarea,select,button{{font:inherit;border:1px solid #7c9a8a;border-radius:5px;padding:8px 10px;max-width:100%}}
textarea{{resize:vertical}}
button{{justify-self:start;background:#175d43;color:#fff;border-color:#175d43;cursor:pointer}}
a{{color:#175d43}}
.return-to-line{{display:inline-block;padding:9px 15px;border-radius:5px;background:#175d43;color:#fff;text-decoration:none;font-weight:700}}
a:focus-visible,input:focus-visible,textarea:focus-visible,select:focus-visible,button:focus-visible{{outline:3px solid #9b711c;outline-offset:2px}}
li{{overflow-wrap:anywhere}} small{{color:#50645a}}
.table-wrap{{overflow:auto}} table{{border-collapse:collapse;width:100%;font-size:.92rem}}
caption{{font-weight:700;text-align:left;padding:6px 0}} th,td{{border:1px solid #d5e1d8;text-align:left;padding:8px;vertical-align:top}}
th{{background:#f2f7f1}} td div+div{{margin-top:9px}} .market-number{{font-variant-numeric:tabular-nums}}
@media(max-width:650px){{.split,.inputs{{grid-template-columns:1fr}}}}
</style></head><body><main>
<header><p>AlphaDesk · 理專內部研究</p><h1>{title}</h1></header>
{content}
<p><small>{DISCLAIMER}</small></p>
</main></body></html>""", headers=HEADERS, status_code=status_code)


def form_error_page(status: int, detail: str) -> HTMLResponse:
    title = {
        403: "無法開啟這份研究表單",
        413: "表單內容超過上限",
        415: "請從研究頁送出表單",
        422: "表單需要修正",
    }[status]
    return return_to_line_page(title, detail, status=status)


def return_to_line_page(title: str, detail: str, *, status: int = 403) -> HTMLResponse:
    return document(title, f'<section><p>{escape(detail)}</p>'
                    '<a class="return-to-line" href="https://line.me/R/">回到 LINE</a></section>', status_code=status)


def optional_original(case, receipts) -> str | None:
    if raw := getattr(case, "initial_draft", None):
        return raw
    fixture = load_fixture()
    had_replay_review = any(row.kind == "review_returned" and row.review_mode == "recorded_example" for row in receipts)
    if case.vetted is None and case.evidence_version == fixture.evidence_version and had_replay_review:
        return summary_text(research_draft(fixture, revised=False), include_disclaimer=False)
    return None


def rule_name(receipt) -> str:
    if "推薦用語或保證" in receipt.detail:
        return "研究摘要用語覆核"
    if hits := flagged(receipt.detail):
        return hits[0][2].name
    if any(word in receipt.detail for word in ("數字", "來源", "出處", "原值", "比較")):
        return "原值與來源核對"
    return "研究摘要覆核"


def compliance_page(case, receipts) -> HTMLResponse:
    original = optional_original(case, receipts)
    marked, rules = highlight(original) if original is not None else ("", [])
    left = (f'<div class="original">{marked}</div>' if original is not None else
            '<p>此案件未保存原稿。可在下方查看當時的覆核紀錄。</p>')
    bullets = "".join(f"<li><strong>{escape(rule.name)}</strong>　{escape(rule.reason)}</li>" for rule in rules)
    rationale = f"<h3>規則與改寫理由</h3><ul>{bullets}</ul>" if bullets else ""
    approved = summary_text(case.published)
    reviews = []
    for row in receipts:
        if row.kind in {"review_returned", "review_checked", "review_unavailable", "research_rewritten"}:
            status = {
                "review_returned": "退回", "review_checked": "覆核", "review_unavailable": "未完成",
                "research_rewritten": "改寫",
            }[row.kind]
            reviews.append(f"<li><strong>{status} · {escape(rule_name(row))}</strong><br>"
                           f"{escape(row.detail)}<br><small>{escape(display_time(row.at))}</small></li>")
    timeline = f"<ol>{''.join(reviews)}</ol>" if reviews else "<p>這個案件未保存覆核收據。</p>"
    return document("合規左右對照", f"""
<div class="split">
<section><h2>原稿</h2>{left}{rationale}</section>
<section><h2>合規版 · 已核准摘要</h2><div class="approved">{escape(approved)}</div>
<h3>資料出處</h3>{sources_list(case)}</section>
</div>
<section><h2>覆核紀錄</h2>{timeline}</section>""")


def options(values, selected="") -> str:
    return "".join(f'<option value="{escape(value)}"{" selected" if value == selected else ""}>{escape(label)}</option>'
                   for value, label in values)


def field(name: str, label: str, data, *, required=True, area=False, length=300, placeholder="") -> str:
    text = escape(data.get(name, ""))
    flags = " required" if required else ""
    if area:
        control = f'<textarea name="{name}" rows="3" maxlength="{length}"{flags}>{text}</textarea>'
    else:
        control = f'<input name="{name}" value="{text}" maxlength="{length}" placeholder="{escape(placeholder)}"{flags}>'
    return f"<label>{escape(label)}{control}</label>"


def select_field(name: str, label: str, items, data) -> str:
    return f'<label>{escape(label)}<select name="{name}">{options(items, data.get(name, ""))}</select></label>'


def deep_fields(tool: DeepResearch, progress, data: dict[str, str]) -> str:
    if progress.step == 1:
        return (
            select_field("ticker", "公司代號", [(ticker, ticker) for ticker in tool.tickers], data)
            + select_field("question_kind", "核心問題題型", [("research", "一般研究問題"), ("news", NEWS_LABEL)], data)
            + field("question", "你想驗證什麼？", data, area=True)
            + field("metric", "用哪個指標驗證？", data, length=100, required=False, placeholder="例如連續兩季的營收差額")
            + field("unit", "結果單位", data, length=40, required=False, placeholder="例如美元／股")
            + "<p><small>選擇新消息／預期差時，可以只填一句消息或問題。例：剛接到 2 億大單，對明年營收／毛利的影響？</small></p>"
        )
    if progress.step == 2:
        available = [(ref, f"〔{ref}〕{item.label} · {item.value} {item.unit}") for ref, item in tool.sources.items()]
        available.append(("manual", "自行填寫試算假設"))
        parts = []
        for symbol in ("a", "b"):
            controls = select_field(f"{symbol}_ref", "數字來源", available, data)
            controls += field(f"{symbol}_value", "手動數值（選假設時填）", data, required=False, length=45)
            controls += field(f"{symbol}_basis", "假設依據（選假設時填）", data, required=False, length=150)
            parts.append(f"<fieldset><legend>輸入 {symbol.upper()}</legend>{controls}</fieldset>")
        controls = select_field("operator", "兩項如何運算", list(OPERATORS.items()), data)
        return f'<div class="inputs">{"".join(parts)}</div>{controls}'
    if progress.step == 3:
        currency = "新台幣" if progress.ticker.isdigit() else "美元"
        return (select_field("key", "假設項目", [("revenue", f"營收（{currency}）"), ("op_margin", "營業利益率（%）")], data)
                + field("period", "財年季度，使用 * 套用到所有預估季度", data, length=5, placeholder="4Q27")
                + field("value", "試算數值（依上方所選單位）", data, length=45)
                + field("basis", "假設依據", data, area=True))
    return (field("answer", "你的文字結論", data, area=True)
            + field("falsifier", "哪個觀察會推翻它？", data, required=False, area=True))


def deep_page(case, tool: DeepResearch, until: str, proof: str, *, error: str = "", data=None,
              status_code=200, reference_html: str = "") -> HTMLResponse:
    progress = tool.progress()
    progress_items = []
    for index, title in enumerate(STEP_LABELS, 1):
        current = ' aria-current="step"' if index == progress.step else ""
        progress_items.append(f"<li{current}>{escape(title)}</li>")
    position = f'<ol class="steps" aria-label="建模進度">{"".join(progress_items)}</ol>'
    error_html = f'<p class="notice" role="alert">{escape(error)}</p>' if error else ""
    results = ""
    if progress.question is not None:
        results += f"<p><strong>核心問題</strong>　{escape(progress.question['question'])}</p>"
        if progress.question.get("definition", "").startswith(NEWS_LABEL):
            results += f"<p>{NEWS_LABEL} · 理專提供的消息待驗證。</p>"
    if result := progress.result:
        results += f"<p><strong>公式結果</strong>　{escape(str(result['value']))} {escape(progress.question['unit'])}</p>"
    if assumption := progress.assumption:
        currency = "TWD" if progress.ticker.isdigit() else "USD"
        unit = "比率" if assumption["key"] == "op_margin" else currency
        results += (f"<p><strong>已存模型假設</strong>　{escape(str(assumption['value']))} "
                    f"{unit} · {escape(assumption['period'])}</p>")
        results += f"<p><strong>假設依據</strong>　{escape(assumption['basis'])}</p>"
    if progress.step == 5:
        results += f"<p><strong>研究結論</strong>　{escape(progress.question['answer'])}</p>"
        if falsifier := progress.question.get("falsifier"):
            results += f"<p><strong>可推翻條件</strong>　{escape(falsifier)}</p>"
        form = ""
        title = "研究已儲存"
    else:
        title = STEP_LABELS[progress.step - 1]
        query = escape(urlencode({"until": until, "proof": proof}))
        initial = ({"question": case.question or "", "question_kind": "news"}
                   if progress.step == 1 and case.question_kind == "news" else {})
        controls = deep_fields(tool, progress, initial if data is None else data)
        form = f"""<form method="post" action="/deep-research/{escape(case.id)}?{query}">
<input type="hidden" name="step" value="{progress.step}">
{controls}
<button type="submit">{"儲存研究答案" if progress.step == 4 else "儲存並繼續"}</button>
</form>"""
    facts = "".join(f"<li>〔{escape(ref)}〕{escape(item.label)}　{escape(item.value)} {escape(item.unit)}</li>"
                    for ref, item in tool.sources.items())
    reference_links = []
    for ticker in tool.tickers:
        query = escape(urlencode({"until": until, "proof": proof, "reference": ticker}))
        reference_links.append(f'<a href="/deep-research/{escape(case.id)}?{query}#market-reference">'
                               f'{escape(ticker)} 估值參考</a>')
    reference_nav = f"<p>{'　'.join(reference_links)}</p>" if reference_links else ""
    focus = ""
    if case.segment_focus is not None:
        names = "、".join(case.segment_focus.names) or "無選定業務"
        citation = case.segment_focus.citation or "Domain Alpha 分部資料不足"
        focus = f"<p>重點業務 {escape(names)}</p><p>{escape(citation)}</p>"
    return document("簡化深度研究", f"""
<section><h2>{escape(case.topic)}</h2>{focus}{reference_nav}{position}<h3>{title}</h3>{error_html}{results}{form}<p><small>{ATTRIBUTION}</small></p></section>
<section><h2>這份摘要的數字與出處</h2><ul>{facts}</ul>{sources_list(case)}</section>{reference_html}""", status_code=status_code)
