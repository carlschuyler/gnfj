"""HN "Ask HN: Who is hiring?" via the Algolia HN API. Uses the latest monthly thread."""

import re
from collections.abc import Iterator
from typing import Any

import httpx

from gnfj.fetching import progress
from gnfj.models import Listing
from gnfj.text import html_to_text, parse_ts

ALGOLIA = "https://hn.algolia.com/api/v1"


def fetch(client: httpx.Client, cfg: dict[str, Any]) -> Iterator[Listing]:
    if not cfg.get("enabled", True):
        return
    progress.expect(2)  # the latest thread, then its comments
    r = client.get(f"{ALGOLIA}/search_by_date",
                   params={"tags": "story,author_whoishiring", "hitsPerPage": 10})
    r.raise_for_status()
    thread = next(h for h in r.json()["hits"] if "who is hiring" in h["title"].lower())
    r = client.get(f"{ALGOLIA}/items/{thread['objectID']}")
    r.raise_for_status()
    yield from parse(r.json())


def parse(thread: dict[str, Any]) -> Iterator[Listing]:
    for c in thread.get("children", []):
        text = html_to_text(c.get("text"))
        if not text:
            continue  # deleted/dead comments
        first_line = text.splitlines()[0]
        # Convention: "Company | Role | Location | REMOTE | ..." (not always followed)
        parts = [p.strip() for p in first_line.split("|")]
        company = parts[0][:100]
        title = parts[1][:200] if len(parts) > 1 else first_line[:200]
        location = parts[2][:200] if len(parts) > 2 else ""
        yield Listing(
            source="hn",
            external_id=str(c["id"]),
            company=company,
            title=title,
            url=f"https://news.ycombinator.com/item?id={c['id']}",
            description=text,
            location=location,
            remote=bool(re.search(r"\bremote\b", first_line, re.I)) or None,
            posted_at=parse_ts(c.get("created_at")),
        )
