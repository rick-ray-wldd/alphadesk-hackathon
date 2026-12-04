import argparse
import asyncio
from collections.abc import Callable
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone
from hashlib import sha256
import json
import logging
from os import environ
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from typing import Literal
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware
import uvicorn

from demo_core.models import WorkflowError
from demo_core.storage import SQLiteDemoStore

from .activity import locked_estimates
from .activity_pages import research_history_page, scorecard_page
from .advisor_tasks import HANDOFF_LIFETIME, handoff_page
from .combo_pages import return_to_line_page
from .combo_review import ReviewedLedger as AdvisorLedger
from .combo_review import ReviewedWorkflow as AdvisorWorkflow
from .combo_routes import RETENTION_IN_LINE, mount_combo
from .customer import LIFETIME, customer_page, reviewed_customer
from .domain_alpha import DomainAlpha
from .forecast_ledger import DEMO_FIXTURE, ForecastLedger
from .full_lab import FullLab
from .income_data import ConsensusQuote, native_consensus
from .links import Scope, VisitLinks
from .local_whisper import LocalWhisper, Transcription
from .open_research import OpenResearch
from .organism import OrganismReports
from .pages import audit_page, report_page
from .research import Reviewer, load_fixture, review_fixture
from .research_model import HAIKU, SONNET, AnthropicResearchModel, ModelUnavailable, OpenAIResearchModel, RecordedResearchModel
from .retention_export import export_record
from .segment_focus import SegmentFocus, demo_focus, native_focus
from .simulation import ReconciliationSimulation, fixture_research
from .transport import Gateway, GatewayError, LineGateway, RecordedGateway, read_keychain, signature, valid_signature
from .tsmc_demo import TsmcDemo, voice_topics
from .tsmc_demo_data import MEETING_ID, VOICE_ID
from .tsmc_demo_pages import customer as demo_2330_customer, report as demo_2330_report
from .voice_research import DEMO_AUDIO_ID, VoiceResearch, demo_download
from .webhook import GroupMode, QUESTION, Webhook

HOST = "127.0.0.1"
DEFAULT_PORT = 8790
LIVE_ORIGIN = "https://line-demo.raytsai.dev"
STATE_DIR = Path(".line-state")
PREVIEW = Path(__file__).with_name("preview.html")
OFFLINE_SIGNER = sha256(b"offline replay fixture only").digest()
OFFLINE_ACTOR = "offline-ray"
MAX_BODY = 256 * 1024
LOGGER = logging.getLogger(__name__)


def configured_port() -> int:
    try:
        port = int(environ.get("LINE_ADVISOR_PORT", str(DEFAULT_PORT)))
    except ValueError:
        port = 0
    if not 1 <= port <= 65535:
        raise ValueError("LINE_ADVISOR_PORT 必須是 1 到 65535 的整數。")
    return port


def configured_group_mode() -> GroupMode:
    mode = environ.get("LINE_GROUP_MODE", "mention")
    if mode == "mention" or mode == "all":
        return mode
    raise ValueError("LINE_GROUP_MODE 必須是 mention 或 all。")


def configured_full_lab() -> bool:
    mode = environ.get("LINE_FULL_LAB", "off")
    if mode not in ("on", "off"):
        raise ValueError("LINE_FULL_LAB 必須是 on 或 off。")
    return mode == "on"


class OfflineStep(BaseModel, extra="forbid"):
    event: Literal["question", "postback", "audio", "file"]
    data: str = Field(default="", max_length=300)


