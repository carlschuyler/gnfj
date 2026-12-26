"""BambooHR career sites (<slug>.bamboohr.com/careers). No key.

`slugs` entries are subdomains, or {slug = "...", company = "..."} for a display name
(the API doesn't return one). Slugs are first-come, so check the listings belong to the
org you meant. The list endpoint has no descriptions, so each job costs one more request.
"""

from collections.abc import Iterator
from typing import Any

import httpx

from gnfj.errors import UserError
from gnfj.fetching import progress
from gnfj.fetching.known import known
from gnfj.models import Listing
from gnfj.text import html_to_text, parse_ts

# locationType: 0 on-site, 1 remote, 2 hybrid
REMOTE = {"0": False, "1": True, "2": False}


def fetch(client: httpx.Client, cfg: dict[str, Any]) -> Iterator[Listing]:
    progress.expect(len(cfg.get("slugs", [])))
    for entry in cfg.get("slugs", []):
        if isinstance(entry, str):
            entry = {"slug": entry}
        slug, company = entry["slug"], entry.get("company", entry["slug"])
        base = f"https://{slug}.bamboohr.com/careers"
        # An unknown slug redirects to www.bamboohr.com instead of returning 404.
        r = client.get(f"{base}/list", follow_redirects=False)
        if r.is_redirect:
            raise UserError(f"bamboohr: no career site at {base}; check the slug")
        r.raise_for_status()
        jobs = [j for j in r.json().get("result", []) if not known().has_id(f"{slug}:{j['id']}")]
        progress.expect(len(jobs))
        for job in jobs:
            r = client.get(f"{base}/{job['id']}/detail")
            r.raise_for_status()
            yield parse(slug, company, job, r.json()["result"]["jobOpening"])


def parse(slug: str, company: str, job: dict[str, Any], detail: dict[str, Any]) -> Listing:
    loc = job.get("location") or {}
    remote = job.get("isRemote")
    if remote is None:
        remote = REMOTE.get(str(job.get("locationType")))
    return Listing(
        source="bamboohr",
        external_id=f"{slug}:{job['id']}",
        company=company,
        title=job["jobOpeningName"],
        url=detail.get("jobOpeningShareUrl") or f"https://{slug}.bamboohr.com/careers/{job['id']}",
        description=html_to_text(detail.get("description") or ""),
        location=", ".join(filter(None, (loc.get("city"), loc.get("state")))),
        remote=remote,
        posted_at=parse_ts(detail.get("datePosted")),
    )
