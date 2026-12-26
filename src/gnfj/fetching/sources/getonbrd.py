"""Get on Board (getonbrd.com): Latin American tech jobs, many remote. No key.

`searches` are full-text queries, e.g. "costa rica" or "data"; each returns `per_page`
jobs a page (max 100), up to `max_pages`. Descriptions come with the list.
"""

from collections.abc import Iterator
from typing import Any

import httpx

from gnfj.fetching import progress
from gnfj.models import Listing
from gnfj.text import html_to_text, parse_ts

URL = "https://www.getonbrd.com/api/v0/search/jobs"
SECTIONS = ("projects", "functions", "description", "desirable", "benefits")


def fetch(client: httpx.Client, cfg: dict[str, Any]) -> Iterator[Listing]:
    seen: set[str] = set()  # searches overlap
    max_pages = cfg.get("max_pages", 3)
    progress.expect(len(cfg.get("searches", [])) * max_pages)
    for query in cfg.get("searches", []):
        for page in range(1, max_pages + 1):
            r = client.get(URL, params={"query": query, "page": page,
                                        "per_page": cfg.get("per_page", 100),
                                        "expand": '["company"]'})
            r.raise_for_status()
            data = r.json()
            for job in data.get("data", []):
                if job["id"] not in seen:
                    seen.add(job["id"])
                    yield parse(job)
            if page >= data.get("meta", {}).get("total_pages", 0):
                progress.skip(max_pages - page)
                break


def parse(job: dict[str, Any]) -> Listing:
    a = job["attributes"]
    header = []
    if a.get("category_name"):
        header.append(f"Category: {a['category_name']}")
    if a.get("min_salary") or a.get("max_salary"):
        header.append(f"Salary: {a.get('min_salary') or ''}-{a.get('max_salary') or ''} USD/month")
    parts = []
    for key in SECTIONS:
        if a.get(key):
            heading = a.get(f"{key}_headline")
            parts.append((f"{heading}\n" if heading else "") + html_to_text(a[key]))
    body = "\n\n".join(parts)
    company = ((a.get("company") or {}).get("data") or {}).get("attributes") or {}
    return Listing(
        source="getonbrd",
        external_id=job["id"],
        company=company.get("name", ""),
        title=a.get("title", ""),
        url=(job.get("links") or {}).get("public_url") or f"https://www.getonbrd.com/jobs/{job['id']}",
        description="\n".join(header) + "\n\n" + body if header else body,
        location=", ".join(a.get("countries") or []),
        remote=a.get("remote"),
        posted_at=parse_ts(a.get("published_at")),
    )
