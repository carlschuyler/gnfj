"""Adzuna search API. Needs ADZUNA_APP_ID / ADZUNA_APP_KEY (developer.adzuna.com).

Each search reads pages of 50 (Adzuna's most), newest first, in two phases:
- top: from page 1 down to a page of jobs already known (or all of it with `full`);
- bottom: on past where the last fetch stopped (its cursor, gnfj.cursors), so a fetch cut
  short (by Ctrl+C or the request budget) is carried on next time. New jobs push the old
  down a page per 50; the jump allows for that, and re-reads a page in case some expired.
A search ends at a short page (its cursor then says so) or `max_pages`. `max_days_old`
keeps them to recent jobs. Every search runs in each of `countries` (its own cursor in
each). Searches take turns, a page each (round robin), so
`max_requests`, the cap on a fetch's requests, cuts them all at about the same depth.
Plans limit searches a month (each page is one), so every request is counted (see
DB.add_requests); `monthly_requests` is the plan's limit, for display.
`what`/`title_only` match all their words, `what_or` any; `what`/`what_or` also match
descriptions, so broad words there flood the newest jobs with noise. Categories are too
coarse. Adzuna descriptions are truncated snippets; the full text lives behind redirect_url.
"""

import json
import logging
import os
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import httpx

from gnfj.fetching import progress
from gnfj.fetching.cursors import cursors
from gnfj.fetching.hits import record
from gnfj.fetching.known import known
from gnfj.models import Listing
from gnfj.text import html_to_text, parse_ts

log = logging.getLogger(__name__)

PAGE_SIZE = 50  # Adzuna returns at most 50 however many are asked for


