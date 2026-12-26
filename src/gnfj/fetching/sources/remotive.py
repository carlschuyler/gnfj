"""Remotive remote-jobs API: remotive.com/api/remote-jobs (no key; please don't hammer it)."""

from collections.abc import Iterator
from typing import Any

import httpx

from gnfj.fetching import progress
from gnfj.models import Listing
from gnfj.text import html_to_text, parse_ts


def fetch(client: httpx.Client, cfg: dict[str, Any]) -> Iterator[Listing]:
    progress.expect(len(cfg.get("searches", [])))
    for search in cfg.get("searches", []):
        r = client.get("https://remotive.com/api/remote-jobs", params={"search": search})
        r.raise_for_status()
        yield from parse(r.json())


def parse(data: dict[str, Any]) -> Iterator[Listing]:
    for j in data.get("jobs", []):
        description = html_to_text(j.get("description"))
        if j.get("salary"):
            description = f"Salary: {j['salary']}\n\n{description}"
        yield Listing(
            source="remotive",
            external_id=str(j["id"]),
            company=j.get("company_name", ""),
            title=j["title"],
            url=j["url"],
            description=description,
            location=j.get("candidate_required_location", ""),
            remote=True,
            posted_at=parse_ts(j.get("publication_date")),
        )
