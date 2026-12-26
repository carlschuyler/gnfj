"""The fetch job (gnfj worker) is a pipeline of four concurrent stages, each in a thread of
its own, with a queue between each pair; none waits for another to finish:

    fetch → score → fit → write to the app's database

(docs/architecture.md). "Saving" below is the fourth stage, the writing.

- Fetching (fetch_round) reads the sources and puts each job in the worker's own store's
  queue (`fetched`), with the fetch state (request counts, cursors, search hits). Fetching is
  the expensive work, so a fetched job is kept from then on and never fetched again for a
  failure further down; scoring and fitting are cheap, and are just done again after a stop.
- Scoring takes queued jobs and works out their facts (classify with no rules), and the facts
  of any job in Jobs that has none (one imported there).
- Fitting works out fits by each user's rules (User prefs, in the Jobs store), round-robin:
  every queued job for every regular user, in turn with each scoring request (a guest's at
  sign-in, Admin's Rescore, and each regular user's from a fetch round: those cover the
  jobs already in Jobs that lack a fit under the user's rules now).
- Saving is the only writer to Jobs: jobs with their facts and fits, in chunks that never
  cross a unit's boundary (jobs, with their facts, per source; fits per user and source),
  each committed on its own, then takes them off the worker's queue. It saves every 5
  seconds (SECONDS), or as soon as a chunk's worth waits, a pass at a time, each pass at
  most one chunk of each unit, each source's jobs followed at once by every user's fits for
  them: a backlog drains in short passes, and every user's count moves in each. A regular
  user's request is open throughout a round, so their list (scored jobs only, meanwhile)
  never shows a job before its fit. It closes a request once its last fits are in, and sets
  last_seen for the jobs a round skipped as known.

The Jobs store and the worker's own may be one database (the dev web app runs this in its
own process, on its one database).
"""

import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from gnfj.classify import classify
from gnfj.config import Config
from gnfj.db import DB
from gnfj.fetching import sources
from gnfj.fetching.hits import Hits
from gnfj.fetching.progress import Tracker
from gnfj.models import Job, JobScore, Listing
from gnfj.scoring import MODEL, NO_RULES
from gnfj.userprefs import MatchConfig

CHUNK = 500  # jobs (or fits) saved to Jobs at a time
SECONDS = 5.0  # and at least this often while any wait
POLL = 5.0  # seconds between looks at the queue and the requests when idle
RULES_AGE = 60.0  # seconds the regular users' rules are kept before they're read again
BARE_EVERY = 60.0  # seconds between looks for jobs in Jobs without facts (imported ones)
COUNT_EVERY = 2.0  # seconds at least between writes of a round's fitted count, while busy


def regular_rules(jobs: DB) -> dict[str, MatchConfig]:
    """The regular users' rules (not guests': theirs are worked out when they ask)."""
    return {u: jobs.match(u) for u in jobs.users_with_rules()
            if jobs.user_exists(u) and jobs.guest(u) is None}


@dataclass
class FetchRound:
    """What a fetch round did: listings read and queued, each source's error, the sources
    that wait (their limits), and each source run's times and jobs."""
    listings: int = 0
    queued: int = 0
    errors: dict[str, str] = field(default_factory=dict)
    waiting: dict[str, sources.Waiting] = field(default_factory=dict)
    runs: dict[str, sources.SourceRun] = field(default_factory=dict)


