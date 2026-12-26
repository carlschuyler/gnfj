"""Tech Jobs for Good (techjobsforgood.com): mission-driven tech jobs. No key.

Premium jobs are hidden from logged-out visitors. With $TJFG_SESSIONID set to the
`sessionid` cookie of a logged-in premium account (TJFG gave permission for this), they're
included; an expired session is an error, not a silent fall back to free. Reads the job
list pages (30 jobs each, capped by `max_pages`) for ids and locations, then each job
page's schema.org JobPosting data. That data marks hybrid jobs as remote and omits
cities, so the location comes from the list card.
"""

import json
import os
import re
from collections.abc import Iterator
from html import unescape
from typing import Any

import httpx

from gnfj.errors import UserError
from gnfj.fetching import progress
from gnfj.fetching.known import known
from gnfj.models import Listing
from gnfj.text import html_to_text, parse_ts

BASE = "https://techjobsforgood.com"
JOB_ID = re.compile(r'href="/jobs/(\d+)/')
LOCATION = re.compile(r'<span class="location"[^>]*>(.*?)</span>', re.S)
LD_JSON = re.compile(r'<script type="application/ld\+json">(.*?)</script>', re.S)
UPGRADE = re.compile(r"Upgrade to see ([\d,]+) additional jobs")
SESSION_ENV = "TJFG_SESSIONID"


def fetch(client: httpx.Client, cfg: dict[str, Any]) -> Iterator[Listing]:
    session = os.environ.get(SESSION_ENV)
    headers = {"Cookie": f"sessionid={session}"} if session else {}
    locations: dict[str, str] = {}
    max_pages = cfg.get("max_pages", 10)
    progress.expect(max_pages)
    for page in range(1, max_pages + 1):
        r = client.get(f"{BASE}/jobs/", params={"page": page}, headers=headers)
        if r.status_code == 404:  # past the last page
            progress.skip(max_pages - page)
            break
        r.raise_for_status()
        if session and page == 1 and (hidden := hidden_jobs(r.text)):
            raise UserError(f"{SESSION_ENV} isn't a logged-in premium session ({hidden} jobs "
                            "still hidden). Copy a fresh sessionid cookie; "
                            "see docs/GUIDE.md, Sources.")
        cards = parse_cards(r.text)
        if not cards:
            progress.skip(max_pages - page)
            break
        locations |= cards
    todo = {i: loc for i, loc in locations.items() if not known().has_id(i)}
    progress.expect(len(todo))
    for job_id, location in todo.items():
        r = client.get(f"{BASE}/jobs/{job_id}/", headers=headers)
        r.raise_for_status()
        if li := parse(job_id, location, r.text):
            yield li


def hidden_jobs(page: str) -> int:
    """Premium jobs this page says it's hiding; 0 when logged in as premium."""
    m = UPGRADE.search(page)
    return int(m.group(1).replace(",", "")) if m else 0


def parse_cards(page: str) -> dict[str, str]:
    """Job id -> location text, from a list page."""
    cards = {}
    for card in page.split('class="ui raised fluid card job-card"')[1:]:
        if m := JOB_ID.search(card):
            loc = LOCATION.search(card)
            cards[m.group(1)] = unescape(" ".join(loc.group(1).split())) if loc else ""
    return cards


def parse(job_id: str, location: str, page: str) -> Listing | None:
    for block in LD_JSON.findall(page):
        data = json.loads(block)
        if data.get("@type") == "JobPosting":
            break
    else:
        return None
    header = []
    if kind := data.get("employmentType"):
        header.append(f"Employment type: {kind}")
    pay = (data.get("baseSalary") or {}).get("value") or {}
    if pay.get("minValue"):
        header.append(f"Salary: {pay['minValue']}-{pay.get('maxValue', '')} "
                      f"{data['baseSalary'].get('currency', '')} per {pay.get('unitText', '')}")
    if where := (data.get("applicantLocationRequirements") or {}).get("name"):
        header.append(f"Applicants from: {where}")
    body = html_to_text(data.get("description"))
    return Listing(
        source="techjobsforgood",
        external_id=job_id,
        company=(data.get("hiringOrganization") or {}).get("name", ""),
        title=data.get("title", ""),
        url=f"{BASE}/jobs/{job_id}/",
        description="\n".join(header) + "\n\n" + body if header else body,
        location=location,
        remote=True if re.search(r"\bremote\b", location, re.I) else None,
        posted_at=parse_ts(data.get("datePosted")),
    )
