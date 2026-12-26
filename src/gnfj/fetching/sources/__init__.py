"""Job sources. Each module exposes `fetch(client, cfg) -> Iterable[Listing]`."""

import logging
import re
import threading
import time
import traceback
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any, Protocol

import httpx

from gnfj.fetching.cursors import current as current_cursors
from gnfj.fetching.hits import Hits
from gnfj.fetching.hits import current as current_hits
from gnfj.fetching.known import Known
from gnfj.fetching.known import current as current_known
from gnfj.fetching.progress import current as current_progress
from gnfj.fetching.sources import (
    adzuna,
    ashby,
    bamboohr,
    dover,
    eightfold,
    getonbrd,
    greenhouse,
    himalayas,
    hn,
    lever,
    linguistlist,
    personio,
    pinpoint,
    recruitee,
    reliefweb,
    remotive,
    simplify,
    smartrecruiters,
    teamtailor,
    techjobsforgood,
    usajobs,
    workable,
    workday,
    workingnomads,
)
from gnfj.fetching.throttle import DEFAULT_DELAY, ThrottledTransport
from gnfj.models import Listing

log = logging.getLogger(__name__)

Fetcher = Callable[[httpx.Client, dict[str, Any]], Iterable[Listing]]

REGISTRY: dict[str, Fetcher] = {
    "greenhouse": greenhouse.fetch,
    "lever": lever.fetch,
    "ashby": ashby.fetch,
    "hn": hn.fetch,
    "remotive": remotive.fetch,
    "himalayas": himalayas.fetch,
    "linguistlist": linguistlist.fetch,
    "adzuna": adzuna.fetch,
    "usajobs": usajobs.fetch,
    "workday": workday.fetch,
    "workable": workable.fetch,
    "bamboohr": bamboohr.fetch,
    "reliefweb": reliefweb.fetch,
    "getonbrd": getonbrd.fetch,
    "techjobsforgood": techjobsforgood.fetch,
    "simplify": simplify.fetch,
    "eightfold": eightfold.fetch,
    "workingnomads": workingnomads.fetch,
    "smartrecruiters": smartrecruiters.fetch,
    "recruitee": recruitee.fetch,
    "personio": personio.fetch,
    "teamtailor": teamtailor.fetch,
    "pinpoint": pinpoint.fetch,
    "dover": dover.fetch,
}


# Sources whose job ids are "<board>:<id>", one board per company; the UI lists the boards.
BOARDS = {"ashby", "bamboohr", "dover", "eightfold", "greenhouse", "lever", "personio", "pinpoint",
          "recruitee", "smartrecruiters", "teamtailor", "workable", "workday"}


class Progress(Protocol):
    def start(self, source: str) -> None: ...
    def tick(self, source: str) -> None: ...  # one HTTP request
    def expect(self, source: str, requests: int) -> None: ...  # its remaining requests
    def listed(self, source: str) -> None: ...  # one more listing
    def note(self, source: str, text: str) -> None: ...  # its own word on how it's going
    def done(self, source: str, count: int, error: str | None) -> None: ...


# Sources whose hosts come from their config rather than being fixed: each says how its
# hosts should be spaced. The config's [throttle] hosts still win for a host it names.
HOST_DELAYS: dict[str, Callable[[dict[str, Any]], dict[str, float]]] = {
    "eightfold": eightfold.host_delays,
}


def _transport(throttle: dict[str, Any] | None,
               run: dict[str, dict[str, Any]] | None = None) -> ThrottledTransport:
    """`throttle` is the config's [throttle] table: `default` and per-host `hosts` delays;
    `run` the sources to fetch, whose own host delays (HOST_DELAYS) come first."""
    throttle = throttle or {}
    hosts = {host: delay for name, cfg in (run or {}).items() if name in HOST_DELAYS
             for host, delay in HOST_DELAYS[name](cfg).items()}
    return ThrottledTransport({**hosts, **throttle.get("hosts", {})},
                              throttle.get("default", DEFAULT_DELAY))


def _client(transport: httpx.BaseTransport,
            on_request: Callable[[], None] | None = None) -> httpx.Client:
    hooks = {"request": [lambda _: on_request()]} if on_request else {}
    return httpx.Client(timeout=30, follow_redirects=True, transport=transport,
                        event_hooks=hooks, headers={"User-Agent": "gnfj/0.1"})


def client(throttle: dict[str, Any] | None = None) -> httpx.Client:
    return _client(_transport(throttle))


class Requests:
    """Each source's HTTP requests in a fetch, counted as they're made. `save` (DB.add_requests)
    gets what's been made since it last did, so saving often (with each batch) loses little
    to a crash. Sources count from their own threads."""

    def __init__(self, save: Callable[[dict[str, int]], None]) -> None:
        self._save = save
        self.counts: dict[str, int] = {}
        self._saved: dict[str, int] = {}
        self._lock = threading.Lock()

    def add(self, source: str) -> None:
        with self._lock:
            self.counts[source] = self.counts.get(source, 0) + 1

    def save(self) -> None:
        with self._lock:
            new = {s: n - self._saved.get(s, 0) for s, n in self.counts.items()
                   if n > self._saved.get(s, 0)}
            if new:
                self._save(new)
                self._saved = dict(self.counts)


