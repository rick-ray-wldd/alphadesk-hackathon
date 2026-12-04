import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict
from starlette.middleware.trustedhost import TrustedHostMiddleware
import uvicorn

from demo_core.models import ActorRequest, WorkflowError
from m1.api import create_router as create_m1_router

from .models import Confirmation, Dashboard, Decision, DecisionResult, Scenario, Transaction
from .storage import SQLiteLedgerStore
from .workflow import DemoClock, M4Workflow, Reviewer, review_recorded_example, review_with_rules

STATE_DIRECTORY = Path(".m4-state")
CONSOLE = Path(__file__).with_name("console.html")


class InjectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scenario: Scenario


class DecisionRequest(ActorRequest):
    decision: Decision


def create_app(
    database: Path,
    *,
    clock: DemoClock | None = None,
    reviewer: Reviewer = review_with_rules,
) -> FastAPI:
    clock = clock or DemoClock()
    workflow = M4Workflow(SQLiteLedgerStore(database), clock.now, reviewer)
    app = FastAPI(title="個人理財 AI 總控", docs_url=None, redoc_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"])

    @app.exception_handler(WorkflowError)
    async def workflow_error(_request: Request, error: WorkflowError) -> JSONResponse:
        return JSONResponse(status_code=error.status, content={"detail": str(error)})

    @app.get("/", response_class=FileResponse, include_in_schema=False)
    def console() -> FileResponse:
        return FileResponse(CONSOLE, media_type="text/html")

    @app.get("/api/m4")
    def dashboard() -> Dashboard:
        return workflow.dashboard()

    @app.post("/api/m4/transactions")
    def inject(request: InjectRequest) -> Transaction:
        return workflow.inject(request.scenario)

    @app.post("/api/m4/cases/{case_id}/confirmation")
    def issue(case_id: str, request: ActorRequest) -> Confirmation:
        return workflow.issue(case_id, request.actor)

    @app.post("/api/m4/confirmations/{confirmation_id}/decision")
    def decide(confirmation_id: str, request: DecisionRequest, response: Response) -> DecisionResult:
        result = workflow.decide(confirmation_id, request.actor, request.decision)
        if result.outcome in ("expired", "closed"):
            response.status_code = 409
        return result

    @app.post("/api/m4/sweep")
    def sweep() -> Dashboard:
        return workflow.sweep()

    @app.post("/api/m4/demo-clock/advance")
    def advance() -> Dashboard:
        return workflow.advance_clock()

    @app.post("/api/m4/reset")
    def reset() -> Dashboard:
        return workflow.reset()

    app.include_router(create_m1_router(database.with_name(f"{database.stem}-m1.sqlite3"), clock.now))
    return app


def main() -> None:
    parser = argparse.ArgumentParser(description="Start the local M4 demo on loopback.")
    parser.add_argument("--port", type=int, default=8040)
    parser.add_argument("--review", choices=("rules", "recorded"), default="rules")
    args = parser.parse_args()
    reviewer = review_with_rules if args.review == "rules" else review_recorded_example
    STATE_DIRECTORY.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix="preview-", dir=STATE_DIRECTORY) as scratch:
        app = create_app(Path(scratch) / "ledger.sqlite3", reviewer=reviewer)
        uvicorn.run(app, host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
