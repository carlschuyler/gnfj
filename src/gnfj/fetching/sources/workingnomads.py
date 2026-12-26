"""Working Nomads remote jobs API: workingnomads.com/api/exposed_jobs/ (no key).

It returns only the newest few dozen jobs, of every kind, with no search or paging, so it
catches more when fetched often. `categories` (e.g. ["Development", "Management"]) keeps
only those; none keeps every job.
"""

import re
from collections.abc import Iterator
from typing import Any

import httpx

from gnfj.models import Listing
from gnfj.text import html_to_text, parse_ts

URL = "https://www.workingnomads.com/api/exposed_jobs/"


def fetch(client: httpx.Client, cfg: dict[str, Any]) -> Iterator[Listing]:
    r = client.get(URL)
    r.raise_for_status()
    yield from parse(r.json(), cfg.get("categories"))


def parse(data: list[dict[str, Any]], categories: list[str] | None = None) -> Iterator[Listing]:
    for j in data:
        if categories and j.get("category_name") not in categories:
            continue
        m = re.search(r"/(\d+)/?$", j["url"])
        yield Listing(
            source="workingnomads",
            external_id=m.group(1) if m else j["url"],
            company=j.get("company_name", ""),
            title=j["title"],
            url=j["url"],
            description=html_to_text(j.get("description")),
            location=j.get("location", ""),
            remote=True,
            posted_at=parse_ts(j.get("pub_date")),
        )
