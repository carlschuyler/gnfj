"""Find a company's public job board: `gnfj find <company name or careers URL>`.

A URL on an ATS domain is read directly. Any other URL is fetched and scanned for links
to ATS boards (careers pages often embed one). A name is turned into slug guesses that are
probed against each ATS's public API. Workday can't be guessed (it needs a site URL), and
Workable isn't: it blocks an IP for a day after a few dozen requests. Nor are Personio
and Teamtailor, whose answer for a board that isn't there isn't documented.
"""

import json
import logging
import re
import tomllib
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse
from xml.etree import ElementTree

import httpx

from gnfj.errors import UserError
from gnfj.fetching.sources import teamtailor
from gnfj.fetching.sources.workday import SITE_URL
from gnfj.fetching.throttle import RateLimited

log = logging.getLogger(__name__)

SUFFIXES = {"the", "inc", "llc", "ltd", "co", "corp", "corporation", "company"}

# source -> config list key, and the field naming the board when an entry is a table
KEYS = {"greenhouse": ("boards", None), "lever": ("companies", None),
        "ashby": ("boards", None), "workable": ("accounts", "account"),
        "bamboohr": ("slugs", "slug"), "workday": ("sites", "url"),
        "smartrecruiters": ("companies", None), "recruitee": ("companies", None),
        "personio": ("slugs", "slug"), "teamtailor": ("hosts", "host"),
        "pinpoint": ("slugs", "slug"), "dover": ("slugs", None)}

GUESSABLE = ("greenhouse", "lever", "ashby", "bamboohr", "smartrecruiters", "recruitee",
             "pinpoint", "dover")

# (source, pattern); group 1 is the slug. Greenhouse embeds use ?for=<slug>, handled apart.
URL_PATTERNS = [
    ("greenhouse", r"(?:job-)?boards(?:-api)?\.greenhouse\.io/(?:v1/boards/)?(?!embed\b)([\w-]+)"),
    ("lever", r"jobs\.lever\.co/([\w-]+)"),
    ("ashby", r"jobs\.ashbyhq\.com/([\w.-]+)"),
    ("workable", r"apply\.workable\.com/([\w-]+)"),
    ("workable", r"//([\w-]+)\.workable\.com"),
    ("bamboohr", r"//([\w-]+)\.bamboohr\.com"),
    ("smartrecruiters", r"(?:careers|jobs|www)\.smartrecruiters\.com/([\w-]+)"),
    ("recruitee", r"//([\w-]+)\.recruitee\.com"),
    ("personio", r"//([\w-]+)\.jobs\.personio\.(?:de|com)"),
    ("teamtailor", r"//([\w-]+)\.teamtailor\.com"),
    ("pinpoint", r"//([\w-]+)\.pinpointhq\.com"),
    ("dover", r"(?:app\.dover\.com/(?:jobs|apply)|jobs\.dover\.com)/([\w-]+)"),
]
CASED = {"smartrecruiters"}  # slugs kept as written
NOT_SLUGS = {"www", "apply", "api", "jobs", "embed", "careers", "static", "boards", "app", "tt",
             "developers"}


@dataclass
class Board:
    source: str
    slug: str  # the full site URL for Workday
    name: str = ""  # as the ATS reports it, when it does
    count: int = 0
    titles: list[str] = field(default_factory=list)

    def entry(self, company: str) -> str | dict[str, str]:
        """The value to append to the source's list in config.toml."""
        _, field_ = KEYS[self.source]
        if field_ is None or not company:  # greenhouse names itself; lever/ashby use the slug
            return self.slug
        return {field_: self.slug, "company": company}


