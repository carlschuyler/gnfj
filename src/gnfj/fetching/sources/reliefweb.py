"""ReliefWeb (UN OCHA) humanitarian, development and IR jobs: api.reliefweb.int/v2/jobs.

Needs an approved appname in $RELIEFWEB_APPNAME. `searches` are full-text queries (the
default lists the latest jobs); `filter` is passed through as a ReliefWeb API filter, e.g.
{ field = "career_categories.name", value = ["Information Management"] }. Bodies come
with the list, so `max_jobs` per search costs max_jobs / 1000 requests. Latest first, with
catch-up (gnfj.paging): down to jobs already known, then on from where the last fetch
stopped, `max_jobs` a search per fetch.
"""

import json
import os
from collections.abc import Iterator
from typing import Any

import httpx

from gnfj.errors import UserError
from gnfj.fetching import progress
from gnfj.fetching.cursors import cursors
from gnfj.fetching.known import known
from gnfj.fetching.paging import Resume
from gnfj.models import Listing
from gnfj.text import html_to_text, parse_ts

API = "https://api.reliefweb.int/v2/jobs"
PAGE_SIZE = 1000  # the API's maximum
APPNAME_ENV = "RELIEFWEB_APPNAME"


def fetch(client: httpx.Client, cfg: dict[str, Any]) -> Iterator[Listing]:
    appname = os.environ.get(APPNAME_ENV)
    if not appname:
        raise UserError(f"set {APPNAME_ENV} to your approved ReliefWeb appname "
                        "(see docs/GUIDE.md, Sources)")
    max_jobs = cfg.get("max_jobs", 300)
    size = min(PAGE_SIZE, max_jobs)
    saved = cursors()
    for search in cfg.get("searches", [""]):
        body: dict[str, Any] = {"profile": "full", "preset": "latest"}  # newest first
        if search:
            body["query"] = {"value": search}
        if cfg.get("filter"):
            body["filter"] = cfg["filter"]
        # With catch-up (gnfj.paging): max_jobs a search per fetch
        key = json.dumps({"search": search, "filter": cfg.get("filter")}, sort_keys=True)
        pages = Resume(saved.get(key), size, -(-max_jobs // size), bool(cfg.get("full")))
        while True:
            progress.expect(1)
            body |= {"offset": pages.offset, "limit": size}
            r = client.post(API, params={"appname": appname}, json=body)
            r.raise_for_status()
            data = r.json()
            listings = [parse(j["fields"]) for j in data.get("data", [])]
            yield from listings
            new = sum(not known().has_id(li.external_id) for li in listings)
            go_on = pages.step(new, ended=not listings
                               or pages.offset + size >= data.get("totalCount", 0))
            saved[key] = pages.cursor
            if not go_on:
                break


def parse(f: dict[str, Any]) -> Listing:
    def names(key: str) -> list[str]:
        return [x["name"] for x in f.get(key) or []]

    header = []
    for label, key in (("Type", "type"), ("Experience", "experience"),
                       ("Category", "career_categories")):
        if values := names(key):
            header.append(f"{label}: {', '.join(values)}")
    if closing := (f.get("date") or {}).get("closing"):
        header.append(f"Closes: {closing[:10]}")
    body = html_to_text(f.get("body-html") or "")
    sources = f.get("source") or [{}]
    return Listing(
        source="reliefweb",
        external_id=str(f["id"]),
        company=sources[0].get("name", ""),
        title=f.get("title", ""),
        url=f.get("url_alias") or f.get("url", ""),
        description="\n".join(header) + "\n\n" + body if header else body,
        location="; ".join(names("city") + names("country")),
        posted_at=parse_ts((f.get("date") or {}).get("created")),
    )
