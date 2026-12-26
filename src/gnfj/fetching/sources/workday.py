"""Workday career sites via the JSON API behind them (`/wday/cxs/...`). No key.

Each site is {url = "https://<tenant>.<wdN>.myworkdayjobs.com/<site>", company = "..."},
optionally with `searches` (search terms; the default lists every posting) for big
boards. Descriptions need one request per job (only for jobs not known), and sites are
fetched side by side, details a few at a time per site. A site that fails is logged and
skipped. Without search words the list is newest first, read with catch-up (gnfj.paging):
down to jobs already known, then on from where the last fetch stopped, `max_jobs` a fetch.
Search results come by relevance, not age, so a search reads all its matches, up to
`max_search_jobs` (default 2000), every fetch: only the listing pages, for jobs known.
"""

import json
import logging
import re
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from itertools import zip_longest
from typing import Any

import httpx

from gnfj.fetching import progress
from gnfj.fetching.cursors import cursors
from gnfj.fetching.known import Known, known
from gnfj.fetching.paging import Resume
from gnfj.models import Listing
from gnfj.text import html_to_text, parse_ts

log = logging.getLogger(__name__)

PAGE_SIZE = 20  # Workday rejects larger pages
PARALLEL = 6  # detail requests in flight per site
MAX_THREADS = 32
RETRIES = 2
SITE_URL = re.compile(r"https://([\w-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([\w-]+)")


def fetch(client: httpx.Client, cfg: dict[str, Any]) -> Iterator[Listing]:
    sites = [_site(site) for site in cfg.get("sites", [])]  # bad URLs fail before any request
    max_jobs = cfg.get("max_jobs", 100)
    # The listing runs in the pool's threads, which don't see this source's context
    expect, saved, k = progress.bound(), cursors(), known()
    limits = (max_jobs, cfg.get("max_search_jobs", 2000), bool(cfg.get("full")))
    expect(sum(len(site[-1]) for site in sites))  # first pages; the rest once known
    # Each site is its own host, throttled separately, so sites run side by side.
    pool = ThreadPoolExecutor(min(MAX_THREADS, PARALLEL * max(1, len(sites))))
    try:
        # Every site's list first, so the detail requests (the slow part) can be counted up
        # front. Interleaved by site so the threads keep every host busy.
        listed = pool.map(lambda site: _list(client, *site, limits, expect, saved, k), sites)
        # The list has no job ids, so known jobs are matched by their URL.
        jobs = [job for jobs in zip_longest(*listed) for job in jobs
                if job and not known().has_url(job[3])]
        progress.expect(len(jobs))
        for (tenant, company, *_), data in pool.map(
                lambda job: (job, _detail(client, job[2])), jobs):
            if data:
                yield parse(tenant, company, data)
    finally:  # on Ctrl+C, drop queued requests instead of running them all first
        pool.shutdown(cancel_futures=True)


def _site(site: dict[str, Any]) -> tuple[str, str, str, str, list[str]]:
    m = SITE_URL.match(site["url"])
    if not m:
        raise ValueError(f"not a Workday career site URL: {site['url']}")
    tenant, wd, name = m.groups()
    host = f"https://{tenant}.{wd}.myworkdayjobs.com"
    return (tenant, site.get("company", ""), f"{host}/wday/cxs/{tenant}/{name}", f"{host}/{name}",
            site.get("searches", [""]))


def _list(client: httpx.Client, tenant: str, company: str, api: str, site_url: str,
          searches: list[str], limits: tuple[int, int, bool], expect: Callable[[int], None],
          saved: dict[str, Any], k: Known) -> list[tuple[str, str, str, str]]:
    """(tenant, company, detail API URL, job page URL) per posting; none if the site's
    listing fails. The job page URL is the detail's externalUrl."""
    max_jobs, max_search_jobs, full = limits
    try:
        paths = list(dict.fromkeys(  # searches overlap
            p for text in searches for p in (
                _postings(client, api, text, max_search_jobs, expect) if text else
                _newest(client, api, site_url, max_jobs, full, expect, saved, k))))
    except httpx.HTTPError as e:
        log.warning("workday %s: listing failed, skipping site: %s", tenant, e)
        return []
    return [(tenant, company, api + p, site_url + p) for p in paths]


def _detail(client: httpx.Client, url: str) -> dict[str, Any] | None:
    for attempt in range(RETRIES + 1):
        try:
            r = client.get(url)
            r.raise_for_status()
            return r.json()
        except httpx.HTTPError as e:
            if attempt == RETRIES:
                log.warning("workday: skipping %s: %s", url, e)
    return None


def _newest(client: httpx.Client, api: str, site_url: str, max_jobs: int, full: bool,
            expect: Callable[[int], None], saved: dict[str, Any], k: Known) -> Iterator[str]:
    """Every posting's path, newest first, with catch-up: `max_jobs` a fetch."""
    key = json.dumps({"site": api}, sort_keys=True)
    pages = Resume(saved.get(key), PAGE_SIZE, -(-max_jobs // PAGE_SIZE), full)
    total = None
    while True:
        if pages.read:  # the first page was announced with the site
            expect(1)
        r = client.post(f"{api}/jobs", json={"appliedFacets": {}, "limit": PAGE_SIZE,
                                             "offset": pages.offset, "searchText": ""})
        r.raise_for_status()
        data = r.json()
        if total is None:  # only the first page reports it
            total = data.get("total", 0)
        postings = data.get("jobPostings", [])
        # One without its path can't be fetched: left out (the page still counts)
        paths = [p["externalPath"] for p in postings if p.get("externalPath")]
        yield from paths
        new = sum(not k.has_url(site_url + p) for p in paths)
        go_on = pages.step(new, ended=not postings or pages.offset + PAGE_SIZE >= total)
        saved[key] = pages.cursor
        if not go_on:
            break


def _postings(client: httpx.Client, api: str, text: str, limit: int,
              expect: Callable[[int], None]) -> Iterator[str]:
    total = None
    offsets = range(0, limit, PAGE_SIZE)
    for offset in offsets:
        r = client.post(f"{api}/jobs", json={"appliedFacets": {}, "limit": PAGE_SIZE,
                                             "offset": offset, "searchText": text})
        r.raise_for_status()
        data = r.json()
        if total is None:  # only the first page reports it
            total = data.get("total", 0)
            expect(min(len(offsets), max(1, -(-total // PAGE_SIZE))) - 1)  # pages after this
        # A posting without its path can't be fetched: left out, not the whole fetch failed
        yield from (p["externalPath"] for p in data.get("jobPostings", [])
                    if p.get("externalPath"))
        if offset + PAGE_SIZE >= total:
            break


def parse(tenant: str, company: str, data: dict[str, Any]) -> Listing:
    info = data["jobPostingInfo"]
    location = info.get("location", "")
    header = f"Time type: {info['timeType']}\n\n" if info.get("timeType") else ""
    return Listing(
        source="workday",
        external_id=f"{tenant}:{info.get('jobReqId') or info['id']}",
        company=company or (data.get("hiringOrganization") or {}).get("name", tenant),
        title=info["title"],
        url=info["externalUrl"],
        description=header + html_to_text(info.get("jobDescription")),
        location=location,
        remote=True if re.search(r"\bremote\b", location, re.I) else None,
        posted_at=parse_ts(info.get("startDate")),
    )