def fixture_packet(event: str, data: str = "", *, user_id: str | None = OFFLINE_ACTOR, source_type: str = "user",
                   chat_id: str = "offline-chat", event_id: str | None = None,
                   mentionees: list[dict] | None = None) -> tuple[bytes, str]:
    identity = event_id or uuid4().hex
    source = {"type": source_type}
    if user_id is not None:
        source["userId"] = user_id
    if source_type in ("group", "room"):
        source[f"{source_type}Id"] = chat_id
    fixture = {"source": source, "mode": "active", "webhookEventId": identity}
    if event != "leave":
        fixture["replyToken"] = f"offline-{identity}"
    if event == "question":
        message = {"type": "text", "text": data or QUESTION}
        if mentionees is not None:
            message["mention"] = {"mentionees": mentionees}
        fixture.update(type="message", message=message)
    elif event == "postback":
        fixture.update(type="postback", postback={"data": data})
    elif event == "audio":
        fixture.update(type="message", message={"type": "audio", "id": data or DEMO_AUDIO_ID,
                                                 "contentProvider": {"type": "line"}, "duration": 42000 if data == MEETING_ID else 7000})
    elif event == "file":
        fixture.update(type="message", message={"type": "file", "id": data or DEMO_AUDIO_ID, "fileName": "voice-demo.mp3"})
    else:
        fixture["type"] = event
    body = json.dumps({"events": [fixture]}, ensure_ascii=False, separators=(",", ":")).encode()
    return body, signature(body, OFFLINE_SIGNER)


