from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Response
from fastapi.responses import FileResponse

from demo_core.models import ActorRequest
from demo_core.storage import SQLiteDemoStore

from .workflow import Approval, M1Ledger, M1View, M1Workflow

CONSOLE = Path(__file__).with_name("console.html")


def create_router(database: Path, now: Callable[[], datetime]) -> APIRouter:
    workflow = M1Workflow(SQLiteDemoStore(database, M1Ledger), now)
    router = APIRouter()

    @router.get("/m1", response_class=FileResponse, include_in_schema=False)
    def console() -> FileResponse:
        return FileResponse(CONSOLE, media_type="text/html")

    @router.get("/api/m1")
    def dashboard() -> M1View:
        return workflow.dashboard()

    @router.post("/api/m1/scan")
    def scan() -> M1View:
        return workflow.scan()

    @router.post("/api/m1/confirmations/{confirmation_id}/approve")
    def approve(confirmation_id: str, request: ActorRequest, response: Response) -> dict[str, Approval]:
        outcome = workflow.approve(confirmation_id, request.actor)
        if outcome == "expired":
            response.status_code = 409
        return {"outcome": outcome}

    @router.post("/api/m1/reset")
    def reset() -> M1View:
        return workflow.reset()

    return router
