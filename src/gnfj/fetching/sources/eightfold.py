"""Eightfold career sites (Netflix's, Microsoft's, Qualcomm's, ...) via the JSON API behind
them. No key.

Each site is {url = "https://qualcomm.eightfold.ai", domain = "qualcomm.com",
company = "Qualcomm"}: the careers site's address and the domain Eightfold knows the
company by; optionally `location` (e.g. "United States") and `searches` (search terms; the
default lists every posting), to narrow big boards. Most sites answer Eightfold's newer API
(/api/pcsx); the rest (Netflix's) the older one (/api/apply/v2), used when the newer
doesn't answer. Listings come 10 a page, without descriptions; those need one request per
job, and jobs fetched recently (known) aren't asked for again. Listings are read newest
first with catch-up (gnfj.paging): down to a page of jobs all known, then on from where the
last fetch stopped, `max_jobs` worth of pages a search per fetch; `full` (gnfj fetch --full)
reads from the start regardless, to see jobs taken down and refresh older ones. Sites are
fetched side by side (each is its own host), their jobs yielded as they come. A site that
fails is logged and skipped. Eightfold rate-limits (429s, which the shared transport waits
out and retries), so every site's requests are spaced `delay` seconds apart (default 2;
host_delays).
"""

import contextvars
import json
import logging
import queue
import re
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from gnfj.fetching import progress
from gnfj.fetching.cursors import cursors
from gnfj.fetching.known import known
from gnfj.fetching.paging import Resume
from gnfj.models import Listing
from gnfj.text import html_to_text, parse_ts

log = logging.getLogger(__name__)

PAGE_SIZE = 10  # the APIs return no more, whatever they're asked for
DELAY = 2.0  # seconds between requests to a site; faster gets 429s


def host_delays(cfg: dict[str, Any]) -> dict[str, float]:
    """How far apart to space requests to each site's host (the shared throttle's)."""
    delay = float(cfg.get("delay", DELAY))
    return {host: delay for site in cfg.get("sites", [])
            if (host := urlparse(site["url"]).hostname)}


def fetch(client: httpx.Client, cfg: dict[str, Any]) -> Iterator[Listing]:
    max_jobs = cfg.get("max_jobs", 100)
    full = bool(cfg.get("full"))
    sites = cfg.get("sites", [])
    # Progress: every site's first listing page now; each site announces the rest (its
    # other pages, then its descriptions) as it learns of them
    progress.expect(sum(len(site.get("searches", [""])) for site in sites))
    out: queue.Queue[Any] = queue.Queue()  # listings, a site's end (_DONE), or a failure
    def run(site: dict[str, Any]) -> None:
        try:
            for li in _site(client, site, max_jobs, full):
                out.put(li)
        except httpx.HTTPError as e:
            log.warning("eightfold %s: skipping site: %s", site.get("domain"), e)
        except Exception as e:  # a bug, not the site: fail the source as before
            out.put(e)
        finally:
            out.put(_DONE)
    # Each site in its own thread, with this source's context (its progress and known jobs)
    pool = ThreadPoolExecutor(max(1, len(sites)))
    try:
        for site in sites:
            pool.submit(contextvars.copy_context().run, run, site)
        for _ in sites:
            while (item := out.get()) is not _DONE:
                if isinstance(item, Exception):
                    raise item
                yield item
    finally:  # on Ctrl+C, drop the sites not started (the transport stops the rest)
        pool.shutdown(wait=False, cancel_futures=True)


_DONE = object()