def create_app(database: Path, *, gateway: Gateway, signing_key: bytes, ray_user_id: str,
               offline: bool = False, clock: Callable[[], datetime] | None = None,
               reviewer: Reviewer = review_fixture, port: int = DEFAULT_PORT, group_mode: GroupMode = "mention",
               open_research: OpenResearch | None = None, forecasting: ForecastLedger | None = None,
               simulation: ReconciliationSimulation | None = None, full_lab: FullLab | None = None,
               customer_sharing: bool = False, segment_lookup: Callable[[str], SegmentFocus] | None = None,
               income_consensus: Callable[[str, str, str], dict[str, ConsensusQuote]] | None = None,
               voice_download: Callable[[str, Path], None] | None = None,
               voice_transcribe: Callable[[Path], Transcription] | None = None, demo_2330: bool = False) -> FastAPI:
    store = SQLiteDemoStore(database, AdvisorLedger)
    config = {"now": clock} if clock else {}
    workflow = AdvisorWorkflow(store, load_fixture(), reviewer, open_research=open_research, forecasting=forecasting, **config)
    fixtures = gateway if offline and isinstance(gateway, RecordedGateway) else None
    links = VisitLinks(f"http://{HOST}:{port}" if offline else LIVE_ORIGIN, signing_key)
    tsmc = TsmcDemo(workflow, links) if demo_2330 else None
    voice = None
    if voice_download is not None:
        model = getattr(open_research, "model", None) if offline else None
        voice = VoiceResearch(workflow, model, voice_download, voice_transcribe or LocalWhisper.configured().transcribe,
                              demo_topics=voice_topics if tsmc else None)
    handler = Webhook(workflow, gateway, links, ray_user_id, signing_key=signing_key, group_mode=group_mode,
                      simulation=simulation, full_lab=full_lab, customer_sharing=customer_sharing, segment_lookup=segment_lookup,
                      income_rows=getattr(open_research, "rows_for", None), income_consensus=income_consensus, voice=voice,
                      tsmc_demo=tsmc, live=not offline)

    async def patrol() -> None:
        while True:
            await asyncio.sleep(30)
            await run_in_threadpool(workflow.sweep)
            if simulation is not None:
                await run_in_threadpool(simulation.workflow.sweep)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        task = asyncio.create_task(patrol())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
            if voice is not None:
                await run_in_threadpool(voice.close)

    app = FastAPI(title="LINE 理專研究助手", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    allowed_hosts = ["localhost", "127.0.0.1"]
    allowed_hosts += ["testserver"] if offline else ["line-demo.raytsai.dev"]
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts)

    @app.exception_handler(WorkflowError)
    async def workflow_error(_request: Request, error: WorkflowError):
        return JSONResponse(status_code=error.status, content={"detail": str(error)}, headers={"Cache-Control": "no-store"})

    @app.post("/line/webhook")
    async def webhook(request: Request) -> Response:
        provided = request.headers.get("X-Line-Signature", "")
        if not provided:
            return Response(status_code=401)
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > MAX_BODY:
                return Response(status_code=413)
            raw.extend(chunk)
        body = bytes(raw)
        if not valid_signature(body, signing_key, provided):
            return Response(status_code=401)
        try:
            payload = json.loads(body)
        except (UnicodeDecodeError, json.JSONDecodeError):
            return Response(status_code=400)
        if not isinstance(payload, dict) or not isinstance(payload.get("events"), list):
            return Response(status_code=400)
        success = True
        for event in payload["events"]:
            try:
                handled = await run_in_threadpool(handler.handle, event)
            except Exception as error:
                LOGGER.error("LINE webhook event failed kind=%s", type(error).__name__)
                handled = False
            if not handled:
                success = False
        return Response(status_code=200 if success else 503)

    def check_visit(scope: Scope, case_id: str, until: str, proof: str) -> None:
        if not re.fullmatch(r"[0-9a-f]{32}", case_id) or not links.allowed(scope, case_id, until, proof):
            raise HTTPException(403, "請從 LINE 的有效連結開啟。", headers={"Cache-Control": "no-store"})

    def checked_case(scope: Scope, case_id: str, until: str, proof: str):
        check_visit(scope, case_id, until, proof)
        try:
            return workflow.get(case_id)
        except WorkflowError as error:
            if error.status == 404 and simulation is not None:
                return simulation.workflow.get(case_id)
            raise

    def checked_activity(scope: Scope, case_id: str, until: str, proof: str):
        check_visit(scope, case_id, until, proof)
        try:
            return workflow.activity(case_id)
        except WorkflowError as error:
            if error.status == 404 and simulation is not None:
                return simulation.workflow.activity(case_id)
            raise

    @app.get("/audit/{case_id}")
    def audit(case_id: str, until: str = "", proof: str = ""):
        if links.allowed("audit-retention", case_id, until, proof):
            check_visit("audit-retention", case_id, until, proof)
            case, receipts = workflow.get(case_id)
            if workflow.guest_private_case(case):
                return return_to_line_page(RETENTION_IN_LINE, "在原對話輸入「留存」與案件代號。")
            if case.simulated and not handler.demo_edition(case.id):
                raise WorkflowError(404, "模擬案件沒有留存匯出。")
            retention_url = links.issue("retention", case.id, expires_at=datetime.fromtimestamp(int(until), timezone.utc))
            return audit_page(case, receipts, retention_url=retention_url)
        case, receipts = checked_case("audit", case_id, until, proof)
        if workflow.guest_private_case(case):
            return return_to_line_page(RETENTION_IN_LINE, "在原對話輸入「留存」與案件代號。")
        return audit_page(case, receipts)

    @app.get("/retention/{case_id}")
    def retention(case_id: str, until: str = "", proof: str = "", format: Literal["json", "html"] = "json"):
        check_visit("retention", case_id, until, proof)
        case, receipts = workflow.get(case_id)
        if workflow.guest_private_case(case):
            return return_to_line_page(RETENTION_IN_LINE, "在原對話輸入「留存」與案件代號。")
        if case.simulated and not handler.demo_edition(case.id):
            raise WorkflowError(404, "模擬案件沒有留存匯出。")
        return export_record(case, receipts, format)

    @app.get("/report/{case_id}")
    def report(case_id: str, until: str = "", proof: str = ""):
        case, _ = checked_case("report", case_id, until, proof)
        if case.published is None:
            raise HTTPException(404, "尚無可提供的研究摘要。", headers={"Cache-Control": "no-store"})
        return report_page(case)

    if tsmc is not None:
        @app.get("/tsmc-brief/{case_id}")
        def tsmc_brief(case_id: str, until: str = "", proof: str = ""):
            check_visit("tsmc-brief", case_id, until, proof)
            return demo_2330_report(tsmc.get(case_id))

        @app.get("/tsmc-customer/{case_id}")
        def tsmc_customer(case_id: str, until: str = "", proof: str = ""):
            check_visit("tsmc-customer", case_id, until, proof)
            session = tsmc.get(case_id)
            if session.customer_approved_at is None:
                raise WorkflowError(404, "這個 2330 客戶示範簡版還未核准。")
            if until != str(int((session.customer_approved_at + LIFETIME).timestamp())):
                raise WorkflowError(403, "這個 2330 客戶示範簡版連結無效。")
            return demo_2330_customer(session)

    @app.get("/scorecard/{case_id}")
    def scorecard(case_id: str, until: str = "", proof: str = ""):
        activity = checked_activity("scorecard", case_id, until, proof)
        if activity.anchor.published is None and not any(lock.settlement for lock in locked_estimates(activity.anchor)):
            raise WorkflowError(404, "此案件沒有成績單連結。")
        return scorecard_page(activity.scorecard())

    @app.get("/research-history/{case_id}")
    def research_history(case_id: str, until: str = "", proof: str = ""):
        activity = checked_activity("research-history", case_id, until, proof)
        if activity.anchor.published is None:
            raise WorkflowError(404, "此案件尚未核准。")
        return research_history_page(activity)

    @app.get("/handoff/{handoff_id}")
    def handoff(handoff_id: str, until: str = "", proof: str = ""):
        check_visit("handoff", handoff_id, until, proof)
        snapshot = handler.advisor_tasks.snapshot(handoff_id)
        if until != str(int((snapshot.created_at + HANDOFF_LIFETIME).timestamp())):
            raise WorkflowError(403, "這個交接連結無效。")
        if workflow.guest_scope(snapshot.owner_alias) is not None:
            return return_to_line_page("示範版：交接摘要請在 LINE 對話中查看", "回到原對話，重新輸入交接指令。")
        return handoff_page(snapshot, workflow.now())

    if customer_sharing:
        @app.get("/customer/{case_id}")
        def customer(case_id: str, until: str = "", proof: str = ""):
            case, _ = checked_case("customer", case_id, until, proof)
            if not case.published_at or until != str(int((case.published_at + LIFETIME).timestamp())):
                raise HTTPException(403, "這個客戶版連結無效。", headers={"Cache-Control": "no-store"})
            verified = reviewed_customer(case)
            if verified is None:
                raise HTTPException(404, "目前沒有可分享的客戶摘要。", headers={"Cache-Control": "no-store"})
            return customer_page(verified)

    if fixtures is not None:
        @app.get("/")
        def preview():
            return FileResponse(PREVIEW, media_type="text/html", headers={"Cache-Control": "no-store"})

        @app.post("/offline/envelope")
        def envelope(step: OfflineStep):
            body, signed = fixture_packet(step.event, step.data)
            return {"body": body.decode(), "signature": signed}

        @app.get("/offline/messages")
        def messages():
            return JSONResponse(fixtures.transcript(), headers={"Cache-Control": "no-store"})

        @app.get("/offline/capabilities")
        def capabilities():
            return JSONResponse({"voice_demo": voice is not None,
                                 "tsmc_voice_fixtures": [VOICE_ID, MEETING_ID] if tsmc and voice else []},
                                headers={"Cache-Control": "no-store"})

    mount_combo(app, database, checked_case, offline=offline, live_origin=LIVE_ORIGIN, guest_private_case=workflow.guest_private_case)
    return app


