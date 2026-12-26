"""Workable job boards (apply.workable.com/<account>). No key.

`accounts` entries are account slugs, or {account = "...", company = "..."} for a
display name (the API doesn't return one). The list endpoint has no descriptions, so
each job costs one more request.
"""

from collections.abc import Iterator
from typing import Any

import httpx

from gnfj.fetching import progress
from gnfj.fetching.known import known
from gnfj.models import Listing
from gnfj.text import html_to_text, parse_ts

API = "https://apply.workable.com/api"


def fetch(client: httpx.Client, cfg: dict[str, Any]) -> Iterator[Listing]:
    progress.expect(len(cfg.get("accounts", [])))  # first pages; more as they're found
    for entry in cfg.get("accounts", []):
        if isinstance(entry, str):
            entry = {"account": entry}
        account, company = entry["account"], entry.get("company", entry["account"])
        body: dict[str, Any] = {"query": "", "location": [], "department": [],
                                "worktype": [], "remote": []}
        while True:
            r = client.post(f"{API}/v3/accounts/{account}/jobs", json=body)
            r.raise_for_status()
            data = r.json()
            jobs = [j for j in data.get("results", [])
                    if not known().has_id(f"{account}:{j['shortcode']}")]
            progress.expect(len(jobs) + bool(data.get("nextPage")))
            for job in jobs:
                r = client.get(f"{API}/v2/accounts/{account}/jobs/{job['shortcode']}")
                r.raise_for_status()
                yield parse(account, company, r.json())
            if not data.get("nextPage"):
                break
            body["token"] = data["nextPage"]


def parse(account: str, company: str, job: dict[str, Any]) -> Listing:
    places = job.get("locations") or [job.get("location") or {}]
    location = "; ".join(
        ", ".join(filter(None, (p.get("city"), p.get("region"), p.get("country"))))
        for p in places if not p.get("hidden")
    )
    sections = (job.get("description"), job.get("requirements"), job.get("benefits"))
    return Listing(
        source="workable",
        external_id=f"{account}:{job['shortcode']}",
        company=company,
        title=job["title"],
        url=f"https://apply.workable.com/{account}/j/{job['shortcode']}/",
        description="\n\n".join(html_to_text(s) for s in sections if s),
        location=location,
        remote=job.get("remote"),
        posted_at=parse_ts(job.get("published")),
    )