def fetch_round(cfg: Config, own: DB, jobs: DB, progress: Tracker | None = None,
                only: list[str] | None = None, full: bool = False) -> FetchRound:
    """One fetch round: the sources due read, each job queued in `own` as it comes, with
    the fetch state; a scoring request in `jobs` per regular user first (so Admin shows the
    round, and their fits missing since are worked out too), its progress counted from 0
    saved of the jobs already queued, then those it fetches (DB.round_progress)."""
    jobs.start_round_requests(regular_rules(jobs), own.queued())
    chosen = {n: c for n, c in cfg.sources.items() if not only or n in only}
    now = datetime.now(UTC)
    since = (now - timedelta(days=sources.WINDOW_DAYS)).date().isoformat()
    due, waiting = sources.due(chosen, own.requests_by_day(since), now)
    known = jobs.known(due)
    for name, k in own.known_queued(due).items():  # fetched, not saved yet
        known[name].ids |= k.ids
        known[name].urls |= k.urls
    cursors = own.cursors(due)
    requests = sources.Requests(own.add_requests)  # plans limit them
    hits = Hits()  # which search returned which job

    def save_state() -> None:  # with each batch, so a stop loses little
        requests.save()
        own.save_cursors(cursors)
        own.save_hits(hits.drain())

    def queue_up(listings: list[Listing]) -> int:
        n = own.queue_fetched(listings)
        jobs.count_round(fetched=n)
        return n

    batches = sources.Batches(queue_up, on_flush=save_state)
    runs: dict[str, sources.SourceRun] = {}
    try:
        listings, errors = sources.fetch_all(due, None, cfg.throttle, progress, known,
                                             batches, full, requests, cursors, hits, runs)
    finally:  # the rest, even when it fails
        save_state()
    queued = batches.finish(listings)
    own.queue_seen(known)
    jobs.round_stage("finishing")
    return FetchRound(len(listings), queued, errors, waiting, runs)


@dataclass
class _Queued:
    """A queued job on its way: its queue id, then its facts, then each regular user's fit."""
    qid: int
    listing: Listing
    facts: JobScore | None = None
    fits: list[tuple[str, MatchConfig, JobScore]] = field(default_factory=list)


@dataclass
class _Fit:
    """A fit for a job already in Jobs (a request's)."""
    user: str
    rules: MatchConfig
    job_id: int
    fit: JobScore
    source: str


@dataclass
class _Facts:
    """Facts for a job already in Jobs that has none (imported there)."""
    job_id: int
    facts: JobScore
    source: str


@dataclass
class _Seen:
    """Jobs a round skipped as known, still listed (DB.take_seen's rows)."""
    rows: list[tuple[str, str, str, str]]


@dataclass
class _Close:
    """A request done: closed once everything before it is saved."""
    user: str


class _Request:
    """A scoring request's work: the user's jobs in Jobs that lack a fit under their rules."""

    def __init__(self, jobs: DB, user: str) -> None:
        self.user, self.rules = user, jobs.match(user)
        if (twin := jobs.twin(user)) is not None:  # same rules: their fits, copied
            jobs.copy_fits(twin, user)
        self.todo = jobs.unscored_ids(user)
        self.loaded: list[Job] = []

    def next(self, jobs: DB) -> Job | None:
        if not self.loaded and self.todo:
            chunk, self.todo = self.todo[:CHUNK], self.todo[CHUNK:]
            self.loaded = jobs.jobs_by_ids(chunk)[::-1]
        return self.loaded.pop() if self.loaded else None

    def refill(self, jobs: DB) -> None:
        """Look again: what's been saved since may lack their fit too."""
        self.todo = jobs.unscored_ids(self.user)


class _StageTime:
    """A stage's work as it goes, a little at a time, till recorded (DB.add_stage_time)."""

    def __init__(self, stage: str) -> None:
        self.stage, self.items, self.seconds = stage, 0, 0.0

    def add(self, items: int, seconds: float) -> None:
        self.items += items
        self.seconds += seconds

    def record(self, own: DB) -> None:
        if self.items:
            own.add_stage_time(self.stage, self.items, self.seconds)
            self.items, self.seconds = 0, 0.0