class Batches:
    """Saves listings as sources yield them, a batch at a time, each batch one source's: a
    source's every `size` listings, and every `seconds` each source's that wait, so a long
    fetch's jobs land as it goes (and a source that fails late keeps what it got). `save`
    (DB.queue_fetched) returns how many it took; `new` adds them up; `on_flush` runs after
    each flush (Requests.save). Sources add from their own threads."""

    def __init__(self, save: Callable[[list[Listing]], int], size: int = 1000,
                 seconds: float = 10, clock: Callable[[], float] = time.monotonic,
                 on_flush: Callable[[], None] | None = None) -> None:
        self._save, self._size, self._seconds, self._clock = save, size, seconds, clock
        self._on_flush = on_flush
        self._pending: dict[str, list[Listing]] = {}
        self._saved: set[tuple[str, str]] = set()
        self._last = clock()
        self._lock = threading.Lock()
        self.new = 0

    def add(self, listing: Listing) -> None:
        with self._lock:
            mine = self._pending.setdefault(listing.source, [])
            mine.append(listing)
            if self._clock() - self._last >= self._seconds:
                self._flush()
            elif len(mine) >= self._size:
                self._flush([listing.source])

    def finish(self, listings: Iterable[Listing] = ()) -> int:
        """Save what's left, and any of `listings` not saved yet; returns `new`."""
        with self._lock:
            have = self._saved | {(li.source, li.external_id)
                                  for mine in self._pending.values() for li in mine}
            for li in listings:
                if (li.source, li.external_id) not in have:
                    self._pending.setdefault(li.source, []).append(li)
                    have.add((li.source, li.external_id))
            self._flush()
            return self.new

    def _flush(self, only: list[str] | None = None) -> None:
        """Each source's waiting listings (or `only` these sources'), a save each."""
        for source in list(self._pending) if only is None else only:
            batch = self._pending.pop(source, [])
            for i in range(0, len(batch), self._size):
                part = batch[i:i + self._size]
                self.new += self._save(part)
                self._saved.update((li.source, li.external_id) for li in part)
        if only is None:
            self._last = self._clock()
        if self._on_flush:
            self._on_flush()


WINDOW_DAYS = 7


@dataclass
class Waiting:
    used: int  # requests in the last WINDOW_DAYS
    limit: int  # its weekly_requests
    until: datetime  # when it may be fetched again


def _used(days: dict[date, int], on: date) -> int:
    """Requests in the window that ends on `on`."""
    return sum(n for d, n in days.items() if on - timedelta(days=WINDOW_DAYS) < d <= on)


def due(sources: dict[str, dict[str, Any]], by_day: dict[str, dict[str, int]],
        now: datetime) -> tuple[dict[str, dict[str, Any]], dict[str, Waiting]]:
    """The sources to fetch now, and why the rest wait. A source with `weekly_requests` may
    make that many in any WINDOW_DAYS (UTC days, today included): it runs with
    `max_requests` set to what's left, or waits until enough days roll off. `by_day` is each
    source's requests per day (DB.requests_by_day)."""
    today = now.astimezone(UTC).date()
    run: dict[str, dict[str, Any]] = {}
    waiting: dict[str, Waiting] = {}
    for name, cfg in sources.items():
        if not (limit := cfg.get("weekly_requests")):
            run[name] = cfg
            continue
        days = {date.fromisoformat(d): n for d, n in by_day.get(name, {}).items()}
        used = partial(_used, days)

        if (left := limit - used(today)) > 0:
            run[name] = {**cfg, "max_requests": min(cfg.get("max_requests", left), left)}
            continue
        nxt = next(today + timedelta(days=k) for k in range(1, WINDOW_DAYS + 1)
                   if used(today + timedelta(days=k)) < limit)
        waiting[name] = Waiting(used(today), limit,
                                datetime(nxt.year, nxt.month, nxt.day, tzinfo=UTC))
    return run, waiting


def waiting_text(name: str, w: Waiting, until: datetime | None = None) -> str:
    """Why a source isn't fetched now (see due), and when it may be next; `until` is
    `w.until` in the time zone to show."""
    return (f"Skipping {name}: {w.used:,} of its {w.limit:,} requests in the last "
            f"{WINDOW_DAYS} days used; next fetch allowed "
            f"{(until or w.until):%a %b %-d, %H:%M %Z}")


# Credentials in a URL's query (an HTTP error's message has the URL): shown as "…"
SECRETS = re.compile(r"\b(app_id|app_key|api_key|apikey|key|token|access_token|secret|"
                     r"client_secret|password|sessionid)=[^&\s'\"]+", re.I)


def hide_secrets(text: str) -> str:
    """The text with credentials in URLs replaced by "…" (app_key=…), for messages and logs."""
    return SECRETS.sub(r"\1=…", text)


