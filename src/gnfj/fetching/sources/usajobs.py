"""USAJobs search API (US federal jobs). Needs USAJOBS_API_KEY and USAJOBS_EMAIL, the
address the key was registered to (free at developer.usajobs.gov).

Each search is a dict of API query parameters, e.g. {JobCategoryCode = "0132"} for the
Intelligence series or {Keyword = "OSINT"}; `params` apply to every search. Many
postings are open only to current federal employees or veterans; the hiring paths go
into the description so scoring sees them.
"""

import os
from collections.abc import Iterator
from typing import Any

import httpx

from gnfj.fetching import progress
from gnfj.models import Listing
from gnfj.text import html_to_text, parse_ts

URL = "https://data.usajobs.gov/api/search"
PAGE_SIZE = 500  # API maximum
MAX_PAGES = 10


def fetch(client: httpx.Client, cfg: dict[str, Any]) -> Iterator[Listing]:
    key, email = os.environ.get("USAJOBS_API_KEY"), os.environ.get("USAJOBS_EMAIL")
    if not (key and email):
        raise RuntimeError("USAJOBS_API_KEY / USAJOBS_EMAIL not set")
    headers = {"Host": "data.usajobs.gov", "User-Agent": email, "Authorization-Key": key}
    seen: set[str] = set()  # searches overlap
    progress.expect(len(cfg.get("searches", [])) * MAX_PAGES)
    for search in cfg.get("searches", []):
        for page in range(1, MAX_PAGES + 1):
            r = client.get(URL, headers=headers,
                           params={"ResultsPerPage": PAGE_SIZE, "Page": page,
                                   **cfg.get("params", {}), **search})
            r.raise_for_status()
            data = r.json()
            for li in parse(data):
                if li.external_id not in seen:
                    seen.add(li.external_id)
                    yield li
            pages = int(data["SearchResult"].get("UserArea", {}).get("NumberOfPages") or 1)
            if page >= pages:
                progress.skip(MAX_PAGES - page)
                break


def parse(data: dict[str, Any]) -> Iterator[Listing]:
    for item in data["SearchResult"].get("SearchResultItems", []):
        d = item["MatchedObjectDescriptor"]
        details = d.get("UserArea", {}).get("Details", {})
        org = d.get("OrganizationName", "")
        dept = d.get("DepartmentName", "")
        header = [f"Agency: {org}" + (f" ({dept})" if dept and dept != org else "")]
        for pay in d.get("PositionRemuneration", [])[:1]:
            header.append(f"Salary: {pay.get('MinimumRange')}-{pay.get('MaximumRange')} "
                          f"{pay.get('Description', '')}".rstrip())
        # WhoMayApply is usually empty; hiring paths say who's eligible
        if paths := details.get("HiringPathDisplay"):
            public = "public" in details.get("HiringPath", [])
            header.append(f"Who may apply: {', '.join(paths)}"
                          + ("" if public else " (NOT open to the general public)"))
        if details.get("TeleworkEligible"):
            header.append("Telework eligible")
        if clearance := details.get("SecurityClearance"):
            header.append(f"Security clearance: {clearance}")
        if close := d.get("ApplicationCloseDate"):
            header.append(f"Closes: {close[:10]}")
        body = [details.get("JobSummary", ""), *details.get("MajorDuties", []),
                d.get("QualificationSummary", "")]
        yield Listing(
            source="usajobs",
            external_id=str(item["MatchedObjectId"]),
            company=org,
            title=d["PositionTitle"],
            url=d["PositionURI"],
            description="\n".join(header) + "\n\n"
            + "\n\n".join(html_to_text(b) for b in body if b),
            location=d.get("PositionLocationDisplay", ""),
            remote=details.get("RemoteIndicator"),
            posted_at=parse_ts(d.get("PublicationStartDate")),
        )