class Pipeline:
    """Scoring, fitting and saving, between `own` (the worker's queue) and `jobs` (the Jobs
    store, User prefs and the requests). run() runs each stage in a thread of its own until
    `stop`; drain() runs them in turn until there's nothing left (tests, one-off use).
    `fetching`: set while a fetch round runs, so a regular user's request stays open."""

    def __init__(self, own: DB, jobs: DB, fetching: threading.Event | None = None,
                 say: Callable[[str], None] = print, clock: Callable[[], float] = time.monotonic):
        self.own, self.jobs, self.say, self.clock = own, jobs, say, clock
        self.fetching = fetching or threading.Event()
        self.scored: queue.Queue[_Queued] = queue.Queue()
        self.to_save: queue.Queue[Any] = queue.Queue()
        self._after = 0  # the last queue id taken
        self._fitted = 0  # queued jobs fitted, not yet counted (DB.count_round)
        self._fitted_at = clock()  # when last counted
        self._fit_time = _StageTime("fitting")  # fits worked out, not yet recorded
        self._rules: dict[str, MatchConfig] = {}
        self._rules_at = -RULES_AGE
        self._requests: dict[str, _Request] = {}
        self._requests_at = -POLL
        # Waiting to be saved, by unit: each source's jobs, each user's fits per source, each
        # source's facts and still-listed jobs; and the requests done
        self._jobs_by_source: dict[str, list[_Queued]] = {}
        self._fits: dict[tuple[str, str], list[_Fit]] = {}
        self._facts: dict[str, list[_Facts]] = {}
        self._seen: dict[str, list[tuple[str, str, str, str]]] = {}
        self._closes: list[_Close] = []
        self._buffered_at = clock()
        self._facts_sent: set[int] = set()  # jobs in Jobs whose facts are on their way
        self._bare_at = -BARE_EVERY  # when it last looked for jobs without facts

    # Scoring

    def score(self) -> bool:
        """Facts for the next queued jobs; for any job in Jobs without them; and the jobs a
        round skipped as still listed, passed on."""
        taken = self.own.fetched_after(self._after, CHUNK)
        started = time.perf_counter()
        for qid, listing in taken:
            self._after = qid
            job = Job(**listing.__dict__)
            self.scored.put(_Queued(qid, listing, classify(job, NO_RULES)))
        if taken:
            self.own.add_stage_time("scoring", len(taken), time.perf_counter() - started)
            self.jobs.count_round(scored=len(taken))
        now = self.clock()
        look = not taken and now - self._bare_at >= BARE_EVERY
        if look:
            self._bare_at = now
        bare = [j for j in self.jobs.jobs_without_facts(CHUNK)
                if j.id not in self._facts_sent] if look else []
        for job in bare:
            self._facts_sent.add(job.id)
            self.to_save.put(_Facts(job.id, classify(job, NO_RULES), job.source))
        seen = self.own.take_seen() if not (taken or bare) else []
        if seen:
            self.to_save.put(_Seen(seen))
        return bool(taken or bare or seen)

    # Fitting

    def fit(self) -> bool:
        """A turn each: the next queued job for every regular user, then the next job of each
        request's user; a request with nothing left closes (a regular user's, not while a
        round runs or queued jobs wait)."""
        now = self.clock()
        if now - self._rules_at >= RULES_AGE:
            self._rules, self._rules_at = regular_rules(self.jobs), now
        if now - self._requests_at >= POLL:
            self._requests_at = now
            asked = self.jobs.score_requests()
            for user in set(self._requests) - set(asked):  # stopped (Admin), or gone
                del self._requests[user]
            for user in asked:
                if user not in self._requests and self.jobs.user_exists(user):
                    self._requests[user] = _Request(self.jobs, user)
                    self.say(f"{user}: {len(self._requests[user].todo):,} jobs to score")
                elif not self.jobs.user_exists(user):  # signed out meanwhile
                    self.jobs.delete_user(user)
                    self.to_save.put(_Close(user))
        did = False
        try:
            item = self.scored.get_nowait()
            started = time.perf_counter()
            item.fits = [(u, m, classify(Job(**item.listing.__dict__), m))
                         for u, m in self._rules.items()]
            self._fit_time.add(len(item.fits), time.perf_counter() - started)
            self.to_save.put(item)
            self._fitted += 1
            did = True
        except queue.Empty:
            pass
        for user, req in list(self._requests.items()):
            if (job := req.next(self.jobs)) is not None:
                started = time.perf_counter()
                fit = classify(job, req.rules)
                self._fit_time.add(1, time.perf_counter() - started)
                self.to_save.put(_Fit(user, req.rules, job.id, fit, job.source))
                did = True
            elif not self._busy_for(user) and self._saved_all():
                req.refill(self.jobs)
                if not req.todo:
                    del self._requests[user]
                    self.to_save.put(_Close(user))
                    did = True
        # Counted a chunk at a time, every COUNT_EVERY seconds, or when there's nothing to
        # do (it naps then): never a write a job, each a round trip to the app's database
        if self._fitted and (self._fitted >= CHUNK or not did
                             or now - self._fitted_at >= COUNT_EVERY):
            self.jobs.count_round(fit=self._fitted)
            self._fitted, self._fitted_at = 0, now
        if self._fit_time.items >= CHUNK or not did:
            self._fit_time.record(self.own)
        return did

    def _saved_all(self) -> bool:
        """Nothing on its way to Jobs: what a request looks for again is truly missing."""
        return self.to_save.empty() and not self._waiting()

    def _busy_for(self, user: str) -> bool:
        """A regular user's request waits while a round runs or its jobs are on their way."""
        return user in self._rules and (self.fetching.is_set() or self.own.queued() > 0
                                        or not self.scored.empty())

    # Saving

    def save(self, force: bool = False) -> bool:
        """One pass when a chunk's worth waits, or anything has waited SECONDS, or a request
        is done (force: passes till nothing waits). A pass writes at most one chunk of each
        unit, so a backlog drains in short passes and every unit moves in each."""
        while True:
            try:
                self._wait(self.to_save.get_nowait())
            except queue.Empty:
                break
        if not self._waiting():
            self._buffered_at = self.clock()
            return False
        due = (force or self._closes or self.clock() - self._buffered_at >= SECONDS
               or any(len(v) >= CHUNK for unit in self._units() for v in unit.values()))
        if not due:
            return False
        try:
            while True:
                self._pass()
                if not (force and self._waiting()):
                    break
        except Exception:
            self._after = 0  # what's still queued is taken again (saving is idempotent)
            self._jobs_by_source, self._fits, self._facts, self._seen = {}, {}, {}, {}
            self._closes = []
            raise
        finally:
            self._buffered_at = self.clock()
        return True

    def _wait(self, x: Any) -> None:
        """An item into its unit's waiting list."""
        if isinstance(x, _Queued):
            self._jobs_by_source.setdefault(x.listing.source, []).append(x)
        elif isinstance(x, _Fit):
            self._fits.setdefault((x.user, x.source), []).append(x)
        elif isinstance(x, _Facts):
            self._facts.setdefault(x.source, []).append(x)
        elif isinstance(x, _Seen):
            for r in x.rows:
                self._seen.setdefault(r[0], []).append(r)
        elif isinstance(x, _Close):
            self._closes.append(x)

    def _units(self) -> list[dict[Any, list[Any]]]:
        return [self._jobs_by_source, self._fits, self._facts, self._seen]

    def _waiting(self) -> bool:
        return bool(self._closes) or any(v for unit in self._units() for v in unit.values())

    def _pass(self) -> None:
        """At most one chunk of each unit, each committed on its own, never across sources
        or users: each source's next jobs (with their facts), then at once every user's fits
        for them; each user's next fits for jobs already there, per source; facts for jobs
        already there and still-listed jobs, per source. Then, once nothing else waits, the
        requests done close."""
        for source in list(self._jobs_by_source):
            part, rest = _take(self._jobs_by_source, source)
            started = time.perf_counter()
            ids = self._save_jobs(part)
            fits: dict[str, list[_Fit]] = {}
            for x in part:
                if (job_id := ids.get((source, x.listing.external_id))) is not None:
                    for user, rules, fit in x.fits:
                        fits.setdefault(user, []).append(_Fit(user, rules, job_id, fit, source))
            for user, mine in fits.items():
                if self.jobs.user_exists(user):
                    self.jobs.save_fits(user, [(x.job_id, x.fit) for x in mine], MODEL,
                                        mine[0].rules)
            self.own.dequeue([x.qid for x in part])
            self.own.add_stage_time("saving", len(part), time.perf_counter() - started, source)
            self.jobs.count_round(saved=len(part))
            self.say(f"saved {len(part):,} {source} jobs" + (f", {rest:,} waiting" if rest else ""))
        for key in list(self._fits):
            part, _ = _take(self._fits, key)
            if self.jobs.user_exists(key[0]):
                started = time.perf_counter()
                self.jobs.save_fits(key[0], [(x.job_id, x.fit) for x in part], MODEL,
                                    part[0].rules)
                self.own.add_stage_time("saving fits", len(part),
                                        time.perf_counter() - started, key[1])
        for source in list(self._facts):
            part, _ = _take(self._facts, source)
            self.jobs.save_scores([(x.job_id, x.facts) for x in part], MODEL)
        for source in list(self._seen):
            part, _ = _take(self._seen, source)
            started = time.perf_counter()
            self.jobs.mark_seen(part)
            self.own.add_stage_time("marking seen", len(part), time.perf_counter() - started,
                                    source)
        if not any(v for unit in self._units() for v in unit.values()):
            closes, self._closes = self._closes, []
            for x in closes:
                if self.jobs.score_requested(x.user):
                    self.jobs.finish_score_request(x.user)
                    self.say(f"{x.user}: done")

    def _save_jobs(self, part: list[_Queued]) -> dict[tuple[str, str], int]:
        """One source's jobs with their facts, committed together; their ids."""
        with self.jobs._tx():
            ids, _ = self.jobs.upsert_jobs(x.listing for x in part)  # the ids come back
            self.jobs.save_scores([(job_id, x.facts) for x in part
                                   if (job_id := ids.get((x.listing.source,
                                                          x.listing.external_id))) is not None
                                   and x.facts], MODEL)
        return ids


    # Running

    def drain(self) -> None:
        """Every stage in turn until none has anything left, then whatever's waiting saved."""
        self._requests_at = self._rules_at = self._bare_at = -RULES_AGE
        while self.score() | self.fit() | self.save(force=True):
            self._requests_at, self._bare_at = -POLL, -BARE_EVERY
        self.save(force=True)

    def run(self, stop: threading.Event, sleep: Callable[[float], None] = time.sleep) -> None:
        """Each stage in a thread of its own, until `stop`; a stage with nothing to do naps."""
        def loop(step: Callable[[], bool], name: str) -> None:
            while not stop.is_set():
                try:
                    if not step():
                        sleep(0.2 if name == "writing" else 1.0)
                except Exception as e:  # the stage goes on: what failed is done again
                    self.say(f"{name} failed: {type(e).__name__}: {e}")
                    sleep(POLL)

        threads = [threading.Thread(target=loop, args=(step, name), daemon=True, name=name)
                   for step, name in ((self.score, "scoring"), (self.fit, "fitting"),
                                      (self.save, "writing"))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()


def _take(unit: dict[Any, list[Any]], key: Any) -> tuple[list[Any], int]:
    """A unit's next chunk (CHUNK at most), taken off it; and how many are left."""
    items = unit[key]
    part, rest = items[:CHUNK], items[CHUNK:]
    if rest:
        unit[key] = rest
    else:
        del unit[key]
    return part, len(rest)
