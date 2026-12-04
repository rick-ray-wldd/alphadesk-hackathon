from html import escape
from typing import Literal

from fastapi.responses import JSONResponse

from demo_core.models import Receipt

from .organism import REPORTS_URL
from .pages import EVENT_LABELS, HEADERS, document
from .workflow import Case

DELIVERY_NOTE = "LINE 接受回覆請求代表研究助手已把訊息稿交回原聊天室。客戶是否收到理專轉傳，系統無法確認。"


def sources(case: Case) -> list[dict]:
    rows = {ref: {"ref": ref, "citation": citation} for ref, citation in case.sources.items()}
    if case.vetted:
        for ref, row in case.vetted.evidence.items():
            if ref in rows:
                rows[ref].update(url=row.fact.url, period=row.fact.period,
                                 snapshot_at=row.snapshot_at.isoformat() if row.snapshot_at else None)
        for ref, item in case.vetted.background.items():
            if ref in rows:
                rows[ref].update(url=REPORTS_URL, report_date=item.date)
    return list(rows.values())


def export_record(case: Case, receipts: list[Receipt], output_format: Literal["json", "html"]):
    approval = next((event for event in receipts if event.kind in {"confirmation_approved", "demo_2330_share_approved"}), None)
    record = {
        "schema_version": 1,
        "case_id": case.id,
        "topic": case.topic,
        "question": case.question,
        "requester_alias": case.requester_alias,
        "evidence_version": case.evidence_version,
        "sources": sources(case),
        "review": [event.model_dump(mode="json") for event in receipts if event.kind.startswith("review_")],
        "approval": {"approver_alias": case.approver_alias, "at": approval.at.isoformat(),
                     "receipt_fingerprint": approval.fingerprint} if approval else None,
        "customer_drafts": [{"sha256": fingerprint, **draft.model_dump(mode="json")}
                            for fingerprint, draft in case.retained_drafts.items()],
        "delivery_note": DELIVERY_NOTE,
        "receipts": [event.model_dump(mode="json") for event in receipts],
    }
    if output_format == "html":
        response = record_page(record)
    else:
        response = JSONResponse(record, headers=HEADERS)
    response.headers["Content-Disposition"] = f'attachment; filename="alphadesk-{case.id}.{output_format}"'
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


def record_page(record: dict):
    approval = record["approval"]
    timeline = "".join(f"<li>{escape(event['at'])} · {escape(EVENT_LABELS.get(event['kind'], event['kind']))}"
                       f"<br>{escape(event['detail'])}<br><code>{escape(event['fingerprint'] or '')}</code></li>"
                       for event in record["receipts"])
    source_rows = "".join(f"<li>{escape(row['ref'])} · {escape(row['citation'])}<br>"
                          f"{escape(row.get('url', ''))} {escape(row.get('snapshot_at') or '')}</li>"
                          for row in record["sources"])
    drafts = "".join(f"<p>SHA-256 <code>{escape(draft['sha256'])}</code><br>"
                     f"訊息稿備妥時間 {escape(draft['offered_at'])}<br>"
                     f"LINE 接受回覆時間 {escape(draft['line_reply_accepted_at'] or '無紀錄')}</p>"
                     f"<pre style='white-space:pre-wrap;overflow-wrap:anywhere'>{escape(draft['text'])}</pre>"
                     for draft in record["customer_drafts"])
    alias = approval["approver_alias"] if approval else None
    approved_at = approval["at"] if approval else None
    return document("研究案件留存紀錄", f"""
<section><h2>{escape(record['topic'])}</h2><p>案件 <code>{escape(record['case_id'])}</code></p>
<h2>發問</h2><p style="white-space:pre-wrap;overflow-wrap:anywhere">{escape(record['question'] or '無原始發問紀錄')}</p></section>
<section><h2>研究資料出處</h2><ul>{source_rows or '<li>無來源紀錄</li>'}</ul></section>
<section><h2>核准紀錄</h2><p>核准人代號 {escape(alias or '無紀錄')}<br>核准時間 {escape(approved_at or '無紀錄')}</p></section>
<section><h2>客戶訊息稿全文</h2><p>{DELIVERY_NOTE}</p>{drafts or '<p>無客戶訊息稿留存</p>'}</section>
<section><h2>覆核與案件時間軸</h2><ol>{timeline}</ol></section>""", synthetic=False)
