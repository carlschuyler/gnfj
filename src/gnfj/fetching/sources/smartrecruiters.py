"""SmartRecruiters Posting API (api.smartrecruiters.com/v1/companies/<company>/postings).
No key.

`companies` entries are company identifiers, as in careers.smartrecruiters.com/<company>
(case kept). The list has no descriptions, so each job costs one more request.
"""

from collections.abc import Iterator
from typing import Any

import httpx

from gnfj.fetching import progress
from gnfj.fetching.known import known
from gnfj.models import Listing
from gnfj.text import html_to_text, parse_ts

API = "https://api.smartrecruiters.com/v1/companies"
PAGE = 100  # the API's most


def fetch(client: httpx.Client, cfg: dict[str, Any]) -> Iterator[Listing]:
    progress.expect(len(cfg.get("companies", [])))  # first pages; more as they're found
    for company in cfg.get("companies", []):
        offset = 0
        while True:
            r = client.get(f"{API}/{company}/postings", params={"limit": PAGE, "offset": offset})
            r.raise_for_status()
            data = r.json()
            page = data.get("content") or []
            offset += len(page)
            more = bool(page) and offset < data.get("totalFound", 0)
            jobs = [j for j in page if not known().has_id(f"{company}:{j['id']}")]
            progress.expect(len(jobs) + more)
            for job in jobs:
                r = client.get(f"{API}/{company}/postings/{job['id']}")
                r.raise_for_status()
                yield parse(company, r.json())
            if not more:
                break


def parse(company: str, p: dict[str, Any]) -> Listing:
    loc = p.get("location") or {}
    sections = ((p.get("jobAd") or {}).get("sections") or {})
    text = "\n\n".join(
        f"{s['title']}\n{html_to_text(s['text'])}" if s.get("title") else html_to_text(s["text"])
        for key in ("jobDescription", "qualifications", "additionalInformation",
                    "companyDescription")
        if (s := sections.get(key)) and s.get("text"))
    if loc.get("hybrid"):
        text = f"Workplace: hybrid\n\n{text}"
    country = (loc.get("country") or "").upper()
    return Listing(
        source="smartrecruiters",
        external_id=f"{company}:{p['id']}",
        company=(p.get("company") or {}).get("name") or company,
        title=p["name"],
        url=p.get("postingUrl") or f"https://jobs.smartrecruiters.com/{company}/{p['id']}",
        description=text.strip(),
        location=", ".join(filter(None, (loc.get("city"), loc.get("region"), country))),
        remote=True if loc.get("remote") else False if loc else None,
        posted_at=parse_ts(p.get("releasedDate")),
    )
