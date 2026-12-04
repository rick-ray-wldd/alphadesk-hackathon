from datetime import datetime
import json
from pathlib import Path

from demo_core.models import WorkflowError
from demo_core.storage import SQLiteDemoStore

from .domain_alpha import MarketData, load_snapshot
from .forecast_ledger import DEMO_FIXTURE, ForecastLedger
from .open_research import OpenResearch
from .organism import OrganismReports
from .research import load_fixture, review_fixture
from .research_model import RecordedResearchModel
from .workflow import AdvisorLedger, AdvisorWorkflow


def fixture_research(fixture: dict, *, reports: OrganismReports | None = None) -> OpenResearch:
    forecast = MarketData.model_validate(fixture["forecast"])
    model = RecordedResearchModel()
    model.responses[fixture["question"]] = fixture["recording"]

    def snapshot(ticker: str) -> MarketData:
        return forecast if ticker == forecast.ticker else load_snapshot(ticker)

    return OpenResearch(model, None, snapshot=snapshot, reports=reports)


class ReconciliationSimulation:
    def __init__(self, database: Path):
        fixture = json.loads(DEMO_FIXTURE.read_text(encoding="utf-8"))
        self.question = fixture["question"]
        self.ticker, self.period = fixture["ticker"], fixture["release"]["ym"]
        clock = datetime.fromisoformat(fixture["clock"])
        research = fixture_research(fixture)
        vetted = research.prepare(self.question).vetted
        if vetted is None:
            raise ValueError("Invalid reconciliation fixture")
        self.vetted = vetted
        store = SQLiteDemoStore(database, AdvisorLedger)
        self.workflow = AdvisorWorkflow(store, load_fixture(), review_fixture, open_research=research,
                                        forecasting=ForecastLedger(database.parent, simulated=True, fixture_clock=clock))

    def check_scope(self, ticker: str, period: str | None) -> None:
        if ticker != self.ticker or (period is not None and period != self.period):
            raise WorkflowError(404, f"目前的固定模擬情境是 {self.ticker} {self.period}。")
