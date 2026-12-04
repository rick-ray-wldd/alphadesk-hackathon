from .deep_research import sources
from .links import Scope, VisitLinks
from .workflow import Case

INTERNAL_ACTIONS: tuple[tuple[Scope, str], ...] = (("deep-research", "深度研究"), ("compliance", "合規左右對照"))


def private_result(case: Case) -> bool:
    return case.published is not None and case.conversation is None and not case.simulated


def append_combo_actions(message: dict, case: Case, links: VisitLinks) -> None:
    if not private_result(case):
        return
    footer = message["contents"]["footer"]["contents"]
    for scope, label in INTERNAL_ACTIONS:
        if scope == "deep-research" and not sources(case):
            continue
        footer.append({"type": "button", "action": {"type": "uri", "label": label,
                                                   "uri": links.issue(scope, case.id)}})
