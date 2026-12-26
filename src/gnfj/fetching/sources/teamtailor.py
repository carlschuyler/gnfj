"""Teamtailor career sites' RSS feed (<host>/jobs.rss). No key.

`hosts` entries are a career site's host: a subdomain alone ("acme" for
acme.teamtailor.com) or a company's own domain ("careers.acme.com"), or {host = "...",
company = "..."} for a display name (the feed's items don't give one). One request a page
of jobs: the feed has the descriptions. The feed's own element names (remoteStatus,
locations) aren't documented by Teamtailor, so they're read leniently, by local name.
"""

import re
from collections.abc import Iterator
from email.utils import parsedate_to_datetime
from typing import Any
from xml.etree import ElementTree

import httpx

from gnfj.errors import UserError
from gnfj.fetching import progress
from gnfj.models import Listing
from gnfj.text import html_to_text

PAGE = 100  # the feed's default page
REMOTE = {"fully": True, "hybrid": False, "onsite": False, "none": False}


def host_of(entry: str) -> str:
    return entry if "." in entry else f"{entry}.teamtailor.com"


def fetch(client: httpx.Client, cfg: dict[str, Any]) -> Iterator[Listing]:
    progress.expect(len(cfg.get("hosts", [])))  # first pages; more as they're found
    for entry in cfg.get("hosts", []):
        if isinstance(entry, str):
            entry = {"host": entry}
        host = host_of(entry["host"])
        company = entry.get("company") or host.split(".")[0]
        offset = 0
        while True:
            r = client.get(f"https://{host}/jobs.rss", params={"offset": offset, "per_page": PAGE})
            if r.status_code == 404:
                raise UserError(f"teamtailor: no job feed at {host}; check the host")
            r.raise_for_status()
            if "<rss" not in r.text[:500]:
                raise UserError(f"teamtailor: {host}/jobs.rss isn't a job feed; check the host")
            jobs = list(parse(host, company, r.text))
            yield from jobs
            if len(jobs) < PAGE:
                break
            offset += PAGE
            progress.expect(1)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _child(e: ElementTree.Element, name: str) -> str:
    return next(((c.text or "").strip() for c in e if _local(c.tag) == name), "")


def parse(host: str, company: str, xml: str) -> Iterator[Listing]:
    for item in ElementTree.fromstring(xml).iter("item"):
        link = _child(item, "link")
        m = re.search(r"/jobs/(\d+)", link)
        job_id = m.group(1) if m else _child(item, "guid") or link
        places = [", ".join(filter(None, (_child(loc, "city"), _child(loc, "country"))))
                  for loc in item.iter() if _local(loc.tag) == "location"]
        status = _child(item, "remoteStatus").lower()
        description = html_to_text(_child(item, "description"))
        if status and status != "none":
            description = f"Workplace: {status}\n\n{description}"
        pub = _child(item, "pubDate")
        yield Listing(
            source="teamtailor",
            external_id=f"{host}:{job_id}",
            company=company,
            title=_child(item, "title"),
            url=link,
            description=description.strip(),
            location="; ".join(filter(None, places)),
            remote=REMOTE.get(status),
            posted_at=parsedate_to_datetime(pub) if pub else None,
        )
