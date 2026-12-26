"""Dover careers pages (app.dover.com/jobs/<slug>). No key.

`slugs` entries are careers-page slugs. Dover doesn't document these endpoints: they're
what its careers pages call. The slug is looked up for the company's id and name, then its
jobs are listed (no descriptions), so each job costs one more request.
"""

from collections.abc import Iterator
from typing import Any

import httpx

from gnfj.errors import UserError
from gnfj.fetching import progress
from gnfj.fetching.known import known
from gnfj.models import Listing
from gnfj.text import html_to_text, parse_ts

API = "https://app.dover.com/api/v1"
PAGE = 300
REMOTE = {"REMOTE": True, "HYBRID": False, "ONSITE": False}


def fetch(client: httpx.Client, cfg: dict[str, Any]) -> Iterator[Listing]:
    progress.expect(2 * len(cfg.get("slugs", [])))  # lookups and first pages
    for slug in cfg.get("slugs", []):
        r = client.get(f"{API}/careers-page-slug/{slug}")
        if r.status_code == 404:
            raise UserError(f"dover: no careers page at app.dover.com/jobs/{slug}; check the slug")
        r.raise_for_status()
        page = r.json()
        url = f"{API}/careers-page/{page['id']}/jobs?limit={PAGE}&offset=0"
        while url:
            r = client.get(url)
            r.raise_for_status()
            data = r.json()
            url = data.get("next")
            jobs = [j for j in data.get("results") or []
                    if j.get("is_published") and not j.get("is_sample")
                    and not known().has_id(f"{slug}:{j['id']}")]
            progress.expect(len(jobs) + bool(url))
            for job in jobs:
                r = client.get(f"{API}/inbound/application-portal-job/{job['id']}")
                r.raise_for_status()
                detail = r.json()
                if detail.get("active", True) and not detail.get("is_private"):
                    yield parse(slug, page.get("name") or slug, detail)


def parse(slug: str, company: str, job: dict[str, Any]) -> Listing:
    names = ((loc.get("location_option") or {}).get("display_name") or loc.get("name") or ""
             for loc in job.get("locations") or [])
    places = "; ".join(n for n in dict.fromkeys(names) if n)
    mode = job.get("workplace_type") or ""
    parts = [html_to_text(job.get("user_provided_description"))]
    pay = job.get("compensation") or {}
    if pay.get("open_to_sharing_comp") and (pay.get("lower_bound") or pay.get("upper_bound")):
        bounds = "-".join(f"{b:,.0f}" for b in (pay.get("lower_bound"), pay.get("upper_bound"))
                          if b)
        parts.insert(0, f"Pay: {bounds} {pay.get('currency_code') or ''}".strip())
    if mode:
        parts.insert(0, f"Workplace: {mode.lower()}")
    return Listing(
        source="dover",
        external_id=f"{slug}:{job['id']}",
        company=job.get("client_name") or company,
        title=job["title"],
        url=f"https://app.dover.com/apply/{slug}/{job['id']}",
        description="\n\n".join(p for p in parts if p),
        location=places,
        remote=REMOTE.get(mode),
        posted_at=parse_ts(job.get("created")),
    )