def searches(cfg: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Each (country, search params) to run: every search in every one of `countries`
    (default: `country`, else us), or in its own `countries` (e.g. Spanish words, Mexico
    only)."""
    countries = cfg.get("countries") or [cfg.get("country", "us")]
    out = []
    for c in countries:  # by country, then search, as configured
        for search in cfg.get("searches", []):
            if c in search.get("countries", countries):
                out.append((c, {k: v for k, v in search.items() if k != "countries"}))
    return out


def search_key(country: str, params: dict[str, Any]) -> str:
    """A search's key in its cursors: its params, with the country unless it's us (whose
    keys came first, before there were others)."""
    return json.dumps(params if country == "us" else {**params, "country": country},
                      sort_keys=True)


class _Search:
    """One search's paging: its next page, its phase, and its cursor (the last page of the
    stretch read from page 1 down, or "end" when that reached the last page), with stats
    for the Adzuna page: totals over all fetches, and the last fetch's."""

    def __init__(self, country: str, params: dict[str, Any], saved: dict[str, Any] | None,
                 now: str) -> None:
        saved = saved or {}
        self.country, self.params, self.saved = country, params, saved.get("cursor", {})
        self.key = search_key(country, params)
        self.page, self.top, self.new = 1, True, 0
        self.cursor: dict[str, Any] = self.saved
        self.stats = {"pages": 0, "jobs": 0, "new": 0, "days": {}, **saved.get("stats", {})}
        self.stats.setdefault("days", {})
        self.today = now[:10]  # UTC
        self.stats["last"] = {"at": now, "pages": [], "results": [], "jobs": 0, "new": 0,
                              "newest": None, "oldest": None, "matching": None}

    def read(self, results: list[dict[str, Any]], count: int | None, new: int) -> None:
        """Count a page read for the stats: its jobs (`results` per request, in the order
        of `pages`), how many were new, their dates."""
        last = self.stats["last"]
        last["pages"].append(self.page)
        last["results"].append(len(results))
        dates = [d for j in results if (d := j.get("created"))]
        for stats in (self.stats, last):
            stats["jobs"] += len(results)
            stats["new"] += new
            if dates:
                stats["newest"] = max(filter(None, [stats.get("newest"), *dates]))
                stats["oldest"] = min(filter(None, [stats.get("oldest"), *dates]))
        self.stats["pages"] += 1
        last["matching"] = count
        # per UTC day: [requests, results, new], so any period's results per request add up
        day = self.stats["days"].setdefault(self.today, [0, 0, 0])
        day[0], day[1], day[2] = day[0] + 1, day[1] + len(results), day[2] + new

    def saved_value(self) -> dict[str, Any]:
        """A copy: the caller saves it (with each batch) from another thread while this
        search goes on changing its own."""
        return json.loads(json.dumps({"cursor": self.cursor, "stats": self.stats}))

    def step(self, results: int, new: int, full: bool, max_pages: int) -> bool:
        """After reading self.page (`results` jobs, `new` of them unknown): go on?"""
        page = self.page
        if results < PAGE_SIZE:
            self.cursor = {"end": True}
            return False
        self.cursor = {"page": page}
        if page >= max_pages:
            return False
        self.page = page + 1
        if self.top and not full and new == 0:  # caught up with what's known
            self.top = False
            if self.saved.get("end"):
                self.cursor = self.saved
                return False
            if "page" in self.saved:  # jump past it, pushed down by the new jobs
                self.page = max(page + 1, self.saved["page"] + self.new // PAGE_SIZE)
                self.cursor = {"page": self.page - 1}
        self.new += new
        return True


def fetch(client: httpx.Client, cfg: dict[str, Any]) -> Iterator[Listing]:
    app_id, app_key = os.environ.get("ADZUNA_APP_ID"), os.environ.get("ADZUNA_APP_KEY")
    if not (app_id and app_key):
        raise RuntimeError("ADZUNA_APP_ID / ADZUNA_APP_KEY not set")
    max_pages = cfg.get("max_pages", 30)
    full = bool(cfg.get("full"))
    budget = cfg.get("max_requests")
    since = {"max_days_old": cfg["max_days_old"]} if cfg.get("max_days_old") else {}
    saved = cursors()
    now = datetime.now(UTC).isoformat(timespec="seconds")
    searching = [_Search(c, params, saved.get(search_key(c, params)), now)
                 for c, params in searches(cfg)]
    made = 0
    newest, older = 0, 0  # jobs read from the top, and catching up below the last stop
    while searching:
        for search in list(searching):
            if budget is not None and made >= budget:
                log.warning("adzuna: stopped at max_requests (%d)", budget)
                return
            made += 1
            progress.expect(1)
            r = client.get(
                f"https://api.adzuna.com/v1/api/jobs/{search.country}/search/{search.page}",
                params={"app_id": app_id, "app_key": app_key, "results_per_page": PAGE_SIZE,
                        "sort_by": "date", "content-type": "application/json", **since,
                        **search.params},
            )
            r.raise_for_status()
            data = r.json()
            listings = list(parse(data))
            new = sum(not known().has_id(li.external_id) for li in listings)
            search.read(data.get("results", []), data.get("count"), new)
            if search.top and (new or full):  # a page of known ones ends the top
                newest += len(listings)
            else:
                older += len(listings)
            progress.note(f"{newest:,} new, {older:,} catch-up")
            for li in listings:
                record(li.external_id, search.key, search.country)
            yield from listings
            if not search.step(len(data.get("results", [])), new, full, max_pages):
                searching.remove(search)
            saved[search.key] = search.saved_value()


def parse(data: dict[str, Any]) -> Iterator[Listing]:
    for j in data.get("results", []):
        salary = ""
        if j.get("salary_min"):
            salary = f"Salary: {j['salary_min']:.0f}-{j.get('salary_max', 0):.0f}\n\n"
        yield Listing(
            source="adzuna",
            external_id=str(j["id"]),
            company=(j.get("company") or {}).get("display_name", ""),
            title=html_to_text(j["title"]),
            url=j["redirect_url"],
            description=salary + html_to_text(j.get("description")),
            location=(j.get("location") or {}).get("display_name", ""),
            posted_at=parse_ts(j.get("created")),
        )
