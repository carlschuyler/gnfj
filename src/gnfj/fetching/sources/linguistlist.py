"""LINGUIST List job posts via its RSS feeds (linguistlist.org/rss/). No key.

Mostly academic linguistics jobs. The feeds hold the latest 20 posts, so fetch at least
weekly. `feeds` picks which: "jobs" (default), "internships".
"""

import xml.etree.ElementTree as ET
from collections.abc import Iterator
from typing import Any

import httpx

from gnfj.fetching import progress
from gnfj.models import Listing
from gnfj.text import html_to_text, parse_ts

URL = "https://linguistlist.org/issues/rss/{}"


def fetch(client: httpx.Client, cfg: dict[str, Any]) -> Iterator[Listing]:
    progress.expect(len(cfg.get("feeds", ["jobs"])))
    for feed in cfg.get("feeds", ["jobs"]):
        r = client.get(URL.format(feed))
        r.raise_for_status()
        yield from parse(r.text)


def parse(xml: str) -> Iterator[Listing]:
    for item in ET.fromstring(xml).iter("item"):
        heading = item.findtext("title", "").removeprefix("Jobs: ").removeprefix(
            "Internships: ").strip()
        # "Title, Organization"; titles can contain commas, organizations rarely
        title, _, org = heading.rpartition(", ")
        link = item.findtext("link", "").strip()
        yield Listing(
            source="linguistlist",
            external_id=link.rstrip("/").split("/issues/")[-1],
            company=org,
            title=title or heading,
            url=link,
            description=html_to_text(item.findtext("description")),
            posted_at=parse_ts(item.findtext("pubDate")),
        )