def find(client: httpx.Client, query: str) -> tuple[list[Board], dict[str, str]]:
    """Boards found, and {source: error} for ATSes that couldn't be checked."""
    if query.startswith(("http://", "https://")):
        refs = ats_refs(query)
        hint = "open it in a browser, click a job, and pass that URL, or try the company name"
        if not refs:
            try:
                r = client.get(query)
                r.raise_for_status()
            except httpx.HTTPStatusError as e:
                raise UserError(f"{query} returned {e.response.status_code}; {hint}") from e
            except httpx.HTTPError as e:
                raise UserError(f"couldn't read {query} ({e}); {hint}") from e
            refs = ats_refs(r.text)
            if not refs:  # often the board is rendered by JavaScript, which we don't run
                raise UserError(f"no board on an ATS gnfj reads (Greenhouse, Lever, Ashby, "
                                f"Workable, BambooHR, Workday, SmartRecruiters, Recruitee, "
                                f"Personio, Teamtailor, Pinpoint, Dover) linked from "
                                f"{query}; {hint}")
    else:
        refs = [(s, slug) for s in GUESSABLE for slug in guesses(query)]
    by_source: dict[str, list[str]] = {}
    for source, slug in refs:
        by_source.setdefault(source, []).append(slug)
    # One thread per ATS, slugs in turn, so no host gets a burst.
    with ThreadPoolExecutor(len(by_source) or 1) as pool:
        results = list(pool.map(lambda item: probe_all(client, *item), by_source.items()))
    boards = [b for found, _ in results for b in found]
    failed = {s: err for (_, err), s in zip(results, by_source, strict=True) if err}
    return boards, failed


def probe_all(client: httpx.Client, source: str, slugs: list[str]) -> tuple[list[Board], str]:
    """Boards found, and the last error if any probe failed (a miss isn't an error)."""
    found, err = [], ""
    for slug in slugs:
        try:
            if board := PROBES[source](client, slug):
                found.append(board)
        except (httpx.HTTPError, ValueError, KeyError) as e:
            log.debug("%s %s: %s", source, slug, e)
            err = str(e)
            if isinstance(e, RateLimited):
                break
    return found, err


def ats_refs(text: str) -> list[tuple[str, str]]:
    """(source, slug) pairs for every ATS board URL in `text`, in order, deduplicated."""
    refs: list[tuple[str, str]] = []
    for source, pattern in URL_PATTERNS:
        refs += [(source, m if source in CASED else m.lower())
                 for m in re.findall(pattern, text) if m.lower() not in NOT_SLUGS]
    for url in re.findall(r"greenhouse\.io/embed/job_board[^\s\"'<>]*", text):
        refs += [("greenhouse", s) for s in parse_qs(urlparse(url).query).get("for", [])]
    for m in re.finditer(SITE_URL.pattern.removeprefix("https://"), text):
        tenant, wd, site = m.groups()
        refs.append(("workday", f"https://{tenant}.{wd}.myworkdayjobs.com/{site}"))
    return list(dict.fromkeys(refs))


