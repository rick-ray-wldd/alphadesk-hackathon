from copy import copy
from dataclasses import dataclass
import json

from pydantic import Field

from .combo_policy import flagged
from .open_research import Draft, OpenPreparation
from .research import DISCLAIMER, ResearchSummary
from .segment_focus import QuestionKind
from .workflow import AdvisorLedger, AdvisorWorkflow, Case


class ReviewedCase(Case):
    initial_draft: str | None = None


class ReviewedLedger(AdvisorLedger):
    cases: dict[str, ReviewedCase] = Field(default_factory=dict)


def summary_text(summary: ResearchSummary, *, include_disclaimer: bool = True) -> str:
    lines = [summary.topic, summary.narrative]
    lines.extend(f"{item.label} {item.value}{item.source_label}" for item in summary.facts)
    if include_disclaimer and DISCLAIMER not in summary.narrative:
        lines.append(DISCLAIMER)
    return "\n".join(lines)


@dataclass(frozen=True)
class ReviewedPreparation(OpenPreparation):
    initial_draft: str | None = None


class DraftCapture:
    def __init__(self, model):
        self.model = model
        self.first = None

    def complete(self, schema, instructions, inputs):
        raw = self.model.complete(schema, instructions, inputs)
        if schema is not Draft:
            return raw
        text = json.dumps(raw, ensure_ascii=False, indent=2)
        if self.first is None:
            self.first = text if len(text) <= 8000 else text[:8000] + "\n［原稿過長，後段已省略］"
        if flagged(text):
            # Use the existing review/retry path. The marker is never the retained original.
            return {"combo_policy": "目標價"}
        return raw


class ReviewedResearch:
    def __init__(self, original):
        self.original = original

    def prepare(self, question: str, *, selected_ticker: str | None = None,
                focus_segments: tuple[str, ...] = (), question_kind: QuestionKind | None = None) -> OpenPreparation:
        selection = {"selected_ticker": selected_ticker} if selected_ticker is not None else {}
        if focus_segments:
            selection["focus_segments"] = focus_segments
        if question_kind is not None:
            selection["question_kind"] = question_kind
        if not hasattr(self.original, "model"):
            return self.original.prepare(question, **selection)
        worker = copy(self.original)
        capture = DraftCapture(worker.model)
        worker.model = capture
        result = worker.prepare(question, **selection)
        return ReviewedPreparation(result.topic, result.message, result.reviews, result.vetted,
                                   company_choices=result.company_choices, researched_tickers=result.researched_tickers,
                                   initial_draft=capture.first)


class ReviewedWorkflow(AdvisorWorkflow):
    def __init__(self, *args, open_research=None, **kwargs):
        research = ReviewedResearch(open_research) if open_research is not None else None
        super().__init__(*args, open_research=research, **kwargs)

    def record_open_research(self, change, case, preparation):
        super().record_open_research(change, case, preparation)
        if case.conversation is None and isinstance(preparation, ReviewedPreparation) and preparation.initial_draft is not None:
            change.ledger.cases[case.id] = ReviewedCase(**case.model_dump(exclude={"initial_draft"}), initial_draft=preparation.initial_draft)

    def valid_prepared(self, case):
        if case.prepared is not None and flagged(summary_text(case.prepared)):
            return False
        return super().valid_prepared(case)
