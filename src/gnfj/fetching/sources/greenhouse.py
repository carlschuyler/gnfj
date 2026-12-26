"""Greenhouse public job board API: boards-api.greenhouse.io/v1/boards/<slug>/jobs"""

from collections.abc import Iterator
from typing import Any

import httpx

from gnfj.fetching import progress
from gnfj.models import Listing
from gnfj.text import html_to_text, parse_ts


def fetch(client: httpx.Client, cfg: dict[str, Any]) -> Iterator[Listing]:
    progress.expect(len(cfg.get("boards", [])))
    for board in cfg.get("boards", []):
        r = client.get(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs",
                       params={"content": "true"})
        r.raise_for_status()
        yield from parse(board, r.json())


def parse(board: str, data: dict[str, Any]) -> Iterator[Listing]:
    for j in data.get("jobs", []):
        location = (j.get("location") or {}).get("name", "")
        yield Listing(
            source="greenhouse",
            external_id=f"{board}:{j['id']}",
            company=j.get("company_name") or board,
            title=j["title"],
            url=j["absolute_url"],
            description=html_to_text(j.get("content")),
            location=location,
            remote="remote" in location.lower() or None,
            posted_at=parse_ts(j.get("first_published") or j.get("updated_at")),
        )
