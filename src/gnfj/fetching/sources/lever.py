"""Lever public postings API: api.lever.co/v0/postings/<slug>"""

from collections.abc import Iterator
from typing import Any

import httpx

from gnfj.fetching import progress
from gnfj.models import Listing
from gnfj.text import parse_ts


def fetch(client: httpx.Client, cfg: dict[str, Any]) -> Iterator[Listing]:
    progress.expect(len(cfg.get("companies", [])))
    for company in cfg.get("companies", []):
        r = client.get(f"https://api.lever.co/v0/postings/{company}", params={"mode": "json"})
        r.raise_for_status()
        yield from parse(company, r.json())


def parse(company: str, data: list[dict[str, Any]]) -> Iterator[Listing]:
    for p in data:
        cats = p.get("categories") or {}
        workplace = (p.get("workplaceType") or "").replace("unspecified", "")
        description = p.get("descriptionPlain") or ""
        if workplace:
            description = f"Workplace: {workplace}\n\n{description}"
        for section in p.get("lists") or []:
            items = section.get("content", "")
            description += f"\n\n{section.get('text', '')}\n{items}"
        yield Listing(
            source="lever",
            external_id=f"{company}:{p['id']}",
            company=company,
            title=p["text"],
            url=p["hostedUrl"],
            description=description.strip(),
            location=cats.get("location", ""),
            remote=(workplace == "remote") if workplace else None,
            posted_at=parse_ts(p.get("createdAt")),
        )
