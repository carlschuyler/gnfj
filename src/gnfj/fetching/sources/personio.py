"""Personio career pages' XML feed (<slug>.jobs.personio.de/xml). No key.

`slugs` entries are subdomains, or {slug = "...", company = "..."} for a display name (the
feed doesn't give one). A company must have turned the feed on; one request a company: the
feed has the descriptions. Jobs are in English where the company wrote them so.
"""

from collections.abc import Iterator
from typing import Any
from xml.etree import ElementTree

import httpx

from gnfj.errors import UserError
from gnfj.fetching import progress
from gnfj.models import Listing
from gnfj.text import html_to_text, parse_ts


def fetch(client: httpx.Client, cfg: dict[str, Any]) -> Iterator[Listing]:
    progress.expect(len(cfg.get("slugs", [])))
    for entry in cfg.get("slugs", []):
        if isinstance(entry, str):
            entry = {"slug": entry}
        slug, company = entry["slug"], entry.get("company", entry["slug"])
        r = client.get(f"https://{slug}.jobs.personio.de/xml", params={"language": "en"})
        if r.status_code == 404:
            raise UserError(f"personio: no job feed at {slug}.jobs.personio.de; check the "
                            "slug (and that the company has the feed on)")
        r.raise_for_status()
        yield from parse(slug, company, r.text)


def parse(slug: str, company: str, xml: str) -> Iterator[Listing]:
    for p in ElementTree.fromstring(xml).iter("position"):
        def text(tag: str, p: ElementTree.Element = p) -> str:
            return (p.findtext(tag) or "").strip()

        parts = [f"{d.findtext('name') or ''}\n{html_to_text(d.findtext('value'))}".strip()
                 for d in p.iter("jobDescription")]
        yield Listing(
            source="personio",
            external_id=f"{slug}:{text('id')}",
            company=text("subcompany") or company,
            title=text("name"),
            url=f"https://{slug}.jobs.personio.de/job/{text('id')}",
            description="\n\n".join(filter(None, parts)),
            location=text("office"),
            remote=None,
            posted_at=parse_ts(text("createdAt") or None),
        )
