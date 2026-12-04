from pathlib import Path
from urllib.parse import parse_qsl, urlencode

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse
from starlette.concurrency import run_in_threadpool

from demo_core.models import WorkflowError

from .combo_navigation import private_result
from .combo_pages import HEADERS, compliance_page, deep_page, form_error_page, return_to_line_page
from .combo_policy import flagged
from .combo_review import summary_text
from .deep_research import DeepResearch
from .market_reference import comparison_html, read_reference

MAX_FORM = 16_384
FORM_ERROR_STATUSES = {403, 413, 415, 422}
DEEP_IN_LINE = "示範版：深度研究請在 LINE 對話中完成"
RETENTION_IN_LINE = "示範版：留存摘要請在 LINE 對話中查看"


async def form_fields(request: Request, *, live_origin: str) -> dict[str, str]:
    if request.headers.get("content-type", "").split(";", 1)[0] != "application/x-www-form-urlencoded":
        raise HTTPException(415, "請使用研究頁的表單。", headers=HEADERS)
    host = request.headers.get("host")
    origin = request.headers.get("origin")
    allowed_origins = {live_origin, f"https://{host}", f"http://{host}"}
    if request.headers.get("sec-fetch-site") == "cross-site" or (origin and origin not in allowed_origins):
        raise HTTPException(403, "請在原研究頁完成表單。", headers=HEADERS)
    chunks = bytearray()
    async for part in request.stream():
        if len(chunks) + len(part) > MAX_FORM:
            raise HTTPException(413, "表單內容過長。", headers=HEADERS)
        chunks.extend(part)
    try:
        fields = parse_qsl(chunks.decode("utf-8"), keep_blank_values=True, max_num_fields=16, errors="strict")
    except (UnicodeError, ValueError):
        raise HTTPException(422, "無法讀取表單。", headers=HEADERS) from None
    data = dict(fields)
    if len(data) != len(fields):
        raise HTTPException(422, "表單欄位重複。", headers=HEADERS)
    return data


def mount_combo(app: FastAPI, database: Path, checked_case, *, offline: bool, live_origin: str, guest_private_case) -> None:
    def require_published(case):
        if not private_result(case):
            raise HTTPException(404, "此案件沒有可開啟的內部研究頁。", headers=HEADERS)

    @app.get("/deep-research/{case_id}")
    def deep(case_id: str, until: str = "", proof: str = "", reference: str = ""):
        case, _ = checked_case("deep-research", case_id, until, proof)
        if guest_private_case(case):
            return return_to_line_page(DEEP_IN_LINE, "回到原對話，從研究流程繼續。")
        require_published(case)
        tool = DeepResearch(database, case)
        if not tool.tickers:
            raise HTTPException(404, "這份摘要沒有可用的公司資料。", headers=HEADERS)
        reference_html = ""
        if reference:
            if reference not in tool.tickers:
                raise HTTPException(404, "這份摘要沒有該公司的資料。", headers=HEADERS)
            recorded = offline or case.simulated or case.vetted is None
            rows = read_reference(reference, database, offline=recorded)
            reference_html = comparison_html(reference, rows, offline=recorded)
        return deep_page(case, tool, until, proof, reference_html=reference_html)

    @app.post("/deep-research/{case_id}")
    async def submit_deep(request: Request, case_id: str, until: str = "", proof: str = ""):
        browser = "text/html" in request.headers.get("accept", "")
        try:
            case, _ = await run_in_threadpool(checked_case, "deep-research", case_id, until, proof)
            if guest_private_case(case):
                return return_to_line_page(DEEP_IN_LINE, "回到原對話，從研究流程繼續。")
            require_published(case)
            data = await form_fields(request, live_origin=live_origin)
        except HTTPException as error:
            if browser and error.status_code in FORM_ERROR_STATUSES:
                return form_error_page(error.status_code, error.detail)
            raise
        tool = DeepResearch(database, case)
        try:
            await run_in_threadpool(tool.submit, data)
        except WorkflowError as error:
            if browser and error.status in FORM_ERROR_STATUSES:
                return form_error_page(error.status, str(error))
            return await run_in_threadpool(deep_page, case, tool, until, proof,
                                           error=str(error), data=data, status_code=error.status)
        query = urlencode({"until": until, "proof": proof})
        return RedirectResponse(f"/deep-research/{case_id}?{query}", status_code=303, headers=HEADERS)

    @app.get("/compliance/{case_id}")
    def compare(case_id: str, until: str = "", proof: str = ""):
        case, receipts = checked_case("compliance", case_id, until, proof)
        if guest_private_case(case):
            return return_to_line_page(RETENTION_IN_LINE, "在原對話輸入「留存」與案件代號。")
        require_published(case)
        if flagged(summary_text(case.published)):
            raise HTTPException(409, "已發布摘要需要重新覆核。", headers=HEADERS)
        return compliance_page(case, receipts)
