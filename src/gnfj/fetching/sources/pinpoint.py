"""Pinpoint job boards' JSON feed (<slug>.pinpointhq.com/postings.json). No key.

`slugs` entries are subdomains, or {slug = "...", company = "..."} for a display name (the
feed doesn't give one). One request a company: the feed has the descriptions. It gives no
posting date, only a closing one.
"""

from collections.abc import Iterator
from typing import Any

import httpx

from gnfj.errors import UserError
from gnfj.fetching import progress
from gnfj.models import Listing
from gnfj.text import html_to_text

# Abandoned demo boards answer with canned postings, all carrying this video
DEMO = "youtube.com/embed/https://www.youtube.com/embed/pFxm6fszrpw"
SECTIONS = ("description", "key_responsibilities", "skills_knowledge_expertise", "benefits")


def fetch(client: httpx.Client, cfg: dict[str, Any]) -> Iterator[Listing]:
    progress.expect(len(cfg.get("slugs", [])))
    for entry in cfg.get("slugs", []):
        if isinstance(entry, str):
            entry = {"slug": entry}
        slug, company = entry["slug"], entry.get("company", entry["slug"])
        r = client.get(f"https://{slug}.pinpointhq.com/postings.json")
        if r.status_code == 404:
            raise UserError(f"pinpoint: no job board at {slug}.pinpointhq.com; check the slug")
        r.raise_for_status()
        yield from parse(slug, company, r.json())


def parse(slug: str, company: str, data: dict[str, Any]) -> Iterator[Listing]:
    for p in data.get("data") or []:
        if DEMO in (p.get("description") or ""):
            continue
        parts = []
        for key in SECTIONS:
            if text := html_to_text(p.get(key)):
                header = p.get(f"{key}_header") if key != "description" else ""
                parts.append(f"{header}\n{text}" if header else text)
        mode = (p.get("workplace_type") or "").lower()
        if mode:
            parts.insert(0, f"Workplace: {p.get('workplace_type_text') or mode}")
        if p.get("compensation_visible") and p.get("compensation"):
            parts.insert(0, f"Pay: {p['compensation']}")
        loc = p.get("location") or {}
        yield Listing(
            source="pinpoint",
            external_id=f"{slug}:{p['id']}",
            company=company,
            title=p["title"],
            url=p.get("url") or f"https://{slug}.pinpointhq.com{p.get('path', '')}",
            description="\n\n".join(parts),
            location=loc.get("name") or ", ".join(filter(None, (loc.get("city"),
                                                                loc.get("province")))),
            remote=("remote" in mode) if mode else None,
            posted_at=None,
        )