def describe_error(e: BaseException, listings: int = 0) -> str:
    """A source's failure in full: the error's kind and message (an HTTP error's has the URL
    and status), where in gnfj it happened, and how many listings came before it."""
    where = next((f"{Path(f.filename).name}:{f.lineno}"
                  for f in reversed(traceback.extract_tb(e.__traceback__))
                  if "/gnfj/" in f.filename.replace("\\", "/")), "")
    text = hide_secrets(f"{type(e).__name__}: {e}") + (f" (at {where})" if where else "")
    return text + (f"; kept the {listings} listings before it" if listings else "")


INTERNALS = re.compile(r"^[A-Za-z_][\w.]*: | \(at [\w.]+:\d+\)")


def plain_error(text: str) -> str:
    """A describe_error text for people: without the error's kind or where in gnfj it
    happened."""
    return INTERNALS.sub("", text)


@dataclass
class SourceRun:
    """One source's part in a fetch: when it began and ended (UTC ISO), the jobs it
    downloaded, and its error, if any."""
    started_at: str
    finished_at: str
    jobs: int
    error: str | None


def _utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def fetch_all(
    sources: dict[str, dict[str, Any]], only: list[str] | None = None,
    throttle: dict[str, Any] | None = None, progress: Progress | None = None,
    known: dict[str, Known] | None = None, batches: Batches | None = None,
    full: bool = False, requests: Requests | None = None,
    cursors: dict[str, dict[str, Any]] | None = None, hits: Hits | None = None,
    runs: dict[str, SourceRun] | None = None,
) -> tuple[list[Listing], dict[str, str]]:
    """Run the configured sources side by side. Returns listings and per-source errors.
    Sources that make a request per job skip the jobs in `known` (see gnfj.known). With
    `batches`, listings are also saved as they come (then `batches.finish()` the rest).
    `full`: sources that can stop reading a listing at jobs they know (eightfold) read all
    of it instead, to see jobs taken down and refresh old ones; each source's cfg gets
    "full" = true. `requests` counts each source's HTTP requests; the caller saves them
    (Requests.save), with each batch and at the end. `cursors` (DB.cursors) is where each
    source's searches got to, which the sources update in place (gnfj.cursors); `hits` gets
    which search returned which job (gnfj.hits). `runs` gets each source run's SourceRun."""
    errors: dict[str, str] = {}
    run: dict[str, dict[str, Any]] = {}
    for name, cfg in sources.items():
        if only and name not in only:
            continue
        if name not in REGISTRY:
            errors[name] = "unknown source"
        else:
            run[name] = {**cfg, "full": True} if full else cfg
    # Sources mostly hit different hosts, and the shared transport spaces requests per host.
    transport = _transport(throttle, run)
    pool = ThreadPoolExecutor(max(1, len(run)))
    try:
        futures = {name: pool.submit(_timed_fetch_one, runs, name, cfg, transport, progress,
                                     (known or {}).get(name), batches, requests,
                                     None if cursors is None else cursors.setdefault(name, {}),
                                     hits)
                   for name, cfg in run.items()}
        results = {name: f.result() for name, f in futures.items()}
    except BaseException:  # Ctrl+C: fail the sources' remaining requests so they stop now
        transport.cancel()
        raise
    finally:
        pool.shutdown(cancel_futures=True)
        transport.close()
    listings: list[Listing] = []
    for name, (got, error) in results.items():
        listings += got
        if error is not None:
            errors[name] = error
    return listings, errors


def _timed_fetch_one(runs: dict[str, SourceRun] | None, name: str,
                     *args: Any) -> tuple[list[Listing], str | None]:
    """_fetch_one, noting its SourceRun in `runs`."""
    started = _utc_now()
    got, error = _fetch_one(name, *args)
    if runs is not None:
        runs[name] = SourceRun(started, _utc_now(), len(got), error)
    return got, error


def _fetch_one(name: str, cfg: dict[str, Any], transport: httpx.BaseTransport,
               progress: Progress | None, known: Known | None, batches: Batches | None = None,
               requests: Requests | None = None, cursors: dict[str, Any] | None = None,
               hits: Hits | None = None) -> tuple[list[Listing], str | None]:
    current_progress.set((progress, name) if progress else None)
    current_known.set(known)
    current_cursors.set(cursors)
    current_hits.set((hits, name) if hits else None)
    # Not closed: that would close the transport the other sources share.
    def on_request() -> None:
        if requests is not None:
            requests.add(name)
        if progress:
            progress.tick(name)

    http = _client(transport, on_request)
    if progress:
        progress.start(name)
    got: list[Listing] = []
    try:
        for li in REGISTRY[name](http, cfg):
            got.append(li)
            if progress:
                progress.listed(name)
            if batches:
                batches.add(li)
    except Exception as e:  # one bad source shouldn't sink the rest
        error = describe_error(e, len(got))
        # progress shows the failure itself; a warning would land mid-line
        (log.info if progress else log.warning)(
            "%s failed: %s", name, error, exc_info=log.isEnabledFor(logging.DEBUG))
        if progress:
            progress.done(name, len(got), error)
        return got, error
    log.info("%s: %d listings", name, len(got))
    if progress:
        progress.done(name, len(got), None)
    return got, None
