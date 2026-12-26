"""Discover job boards not in the config: `gnfj discover`.

Jobs from other sources (aggregators, HN) often link to the employer's own board, on an
ATS gnfj reads (find.KEYS: Greenhouse, Workday, Lever, Ashby and others), in their URL or
description; so do My Jobs entries. Each such board not in config.toml is a candidate,
ranked by the user's My Jobs, then by the best fit among its jobs, then by how many there
are. Read from the database only: nothing is fetched until a candidate is picked to add.
"""

from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from gnfj import find
from gnfj.db import DB

# Hosts whose URLs find.ats_refs reads; a job mentioning none of them can't link a board
HOSTS = ("greenhouse.io", "lever.co", "ashbyhq.com", "workable.com", "bamboohr.com",
         "myworkdayjobs.com", "smartrecruiters.com", "recruitee.com", "personio.de",
         "personio.com", "teamtailor.com", "pinpointhq.com", "dover.com")


@dataclass
class Candidate:
    source: str
    slug: str
    jobs: int = 0
    best: int | None = None  # the user's best fit among its jobs
    mine: list[str] = field(default_factory=list)  # My Jobs entries linking it
    via: Counter[str] = field(default_factory=Counter)  # the jobs' sources
    companies: Counter[str] = field(default_factory=Counter)
    titles: list[tuple[int | None, str]] = field(default_factory=list)

    @property
    def company(self) -> str:
        """The name its jobs give the company most often, else its My Jobs entry's
        (named Company - Role)."""
        if self.companies:
            return self.companies.most_common(1)[0][0]
        return self.mine[0].split(" - ", 1)[0] if self.mine else ""

    def board(self) -> find.Board:
        return find.Board(self.source, self.slug)


def candidates(db: DB, user: str, sources: dict[str, dict[str, Any]]) -> list[Candidate]:
    found: dict[tuple[str, str], Candidate] = {}

    def at(source: str, slug: str) -> Candidate | None:
        c = found.get((source, slug)) or Candidate(source, slug)
        if find.configured(sources, c.board()):
            return None
        return found.setdefault((source, slug), c)

    for j in db.linking(HOSTS, find.KEYS, user):
        for ref in find.ats_refs(f"{j['url']}\n{j['description']}"):
            if c := at(*ref):
                c.jobs += 1
                c.via[j["source"]] += 1
                if j["company"]:
                    c.companies[j["company"]] += 1
                c.titles.append((j["score"], j["title"]))
                if j["score"] is not None and (c.best is None or j["score"] > c.best):
                    c.best = j["score"]
    for a in db.application_links(user):
        for ref in find.ats_refs(a["url"]):
            if (c := at(*ref)) and a["name"] not in c.mine:
                c.mine.append(a["name"])
    for c in found.values():
        c.titles.sort(key=lambda st: -1 if st[0] is None else st[0], reverse=True)
    return sorted(found.values(), key=lambda c: (
        not c.mine, -(c.best if c.best is not None else -1), -c.jobs, c.source, c.slug))


def show(cands: list[Candidate]) -> None:
    for i, c in enumerate(cands, 1):
        name = f" ({c.company})" if c.company else ""
        facts = []
        if c.jobs:
            via = ", ".join(s for s, _ in c.via.most_common())
            facts.append(f"{c.jobs} {'job' if c.jobs == 1 else 'jobs'} via {via}")
        if c.best is not None:
            facts.append(f"best fit {c.best}")
        if c.mine:
            facts.append(f"My Jobs: {', '.join(c.mine)}")
        print(f"{i}. {c.source} {c.slug}{name}: {'; '.join(facts)}")
        for score, title in c.titles[:3]:
            print(f"     {'' if score is None else score:>3} {title}")
