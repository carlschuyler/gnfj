"""Ashby public job board API: api.ashbyhq.com/posting-api/job-board/<slug>"""

from collections.abc import Iterator
from typing import Any

import httpx

from gnfj.fetching import progress
from gnfj.models import Listing
from gnfj.text import parse_ts


def fetch(client: httpx.Client, cfg: dict[str, Any]) -> Iterator[Listing]:
    progress.expect(len(cfg.get("boards", [])))
    for board in cfg.get("boards", []):
        r = client.get(f"https://api.ashbyhq.com/posting-api/job-board/{board}",
                       params={"includeCompensation": "true"})
        r.raise_for_status()
        yield from parse(board, r.json())


def parse(board: str, data: dict[str, Any]) -> Iterator[Listing]:
    for j in data.get("jobs", []):
        if j.get("isListed") is False:
            continue
        description = j.get("descriptionPlain") or ""
        comp = (j.get("compensation") or {}).get("compensationTierSummary")
        if comp:
            description = f"Compensation: {comp}\n\n{description}"
        # isRemote is also true for hybrid jobs; workplaceType (Remote/Hybrid/OnSite) isn't
        workplace = j.get("workplaceType")
        if workplace:
            description = f"Workplace: {workplace}\n\n{description}"
        yield Listing(
            source="ashby",
            external_id=f"{board}:{j['id']}",
            company=board,
            title=j["title"],
            url=j.get("jobUrl") or j.get("applyUrl", ""),
            description=description,
            location=j.get("location", ""),
            remote=(workplace == "Remote") if workplace else j.get("isRemote"),
            posted_at=parse_ts(j.get("publishedAt")),
        )