def reconciliation_demo(database: Path, *, gateway: RecordedGateway, port: int = DEFAULT_PORT,
                        group_mode: GroupMode = "mention") -> FastAPI:
    fixture = json.loads(DEMO_FIXTURE.read_text(encoding="utf-8"))
    clock = datetime.fromisoformat(fixture["clock"])
    research = fixture_research(fixture, reports=OrganismReports())
    return create_app(database, gateway=gateway, signing_key=OFFLINE_SIGNER, ray_user_id=OFFLINE_ACTOR,
                      offline=True, port=port, group_mode=group_mode, open_research=research, clock=lambda: clock,
                      forecasting=ForecastLedger(database.parent, simulated=True))


def offline_app(database: Path, *, port: int = DEFAULT_PORT, group_mode: GroupMode = "mention",
                recorded_research: bool = False, reconcile_demo: bool = False) -> FastAPI:
    if reconcile_demo:
        return reconciliation_demo(database, gateway=RecordedGateway(push_enabled=False), port=port, group_mode=group_mode)
    research = OpenResearch(RecordedResearchModel(), None, reports=OrganismReports()) if recorded_research else None
    return create_app(database, gateway=RecordedGateway(), signing_key=OFFLINE_SIGNER,
                      ray_user_id=OFFLINE_ACTOR, offline=True, port=port, group_mode=group_mode, open_research=research,
                      customer_sharing=recorded_research, segment_lookup=demo_focus if recorded_research else None,
                      voice_download=demo_download if recorded_research else None, demo_2330=recorded_research)


