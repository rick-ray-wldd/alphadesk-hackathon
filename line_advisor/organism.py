from collections import defaultdict
import json
from pathlib import Path
import re

from pydantic import BaseModel, Field

from .research import RECOMMENDATION

REPORTS_URL = "https://zyaoceng.github.io/organism/"
KNOWLEDGE_BASE = Path(__file__).resolve().parents[1] / "data" / "organism-reports"


class Background(BaseModel, frozen=True, extra="forbid"):
    topic: str = Field(min_length=1, max_length=80)
    date: str = Field(pattern=r"^\d{4}-\d{2}(-\d{2})?$")
    summary: str = Field(min_length=1, max_length=260)

    @property
    def citation(self) -> str:
        return f"有機體研究報告集（zyaoceng，{self.topic}，{self.date}）"

    def allowed(self) -> bool:
        return not any(char.isnumeric() for char in self.summary) and not RECOMMENDATION.search(self.summary)


class OrganismReports:
    def __init__(self, directory: Path = KNOWLEDGE_BASE):
        manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        notes = json.loads((directory / "background.json").read_text(encoding="utf-8"))
        self.reports = {}
        self.corpus = defaultdict(list)
        for report in manifest["reports"]:
            ref = report["id"]
            lines = (directory / report["text"]).read_text(encoding="utf-8").splitlines()
            self.corpus[report["topic"]].append((ref, report["date"], lines))
            if ref not in notes:
                continue
            note = notes[ref]
            background = Background(topic=report["topic"], date=report["date"], summary=note["summary"])
            if not background.allowed():
                raise ValueError("Organism backgrounds must exclude numeric claims and recommendations")
            terms = tuple(term.casefold() for term in note["terms"])
            self.reports[ref] = (background, terms)

    def relevant(self, question: str, tickers: tuple[str, ...]) -> tuple[dict[str, Background], dict[str, str]]:
        query = f"{question} {' '.join(tickers)}".casefold()
        ranked = []
        for ref, (background, terms) in self.reports.items():
            found = tuple(term for term in terms if self.match(term, query))
            if found:
                ranked.append((len(found), ref, background, found))
        references, excerpts = {}, {}
        for _, ref, background, found in sorted(ranked, key=lambda item: (-item[0], item[1]))[:3]:
            references[ref] = background
            documents = sorted(self.corpus[background.topic], key=lambda item: (item[0] == ref, item[1]), reverse=True)
            matches = []
            for _, date, lines in documents:
                candidates = [line[:350] for line in lines
                              if len(line) >= 20 and any(term in line.casefold() for term in found)]
                if candidates:
                    matches.append(f"有機體研究報告集（zyaoceng，{background.topic}，{date}）\n" + "\n".join(candidates[:2]))
                if len(matches) == 2:
                    break
            excerpts[ref] = "\n\n".join(matches)
        return references, excerpts

    @staticmethod
    def match(term: str, query: str) -> bool:
        if term.isascii():
            return re.search(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", query) is not None
        return term in query
