"""Recruitee careers sites (<company>.recruitee.com). No key.

`companies` entries are subdomains. One request a company: the list has the descriptions.
"""

from collections.abc import Iterator
from typing import Any

import httpx

from gnfj.errors import UserError
from gnfj.fetching import progress
from gnfj.models import Listing
from gnfj.text import html_to_text, parse_ts


def fetch(client: httpx.Client, cfg: dict[str, Any]) -> Iterator[Listing]:
    progress.expect(len(cfg.get("companies", [])))
    for company in cfg.get("companies", []):
        r = client.get(f"https://{company}.recruitee.com/api/offers/")
        if r.status_code == 404:
            raise UserError(f"recruitee: no careers site at {company}.recruitee.com; "
                            "check the subdomain")
        r.raise_for_status()
        yield from parse(company, r.json())


def parse(company: str, data: dict[str, Any]) -> Iterator[Listing]:
    for o in data.get("offers") or []:
        places = "; ".join(
            ", ".join(filter(None, (p.get("city"), p.get("state"), p.get("country"))))
            for p in o.get("locations") or [])
        modes = [m for m in ("remote", "hybrid", "on_site") if o.get(m)]
        description = "\n\n".join(html_to_text(o.get(k)) for k in ("description", "requirements")
                                  if o.get(k))
        if modes:
            description = f"Workplace: {', '.join(modes).replace('_', '-')}\n\n{description}"
        yield Listing(
            source="recruitee",
            external_id=f"{company}:{o['id']}",
            company=o.get("company_name") or company,
            title=o["title"],
            url=o.get("careers_url") or f"https://{company}.recruitee.com/o/{o.get('slug', '')}",
            description=description.strip(),
            location=places,
            remote=modes == ["remote"] if modes else None,  # remote only, not "or on site"
            posted_at=_ts(o.get("published_at") or o.get("created_at")),
        )


def _ts(v: str | None):
    """Its dates are like "2026-09-26 10:46:21 UTC"."""
    return parse_ts(v.replace(" UTC", "+00:00") if v else v)