def live_research() -> OpenResearch:
    anthropic_key = read_keychain("fintech-llm-key")
    try:
        model = AnthropicResearchModel(anthropic_key, SONNET, max_tokens=650, timeout=10)
    except ModelUnavailable:
        raise GatewayError("已讀到模型鑰匙圈項目，但格式無法辨識。") from None
    try:
        reviewer = OpenAIResearchModel(read_keychain("fintech-openai-key"))
        provider = "openai"
    except (GatewayError, ModelUnavailable):
        reviewer = AnthropicResearchModel(anthropic_key, HAIKU, max_tokens=180, timeout=8)
        provider = "haiku"
    return OpenResearch(model, DomainAlpha(STATE_DIR / "domain-alpha"), reports=OrganismReports(),
                        second_reviewer=reviewer, second_provider=provider)


def live_app(database: Path, *, push_enabled: bool, group_mode: GroupMode = "mention", full_lab_enabled: bool = False) -> FastAPI:
    token = read_keychain("fintech-line-token")
    key = read_keychain("fintech-line-secret")
    encoded_user = read_keychain("fintech-line-ray-user-id")
    if not re.fullmatch(rb"U[0-9a-fA-F]{32}", encoded_user):
        raise GatewayError("已讀到 Ray 的鑰匙圈項目，但無法辨識 LINE userId 格式。")
    if not token.isascii():
        raise GatewayError("已讀到 LINE token，但格式無法辨識。")
    ray_user_id = encoded_user.decode("ascii")
    research = live_research()
    segment_home = Path(environ.get("DOMAIN_ALPHA_HOME") or (Path.home() / "DomainAlpha"))
    gateway = LineGateway(token, ray_user_id, push_enabled=False)
    print("macOS 鑰匙圈：已讀到 LINE 與研究模型的必要項目。", flush=True)
    return create_app(database, gateway=gateway,
                      signing_key=key, ray_user_id=ray_user_id, group_mode=group_mode, open_research=research,
                      forecasting=ForecastLedger(STATE_DIR / "domain-alpha"),
                      simulation=ReconciliationSimulation(database.with_name(f"{database.stem}-simulation.sqlite3")),
                      full_lab=FullLab() if full_lab_enabled else None, customer_sharing=True,
                      segment_lookup=lambda ticker: native_focus(ticker, segment_home),
                      income_consensus=lambda ticker, period, unit: native_consensus(ticker, period, unit, segment_home),
                      voice_download=getattr(gateway, "download_audio", None), demo_2330=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=f"Run the LINE advisor on {HOST}:{DEFAULT_PORT} by default.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true")
    mode.add_argument("--recorded-research", action="store_true",
                      help="Replay recorded model responses with the saved data snapshots.")
    mode.add_argument("--reconcile-demo", action="store_true",
                      help="Use the fixed AVGO research and simulated earnings release.")
    parser.add_argument("--allow-ray-push", action="store_true", help="Enable Ray-only push after coordinator approval.")
    args = parser.parse_args()
    if args.allow_ray_push and not args.live:
        parser.error("--allow-ray-push requires --live")
    try:
        port = configured_port()
        group_mode = configured_group_mode()
        full_lab_enabled = configured_full_lab()
    except ValueError as error:
        parser.error(str(error))

    def serve(app: FastAPI) -> None:
        uvicorn.run(app, host=HOST, port=port, access_log=False, log_level="warning")

    if args.live:
        try:
            app = live_app(STATE_DIR / "live.sqlite3", push_enabled=args.allow_ray_push, group_mode=group_mode,
                           full_lab_enabled=full_lab_enabled)
        except GatewayError as error:
            parser.exit(1, f"{error}\n")
        serve(app)
    else:
        STATE_DIR.mkdir(exist_ok=True)
        with TemporaryDirectory(prefix="preview-", dir=STATE_DIR) as scratch:
            serve(offline_app(Path(scratch) / "advisor.sqlite3", port=port, group_mode=group_mode,
                              recorded_research=args.recorded_research, reconcile_demo=args.reconcile_demo))


if __name__ == "__main__":
    main()