def guesses(name: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+", name.lower().replace("&", " and "))
    core = [w for w in words if w not in SUFFIXES] or words
    out = ["".join(words), "".join(core), "-".join(core)]
    if len(core) > 1:  # "International Crisis Group" -> crisisgroup, international, icg
        out += ["".join(core[i:]) for i in range(1, len(core) - 1)]
        out += [core[0], "".join(w[0] for w in core if w != "and")]
    out += ["".join(core) + "inc", "".join(core) + "hq"]
    return [s for s in dict.fromkeys(out) if s]


def _greenhouse(client: httpx.Client, slug: str) -> Board | None:
    r = client.get(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs")
    if r.status_code == 404:
        return None
    r.raise_for_status()
    jobs = r.json()["jobs"]
    name = client.get(f"https://boards-api.greenhouse.io/v1/boards/{slug}").json().get("name", "")
    return Board("greenhouse", slug, name, len(jobs), [j["title"] for j in jobs])


def _lever(client: httpx.Client, slug: str) -> Board | None:
    r = client.get(f"https://api.lever.co/v0/postings/{slug}", params={"mode": "json"})
    if r.status_code == 404:
        return None
    r.raise_for_status()
    jobs = r.json()
    return Board("lever", slug, "", len(jobs), [j["text"] for j in jobs])


def _ashby(client: httpx.Client, slug: str) -> Board | None:
    r = client.get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}")
    if r.status_code == 404:
        return None
    r.raise_for_status()
    jobs = [j for j in r.json()["jobs"] if j.get("isListed") is not False]
    return Board("ashby", slug, "", len(jobs), [j["title"] for j in jobs])


def _workable(client: httpx.Client, slug: str) -> Board | None:
    r = client.post(f"https://apply.workable.com/api/v3/accounts/{slug}/jobs", json={})
    if r.status_code == 404:
        return None
    r.raise_for_status()
    data = r.json()
    name = client.get(f"https://apply.workable.com/api/v1/accounts/{slug}").json().get("name", "")
    return Board("workable", slug, name, data.get("total", len(data["results"])),
                 [j["title"] for j in data["results"]])


def _bamboohr(client: httpx.Client, slug: str) -> Board | None:
    # An unknown slug redirects to www.bamboohr.com instead of returning 404.
    r = client.get(f"https://{slug}.bamboohr.com/careers/list", follow_redirects=False)
    if r.is_redirect or r.status_code == 404:
        return None
    r.raise_for_status()
    jobs = r.json()["result"]
    return Board("bamboohr", slug, "", len(jobs), [j["jobOpeningName"] for j in jobs])


def _workday(client: httpx.Client, url: str) -> Board | None:
    m = SITE_URL.match(url)
    if not m:
        return None
    tenant, wd, site = m.groups()
    r = client.post(f"https://{tenant}.{wd}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs",
                    json={"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": ""})
    if r.status_code in (404, 422):
        return None
    r.raise_for_status()
    data = r.json()
    return Board("workday", url, "", data.get("total", 0),
                 [j["title"] for j in data.get("jobPostings", [])])


def _smartrecruiters(client: httpx.Client, slug: str) -> Board | None:
    r = client.get(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings",
                   params={"limit": 100})
    if r.status_code == 404:
        return None
    r.raise_for_status()
    data = r.json()
    jobs = data.get("content") or []
    if not jobs:  # an unknown company's answer isn't documented; an empty board is no use
        return None
    name = (jobs[0].get("company") or {}).get("name", "")
    return Board("smartrecruiters", slug, name, data.get("totalFound", len(jobs)),
                 [j["name"] for j in jobs])


def _recruitee(client: httpx.Client, slug: str) -> Board | None:
    r = client.get(f"https://{slug}.recruitee.com/api/offers/")
    if r.status_code == 404:
        return None
    r.raise_for_status()
    jobs = r.json().get("offers") or []
    name = jobs[0].get("company_name", "") if jobs else ""
    return Board("recruitee", slug, name, len(jobs), [j["title"] for j in jobs])


def _personio(client: httpx.Client, slug: str) -> Board | None:
    r = client.get(f"https://{slug}.jobs.personio.de/xml", params={"language": "en"})
    if r.status_code == 404:
        return None
    r.raise_for_status()
    if "<workzag-jobs" not in r.text[:1000]:  # a page, not the feed
        return None
    titles = [p.findtext("name") or "" for p in ElementTree.fromstring(r.text).iter("position")]
    return Board("personio", slug, "", len(titles), titles)


def _teamtailor(client: httpx.Client, slug: str) -> Board | None:
    r = client.get(f"https://{teamtailor.host_of(slug)}/jobs.rss", params={"per_page": 100})
    if r.status_code == 404:
        return None
    r.raise_for_status()
    if "<rss" not in r.text[:500]:  # a page, not the feed
        return None
    titles = [i.findtext("title") or "" for i in ElementTree.fromstring(r.text).iter("item")]
    return Board("teamtailor", slug, "", len(titles), titles)


def _pinpoint(client: httpx.Client, slug: str) -> Board | None:
    r = client.get(f"https://{slug}.pinpointhq.com/postings.json")
    if r.status_code == 404:
        return None
    r.raise_for_status()
    jobs = r.json().get("data") or []
    return Board("pinpoint", slug, "", len(jobs), [j["title"] for j in jobs])


def _dover(client: httpx.Client, slug: str) -> Board | None:
    r = client.get(f"https://app.dover.com/api/v1/careers-page-slug/{slug}")
    if r.status_code == 404:
        return None
    r.raise_for_status()
    page = r.json()
    r = client.get(f"https://app.dover.com/api/v1/careers-page/{page['id']}/jobs",
                   params={"limit": 300, "offset": 0})
    r.raise_for_status()
    data = r.json()
    jobs = [j for j in data.get("results") or [] if j.get("is_published")
            and not j.get("is_sample")]
    return Board("dover", slug, page.get("name", ""), len(jobs), [j["title"] for j in jobs])


PROBES = {"greenhouse": _greenhouse, "lever": _lever, "ashby": _ashby,
          "workable": _workable, "bamboohr": _bamboohr, "workday": _workday,
          "smartrecruiters": _smartrecruiters, "recruitee": _recruitee,
          "personio": _personio, "teamtailor": _teamtailor, "pinpoint": _pinpoint,
          "dover": _dover}


# --- config.toml editing. Text-based, so comments and layout survive. ---

def configured(sources: dict[str, dict[str, Any]], board: Board) -> bool:
    key, field_ = KEYS[board.source]
    entries = sources.get(board.source, {}).get(key, [])
    return any((e.get(field_) if isinstance(e, dict) else e) == board.slug for e in entries)


def add_to_config(path: Path, board: Board, company: str) -> None:
    if not path.exists():
        raise UserError(f"no {path}; copy config.example.toml to {path} first")
    key, _ = KEYS[board.source]
    value = board.entry(company)
    text = path.read_text()
    new = add_entry(text, board.source, key, value)
    entries = tomllib.loads(new).get("sources", {}).get(board.source, {}).get(key, [])
    if value not in entries:
        raise UserError(f"couldn't edit {path} safely; add this to "
                        f"[sources.{board.source}] {key} by hand: {toml_value(value)}")
    path.write_text(new)


def add_entry(text: str, source: str, key: str, value: str | dict[str, str]) -> str:
    """Append `value` to `[sources.<source>] <key> = [...]`, creating either if missing."""
    v = toml_value(value)
    header = re.search(rf"(?m)^[ \t]*\[sources\.{re.escape(source)}\][ \t]*(#.*)?$", text)
    if not header:
        return text.rstrip("\n") + f"\n\n[sources.{source}]\n{key} = [{v}]\n"
    start = header.end() + 1
    nxt = re.compile(r"(?m)^[ \t]*\[").search(text, start)
    end = nxt.start() if nxt else len(text)
    m = re.compile(rf"(?m)^[ \t]*{re.escape(key)}[ \t]*=[ \t]*\[").search(text, start, end)
    if not m:
        return text[:start] + f"{key} = [{v}]\n" + text[start:]
    close = _closing_bracket(text, m.end())
    inner = _strip_comments(text[m.end():close]).rstrip()
    if not inner.strip():
        return text[:m.end()] + v + text[close:]
    comma = "" if inner.endswith(",") else ","
    last = m.end() + len(inner)  # comments are blanked, not removed, so offsets hold
    line_start = text.rfind("\n", 0, close) + 1
    if "\n" in text[m.end():close] and not text[line_start:close].strip():
        indent = re.match(r"[ \t]*", text[m.end():].lstrip("\n")).group()
        return text[:last] + comma + text[last:line_start] + f"{indent}{v},\n" + text[line_start:]
    return text[:last] + comma + f" {v}" + text[last:]


def toml_value(value: str | dict[str, str]) -> str:
    if isinstance(value, str):
        return json.dumps(value)
    return "{ " + ", ".join(f"{k} = {json.dumps(v)}" for k, v in value.items()) + " }"


def _strip_comments(s: str) -> str:
    """Blank out `#` comments (outside strings) with spaces, keeping length."""
    out, quote, i = list(s), None, 0
    while i < len(s):
        c = s[i]
        if quote:
            if c == "\\" and quote == '"':
                i += 1
            elif c == quote:
                quote = None
        elif c in "\"'":
            quote = c
        elif c == "#":
            j = s.find("\n", i)
            j = len(s) if j < 0 else j
            out[i:j] = " " * (j - i)
            i = j
            continue
        i += 1
    return "".join(out)


def _closing_bracket(text: str, pos: int) -> int:
    """Index of the `]` matching the `[` just before `pos`."""
    s, depth = _strip_comments(text[pos:]), 1
    quote = None
    for i, c in enumerate(s):
        if quote:
            if c == quote and s[i - 1] != "\\":
                quote = None
        elif c in "\"'":
            quote = c
        elif c == "[":
            depth += 1
        elif c == "]":
            depth -= 1
            if depth == 0:
                return pos + i
    raise UserError("unterminated array in config")


def show(boards: Iterable[Board], sources: dict[str, dict[str, Any]]) -> None:
    for i, b in enumerate(boards, 1):
        name = f" ({b.name})" if b.name else ""
        mark = "  [already in config]" if configured(sources, b) else ""
        print(f"{i}. {b.source} {b.slug}{name}: {b.count} jobs{mark}")
        for t in b.titles[:5]:
            print(f"     {t}")
        if b.count > 5:
            print("     ...")
