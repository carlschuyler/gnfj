"""Himalayas remote-jobs search API. No key.

Each search is a dict of query params, e.g. {q = "linguist"}; `params` apply to every
search, e.g. {country = "US"} keeps jobs open to US residents. Searches ask for the newest
first (sort=recent) and page 20 at a time with catch-up (gnfj.paging): down to jobs already
known, then on from where the last fetch stopped, `max_pages` pages a search per fetch. The
last page is the first with no jobs (the API's totalCount can be a day old).
"""

import json
import time
from collections.abc import Iterator
from typing import Any

import httpx

from gnfj.fetching import progress
from gnfj.fetching.cursors import cursors
from gnfj.fetching.known import known
from gnfj.fetching.paging import Resume
from gnfj.models import Listing
from gnfj.text import html_to_text, parse_ts

URL = "https://himalayas.app/jobs/api/search"
BACKOFF = (5, 15, 30)  # seconds; the API rate-limits bursts with bare 429s


PAGE_SIZE = 20  # what the search returns a page


def fetch(client: httpx.Client, cfg: dict[str, Any]) -> Iterator[Listing]:
    seen: set[str] = set()  # searches overlap
    max_pages = cfg.get("max_pages", 5)
    saved = cursors()
    for search in cfg.get("searches", []):
        params = {**cfg.get("params", {}), **search, "sort": "recent"}
        key = json.dumps(params, sort_keys=True)
        pages = Resume(saved.get(key), PAGE_SIZE, max_pages, bool(cfg.get("full")),
                       aligned=True)
        while True:
            progress.expect(1)
            data = _get(client, {**params, "page": pages.page})
            listings = list(parse(data))
            new = sum(not known().has_id(li.external_id) for li in listings)
            for li in listings:
                if li.external_id not in seen:
                    seen.add(li.external_id)
                    yield li
            go_on = pages.step(new, ended=not listings)
            saved[key] = pages.cursor
            if not go_on:
                break
            time.sleep(1)


def _get(client: httpx.Client, params: dict[str, Any]) -> dict[str, Any]:
    for wait in (*BACKOFF, None):
        r = client.get(URL, params=params)
        if r.status_code != 429 or wait is None:
            r.raise_for_status()
            return r.json()
        retry_after = r.headers.get("Retry-After", "")
        time.sleep(float(retry_after) if retry_after.isdigit() else wait)
    raise AssertionError("unreachable")


def parse(data: dict[str, Any]) -> Iterator[Listing]:
    for j in data.get("jobs", []):
        where = ", ".join(j.get("locationRestrictions") or []) or "Worldwide"
        header = [f"Employment type: {j.get('employmentType') or 'unspecified'}",
                  f"Open to: {where}"]
        if j.get("minSalary"):
            header.append(f"Salary: {j['minSalary']}-{j.get('maxSalary') or ''} "
                          f"{j.get('currency', '')} {j.get('salaryPeriod', '')}".rstrip())
        yield Listing(
            source="himalayas",
            external_id=j["guid"],
            company=j.get("companyName", ""),
            title=j["title"],
            url=j.get("applicationLink") or j["guid"],
            description="\n".join(header) + "\n\n" + html_to_text(j.get("description")),
            location=f"Remote ({where})",
            remote=True,
            posted_at=parse_ts(j.get("pubDate")),
        )
