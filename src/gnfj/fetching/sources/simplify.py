"""Simplify's New-Grad-Positions list (github.com/SimplifyJobs/New-Grad-Positions): new-grad
and entry-level roles, community-maintained. One JSON file, the data behind the list's
README; no key. Listings have no description, only title, company, places and a few facts.

`max_age_days` (default 60) keeps jobs posted that recently; `categories` (e.g.
["Software", "AI/ML/Data"]) keeps only those; `url` points at another copy of the file.
"""

import time
from collections.abc import Iterator
from typing import Any

import httpx

from gnfj.models import Listing
from gnfj.text import parse_ts

URL = ("https://raw.githubusercontent.com/SimplifyJobs/New-Grad-Positions/dev/"
       ".github/scripts/listings.json")


def fetch(client: httpx.Client, cfg: dict[str, Any]) -> Iterator[Listing]:
    r = client.get(cfg.get("url", URL))
    r.raise_for_status()
    yield from parse(r.json(), cfg.get("max_age_days", 60), cfg.get("categories"))


def parse(data: list[dict[str, Any]], max_age_days: int = 60,
          categories: list[str] | None = None, now: float | None = None
          ) -> Iterator[Listing]:
    cutoff = (now or time.time()) - max_age_days * 86400
    for j in data:
        if not j.get("active") or not j.get("is_visible", True):
            continue
        if (j.get("date_posted") or 0) < cutoff:
            continue
        if categories and j.get("category") not in categories:
            continue
        places = j.get("locations") or []
        facts = [("Category", j.get("category")), ("Degrees", ", ".join(j.get("degrees") or [])),
                 ("Sponsorship", j.get("sponsorship"))]
        yield Listing(
            source="simplify",
            external_id=str(j["id"]),
            company=j.get("company_name", ""),
            title=j["title"],
            url=j["url"],
            # Scoring's level reads "new grad" here when the title says nothing
            description="\n".join(["New grad role (Simplify's New Grad Positions list)."]
                                  + [f"{k}: {v}" for k, v in facts if v]),
            location="; ".join(places),
            remote=any("remote" in p.lower() for p in places) or None,
            posted_at=parse_ts(j.get("date_posted")),
        )