class _Api:
    """One of Eightfold's two APIs: the newer (pcsx) or the older (apply/v2)."""

    def __init__(self, base: str, newer: bool) -> None:
        self.base, self.newer = base, newer

    def page(self, client: httpx.Client, domain: str, query: str, location: str,
             start: int) -> dict[str, Any]:
        """{"count": ..., "positions": [...]}; HTTPError if it doesn't answer one."""
        params = {"domain": domain, "start": start, "query": query, "location": location,
                  "sort_by": "timestamp"}  # newest first (a site may pin a job or two on top)
        if self.newer:
            r = client.get(f"{self.base}/api/pcsx/search", params=params)
        else:
            r = client.get(f"{self.base}/api/apply/v2/jobs", params={**params, "num": PAGE_SIZE})
        r.raise_for_status()
        data = r.json()
        data = data.get("data") if self.newer and isinstance(data, dict) else data
        if not isinstance(data, dict) or "positions" not in data:
            raise httpx.HTTPError(f"no listing from {r.url}")
        return data

    def details(self, client: httpx.Client, domain: str, job_id: str) -> dict[str, Any] | None:
        """One job's details, its description among them; None if it doesn't answer."""
        if self.newer:
            r = client.get(f"{self.base}/api/pcsx/position_details",
                           params={"position_id": job_id, "domain": domain, "hl": "en"})
        else:
            r = client.get(f"{self.base}/api/apply/v2/jobs/{job_id}", params={"domain": domain})
        if r.is_error:
            return None
        data = r.json()
        return (data.get("data") or {}) if self.newer else data


def _site(client: httpx.Client, site: dict[str, Any], max_jobs: int,
          full: bool = False) -> Iterator[Listing]:
    base = site["url"].rstrip("/")
    domain, location = site["domain"], site.get("location", "")
    board = domain.split(".")[0]  # "netflix": the board in its jobs' ids
    searches = site.get("searches", [""])
    api = _Api(base, newer=True)
    try:
        first = api.page(client, domain, searches[0], location, 0)
    except (httpx.HTTPError, ValueError):  # not on the newer API: the older one
        progress.expect(1)  # that try was a request more than announced
        api = _Api(base, newer=False)
        first = api.page(client, domain, searches[0], location, 0)
    positions: dict[str, dict[str, Any]] = {}  # searches overlap
    saved = cursors()
    for i, query in enumerate(searches):
        # Newest first, with catch-up (gnfj.paging): max_jobs' worth of pages a fetch
        key = json.dumps({"domain": domain, "location": location, "query": query},
                         sort_keys=True)
        pages = Resume(saved.get(key), PAGE_SIZE, -(-max_jobs // PAGE_SIZE), full)
        while True:
            if i == 0 and pages.read == 0:
                data = first  # announced with the site
            else:
                if pages.read:  # each search's first page was announced with the site
                    progress.expect(1)
                data = api.page(client, domain, query, location, pages.offset)
            for p in data["positions"]:
                positions.setdefault(str(p["id"]), p)
            new = sum(not known().has_id(f"{board}:{p['id']}") for p in data["positions"])
            ended = (not data["positions"]
                     or pages.offset + PAGE_SIZE >= data.get("count", 0))
            go_on = pages.step(new, ended)
            saved[key] = pages.cursor
            if not go_on:
                break
    new = [p for p in positions.values() if not known().has_id(f"{board}:{p['id']}")]
    progress.expect(len(new))
    for p in new:
        details = api.details(client, domain, str(p["id"]))
        if details is None:
            log.warning("eightfold %s: skipping job %s: no details", board, p["id"])
            continue
        yield parse(board, site.get("company", ""), base, {**p, **details})


def parse(board: str, company: str, base: str, p: dict[str, Any]) -> Listing:
    """A job from either API: the newer's camelCase names, else the older's."""
    places = p.get("locations") or [p.get("location", "")]
    if isinstance(places, str):
        places = [places]
    where = "; ".join(" ".join(x.replace(",", ", ").split()) for x in places if x)
    mode = (p.get("workLocationOption") or p.get("work_location_option") or "").lower()
    header = f"Work location: {mode}\n\n" if mode else ""
    url = p.get("publicUrl") or p.get("canonicalPositionUrl") or p.get("positionUrl") or ""
    return Listing(
        source="eightfold",
        external_id=f"{board}:{p['id']}",
        company=company or board.title(),
        title=p.get("posting_name") or p["name"],
        url=urljoin(base + "/", url),
        description=header + html_to_text(p.get("jobDescription") or p.get("job_description")),
        location=where,
        remote=True if mode == "remote" or re.search(r"\bremote\b", where, re.I) else None,
        posted_at=parse_ts(p.get("postedTs") or p.get("t_create")),
    )
