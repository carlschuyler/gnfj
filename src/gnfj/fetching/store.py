"""The worker's own store: its fetch state (request counts, cursors, search hits), its
queue of fetched jobs not yet saved to Jobs (fetched, seen), and its inbox of scoring
requests (score_requests: guests at sign-in, Admin's Rescore, regular users in a round)."""


import json
import logging
from collections.abc import Iterable
from datetime import datetime
from typing import Any, NamedTuple

from gnfj.fetching.known import Known
from gnfj.fetching.sources import SourceRun
from gnfj.models import Listing
from gnfj.store import (
    _int,
    _now,
    _utc,
)

log = logging.getLogger(__name__)


CHUNK = 500  # rows written to the store at a time, each source's on its own


class RoundProgress(NamedTuple):
    """A fetch round's jobs: fetched so far, and of those scored, fitted and saved; and
    what it's doing (fetching, finishing)."""
    fetched: int
    scored: int
    fit: int
    saved: int
    stage: str = "fetching"


class WorkerStore:
    """The worker's tables and the SQL that writes them."""

    TABLES = [
        """
CREATE TABLE IF NOT EXISTS requests (
    -- HTTP requests fetch made, per source and calendar month ("2026-11", UTC): for sources
    -- whose plans limit requests a month
    source TEXT NOT NULL,
    month  TEXT NOT NULL,
    count  INTEGER NOT NULL,
    PRIMARY KEY (source, month)
)""",
        """
CREATE TABLE IF NOT EXISTS daily_requests (
    -- The same requests per UTC day ("2026-11-24"), for limits over the last few days
    source TEXT NOT NULL,
    day    TEXT NOT NULL,
    count  INTEGER NOT NULL,
    PRIMARY KEY (source, day)
)""",
        """
CREATE TABLE IF NOT EXISTS cursors (
    -- Where each search of a source got to, to resume there: the source's own JSON
    source TEXT NOT NULL,
    search TEXT NOT NULL,
    value  TEXT NOT NULL,
    PRIMARY KEY (source, search)
)""",
        """
CREATE TABLE IF NOT EXISTS search_hits (
    -- Which search (its cursor key) returned which job, when first and last, and how often:
    -- for working out what each search is worth
    source      TEXT NOT NULL,
    external_id TEXT NOT NULL,
    search      TEXT NOT NULL,
    country     TEXT NOT NULL,
    first_seen  TEXT NOT NULL,
    last_seen   TEXT NOT NULL,
    hits        INTEGER NOT NULL,
    PRIMARY KEY (source, external_id, search)
)""",
        """
CREATE TABLE IF NOT EXISTS fetched (
    -- The worker's queue of fetched jobs (pipeline.py), in its own store: each is kept from
    -- when it's fetched until it's saved to Jobs, so fetching (the expensive work) is never
    -- done again for it
    id          {id},
    source      TEXT NOT NULL,
    external_id TEXT NOT NULL,
    company     TEXT NOT NULL,
    title       TEXT NOT NULL,
    url         TEXT NOT NULL,
    description TEXT NOT NULL,
    location    TEXT NOT NULL,
    remote      INTEGER,
    posted_at   TEXT,
    queued_at   TEXT NOT NULL
)""",
        """
CREATE TABLE IF NOT EXISTS seen (
    -- Jobs a fetch round skipped as known (gnfj.known), still listed: their last_seen, for
    -- the pipeline's saving to set in Jobs. `by`: "external_id" or "url"
    source TEXT NOT NULL,
    by     TEXT NOT NULL,
    value  TEXT NOT NULL,
    at     TEXT NOT NULL
)""",
        """
CREATE TABLE IF NOT EXISTS score_requests (
    -- Users whose fits production asks to be worked out elsewhere (a new guest's: scoring
    -- every job is too much for it), and every regular user's in a fetch round: the
    -- pipeline (pipeline.py: gnfj worker, on the fetching machine) does them
    email        TEXT PRIMARY KEY,
    requested_at TEXT NOT NULL
)""",
        """
CREATE TABLE IF NOT EXISTS fetch_rounds (
    -- Each fetch round the worker ran (worker.py), times UTC. `requested_at`: the fetch
    -- time it was scheduled for, or when Admin's Fetch asked (`reason`: "scheduled" or
    -- "asked"), and `requested_by` the user who asked (NULL if scheduled); `outcome`:
    -- "done" or "failed", NULL while it runs (or if the worker stopped during it)
    id           {id},
    requested_at TEXT NOT NULL,
    requested_by TEXT,
    reason       TEXT NOT NULL,
    started_at   TEXT NOT NULL,
    finished_at  TEXT,
    outcome      TEXT
)""",
        """
CREATE TABLE IF NOT EXISTS stage_times (
    -- How long the pipeline's stages take (pipeline.py), a chunk of work a row, for
    -- comparing as they change: `stage` "scoring" (queued jobs' facts), "fitting" (fits
    -- worked out, every regular user's and requests'), "saving" (a source's jobs with their
    -- facts and fits), "saving fits" (a request's, for jobs already there), "marking seen"
    -- (jobs still listed); `source` for the last three's; `items` done in `seconds`
    -- (working, not waiting), ending at `ended_at` (UTC)
    stage    TEXT NOT NULL,
    source   TEXT,
    items    INTEGER NOT NULL,
    seconds  REAL NOT NULL,
    ended_at TEXT NOT NULL
)""",
        """
CREATE TABLE IF NOT EXISTS fetch_round_sources (
    -- Each source a fetch round ran: when it began and ended (UTC), the jobs it downloaded,
    -- and its error, if it failed
    round_id    INTEGER NOT NULL REFERENCES fetch_rounds (id),
    source      TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    jobs        INTEGER NOT NULL,
    error       TEXT,
    PRIMARY KEY (round_id, source)
)"""
    ]

    # A fetch round's requests: its jobs fetched so far (with those already queued when it
    # began), scored, fitted and saved to Jobs; NULL: not a round's (a guest's, Rescore's)
    ADDED = {"score_requests": [("round_fetched", "INTEGER"), ("round_saved", "INTEGER"),
                                ("round_scored", "INTEGER"), ("round_fit", "INTEGER"),
                                # "fetching", then "finishing" (fetching done: the jobs it
                                # skipped as known marked still listed, the request closed)
                                ("round_stage", "TEXT")],
             # A failed run's flare dismissed, and by whom (source_failures); NULL: not
             "fetch_round_sources": [("dismissed_by", "TEXT")]}

    def queue_fetched(self, listings: list[Listing]) -> int:
        """The worker's store: fetched jobs into its queue (fetched), as they come. Returns
        how many."""
        now = _now()
        with self._tx():
            self._exec_many(
                "INSERT INTO fetched (source, external_id, company, title, url, description, "
                "location, remote, posted_at, queued_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [(li.source, li.external_id, li.company, li.title, li.url, li.description,
                  li.location, _int(li.remote), _utc(li.posted_at), now) for li in listings])
        return len(listings)

    def fetched_after(self, after: int, limit: int) -> list[tuple[int, Listing]]:
        """The worker's store: queued jobs past queue id `after`, oldest first."""
        return [(r["id"], Listing(
            r["source"], r["external_id"], r["company"], r["title"], r["url"],
            r["description"], r["location"],
            None if r["remote"] is None else bool(r["remote"]),
            datetime.fromisoformat(r["posted_at"]) if r["posted_at"] else None))
            for r in self._exec("SELECT * FROM fetched WHERE id > ? ORDER BY id LIMIT ?",
                                (after, limit))]

    def queued(self) -> int:
        """The worker's store: how many fetched jobs wait to be saved to Jobs."""
        return self._exec("SELECT COUNT(*) AS n FROM fetched").fetchone()["n"]

    def known_queued(self, sources: Iterable[str]) -> dict[str, Known]:
        """The worker's store: per source, the jobs queued and not saved yet (fetched since
        Jobs last had them), so a fetch round skips them too."""
        out = {name: Known() for name in sources}
        for r in self._exec("SELECT source, external_id, url FROM fetched"):
            if k := out.get(r["source"]):
                k.ids.add(r["external_id"])
                k.urls.add(r["url"])
        return out

    def dequeue(self, ids: list[int]) -> None:
        """The worker's store: these queued jobs, saved to Jobs, off the queue."""
        with self._tx():
            self._exec_many("DELETE FROM fetched WHERE id = ?", [(i,) for i in ids])

    def queue_seen(self, known: dict[str, Known]) -> None:
        """The worker's store: the known jobs a fetch round skipped, as still listed now:
        each source's in chunks of its own (CHUNK), each committed on its own."""
        now = _now()
        for source, k in known.items():
            rows = [(source, by, v, now) for by, values in (("external_id", k.seen_ids),
                                                            ("url", k.seen_urls))
                    for v in values]
            for i in range(0, len(rows), CHUNK):
                with self._tx():
                    self._exec_many("INSERT INTO seen (source, by, value, at) "
                                    "VALUES (?, ?, ?, ?)", rows[i:i + CHUNK])

    def take_seen(self) -> list[tuple[str, str, str, str]]:
        """The worker's store: the still-listed jobs queued (queue_seen), taken off it."""
        with self._tx():
            rows = [(r["source"], r["by"], r["value"], r["at"])
                    for r in self._exec("SELECT source, by, value, at FROM seen")]
            self._exec("DELETE FROM seen")
        return rows

    def add_requests(self, counts: dict[str, int]) -> None:
        """Add a fetch's HTTP requests per source to this month's and today's."""
        now = _now()
        with self._tx():
            for table, col, when in (("requests", "month", now[:7]),
                                     ("daily_requests", "day", now[:10])):
                self._exec_many(
                    f"INSERT INTO {table} (source, {col}, count) VALUES (?, ?, ?) "
                    f"ON CONFLICT (source, {col}) DO UPDATE SET count = {table}.count + "
                    "excluded.count", [(src, when, n) for src, n in counts.items() if n])

    def cursors(self, sources: Iterable[str]) -> dict[str, dict[str, Any]]:
        """Per source, where each of its searches got to (gnfj.cursors)."""
        out: dict[str, dict[str, Any]] = {name: {} for name in sources}
        for r in self._exec("SELECT source, search, value FROM cursors"):
            if (mine := out.get(r["source"])) is not None:
                mine[r["search"]] = json.loads(r["value"])
        return out

    def save_cursors(self, cursors: dict[str, dict[str, Any]]) -> None:
        with self._tx():
            self._exec_many(
                "INSERT INTO cursors (source, search, value) VALUES (?, ?, ?) "
                "ON CONFLICT (source, search) DO UPDATE SET value = excluded.value",
                # list(): sources add to them from their own threads as this runs
                [(src, key, json.dumps(v)) for src, mine in list(cursors.items())
                 for key, v in list(mine.items())])

    def save_hits(self, rows: list[tuple[str, str, str, str]]) -> None:
        """Record (source, external_id, search, country) hits (gnfj.hits): new ones added,
        seen ones counted again; each source's in chunks of its own (CHUNK), each committed
        on its own."""
        now = _now()
        by_source: dict[str, list[tuple[Any, ...]]] = {}
        for r in rows:
            by_source.setdefault(r[0], []).append((*r, now, now))
        for mine in by_source.values():
            for i in range(0, len(mine), CHUNK):
                with self._tx():
                    self._exec_many(
                        "INSERT INTO search_hits (source, external_id, search, country, "
                        "first_seen, last_seen, hits) VALUES (?, ?, ?, ?, ?, ?, 1) "
                        "ON CONFLICT (source, external_id, search) DO UPDATE SET "
                        "last_seen = excluded.last_seen, hits = search_hits.hits + 1",
                        mine[i:i + CHUNK])

    def requests_by_day(self, since: str) -> dict[str, dict[str, int]]:
        """Each source's requests per UTC day, from `since` ("2026-11-24") on."""
        out: dict[str, dict[str, int]] = {}
        for r in self._exec("SELECT source, day, count FROM daily_requests WHERE day >= ?",
                            (since,)):
            out.setdefault(r["source"], {})[r["day"]] = r["count"]
        return out

    def requests_this_month(self) -> dict[str, int]:
        rows = self._exec("SELECT source, count FROM requests WHERE month = ?", (_now()[:7],))
        return {r["source"]: r["count"] for r in rows}

    def add_score_request(self, email: str) -> None:
        """Ask for `email`'s fits to be worked out (pipeline.Pipeline)."""
        with self._tx():
            self._exec("INSERT INTO score_requests (email, requested_at) VALUES (?, ?) "
                       "ON CONFLICT (email) DO NOTHING", (email, _now()))

    def start_round_requests(self, emails: Iterable[str], queued: int) -> None:
        """A fetch round's scoring requests, one per regular user (`emails`): its counts
        from 0 saved of the `queued` jobs already waiting (round_progress), a request still
        open from before reset."""
        now = _now()
        with self._tx():
            self._exec_many(
                "INSERT INTO score_requests (email, requested_at, round_fetched, round_scored, "
                "round_fit, round_saved, round_stage) VALUES (?, ?, ?, 0, 0, 0, 'fetching') "
                "ON CONFLICT (email) DO UPDATE SET round_fetched = excluded.round_fetched, "
                "round_scored = 0, round_fit = 0, round_saved = 0, round_stage = 'fetching'",
                [(e, now, queued) for e in emails])

    def count_round(self, fetched: int = 0, scored: int = 0, fit: int = 0,
                    saved: int = 0) -> None:
        """A round's jobs fetched (queued), scored, fitted and saved to Jobs, onto its
        requests' counts."""
        with self._tx():
            self._exec("UPDATE score_requests SET round_fetched = round_fetched + ?, "
                       "round_scored = round_scored + ?, round_fit = round_fit + ?, "
                       "round_saved = round_saved + ? WHERE round_fetched IS NOT NULL",
                       (fetched, scored, fit, saved))

    def round_stage(self, stage: str) -> None:
        """A round's requests: what it's doing now ("fetching", "finishing")."""
        with self._tx():
            self._exec("UPDATE score_requests SET round_stage = ? "
                       "WHERE round_fetched IS NOT NULL", (stage,))

    def round_progress(self, email: str) -> RoundProgress | None:
        """`email`'s fetch round: its jobs fetched so far, and how many of them are scored,
        fitted and saved (each at most the stage before's: a stage that failed does its
        jobs again); None if their request isn't a round's."""
        r = self._exec("SELECT round_fetched, round_scored, round_fit, round_saved, round_stage "
                       "FROM score_requests WHERE email = ? AND round_fetched IS NOT NULL",
                       (email,)).fetchone()
        if not r:
            return None
        fetched = r["round_fetched"]
        scored = min(r["round_scored"] or 0, fetched)
        fit = min(r["round_fit"] or 0, scored)
        return RoundProgress(fetched, scored, fit, min(r["round_saved"], fit),
                             r["round_stage"] or "fetching")

    def score_requests_in_progress(self) -> list[dict[str, Any]]:
        """Each scoring request (Admin): the user, the name they gave and when it was asked for
        (requested_at, ISO, UTC), the oldest first. How far each has got: scoring_progress."""
        return [dict(r) for r in self._exec(
            "SELECT r.email, u.display_name AS name, r.requested_at "
            "FROM score_requests r LEFT JOIN users u ON u.email = r.email "
            "ORDER BY r.requested_at, r.email").fetchall()]

    def score_requests(self) -> list[str]:
        """The users with a scoring request, the oldest request first."""
        return [r["email"] for r in self._exec(
            "SELECT email FROM score_requests ORDER BY requested_at, email")]

    def next_score_request(self) -> str | None:
        """The user of the oldest scoring request, or None."""
        r = self._exec("SELECT email FROM score_requests ORDER BY requested_at, email").fetchone()
        return r["email"] if r else None

    def score_requested(self, email: str) -> bool:
        return self._exec("SELECT 1 FROM score_requests WHERE email = ?",
                          (email,)).fetchone() is not None

    def finish_score_request(self, email: str) -> None:
        with self._tx():
            self._exec("DELETE FROM score_requests WHERE email = ?", (email,))

    def add_stage_time(self, stage: str, items: int, seconds: float,
                       source: str | None = None) -> None:
        """A chunk of a pipeline stage's work: how many items, in how many seconds."""
        with self._tx():
            self._exec("INSERT INTO stage_times (stage, source, items, seconds, ended_at) "
                       "VALUES (?, ?, ?, ?, ?)", (stage, source, items, round(seconds, 4), _now()))

    def stage_times(self) -> list[dict[str, Any]]:
        """Every stage_times row, the oldest first."""
        return [dict(r) for r in self._exec(
            "SELECT stage, source, items, seconds, ended_at FROM stage_times "
            "ORDER BY ended_at, stage")]

    def start_fetch_round(self, requested_at: str, requested_by: str | None, reason: str,
                          started_at: str) -> int:
        """A fetch round begun (times UTC ISO): its id, for finish_fetch_round."""
        with self._tx():
            return self._exec(
                "INSERT INTO fetch_rounds (requested_at, requested_by, reason, started_at) "
                "VALUES (?, ?, ?, ?) RETURNING id",
                (requested_at, requested_by, reason, started_at)).fetchone()["id"]

    def finish_fetch_round(self, round_id: int, finished_at: str, outcome: str,
                           runs: dict[str, SourceRun] | None = None) -> None:
        """A fetch round ended, with each source's run (sources.SourceRun)."""
        with self._tx():
            self._exec("UPDATE fetch_rounds SET finished_at = ?, outcome = ? WHERE id = ?",
                       (finished_at, outcome, round_id))
            self._exec_many(
                "INSERT INTO fetch_round_sources (round_id, source, started_at, finished_at, "
                "jobs, error) VALUES (?, ?, ?, ?, ?, ?)",
                [(round_id, name, r.started_at, r.finished_at, r.jobs, r.error)
                 for name, r in sorted((runs or {}).items())])

    def source_failures(self) -> list[dict[str, Any]]:
        """Each source failing now: its runs since it last succeeded all failed, and none of
        them was dismissed (dismiss_source_failure). Each: source, error (the newest run's),
        since (the first failed run's started_at, UTC ISO), rounds (failed runs); by source."""
        rows = self._exec(
            "SELECT f.source, f.started_at, f.error, f.dismissed_by FROM fetch_round_sources f "
            "WHERE f.round_id > COALESCE((SELECT MAX(o.round_id) FROM fetch_round_sources o "
            "WHERE o.source = f.source AND o.error IS NULL), 0) "
            "ORDER BY f.source, f.round_id").fetchall()
        streaks: dict[str, list[Any]] = {}
        for r in rows:
            streaks.setdefault(r["source"], []).append(r)
        return [{"source": name, "error": runs[-1]["error"], "since": runs[0]["started_at"],
                 "rounds": len(runs)}
                for name, runs in streaks.items()
                if not any(r["dismissed_by"] for r in runs)]

    def dismiss_source_failure(self, source: str, user: str) -> None:
        """The source's failed runs so far dismissed: its flare is gone till it fails again
        after succeeding."""
        with self._tx():
            self._exec("UPDATE fetch_round_sources SET dismissed_by = ? WHERE source = ? "
                       "AND error IS NOT NULL AND dismissed_by IS NULL", (user, source))

    def prune_history(self, before: str) -> dict[str, int]:
        """Delete the worker's history from before `before` (UTC ISO): search hits last seen,
        stage times ended, fetch rounds (with their sources' runs) started, and request
        counts of days and months, before then. Not its queue, cursors or scoring requests.
        Returns each table's rows deleted."""
        old_rounds = "SELECT id FROM fetch_rounds WHERE started_at < ?"
        deletes = [("search_hits", "last_seen < ?", before),
                   ("stage_times", "ended_at < ?", before),
                   ("fetch_round_sources", f"round_id IN ({old_rounds})", before),
                   ("fetch_rounds", "started_at < ?", before),
                   ("daily_requests", "day < ?", before[:10]),
                   ("requests", "month < ?", before[:7])]
        counts = {}
        for table, where, arg in deletes:
            with self._tx():
                counts[table] = self._exec(f"DELETE FROM {table} WHERE {where}", (arg,)).rowcount
        return counts

    def fetch_round_history(self, limit: int = 50) -> list[dict[str, Any]]:
        """The latest fetch rounds, newest first, each with its sources' runs ("sources")."""
        rounds = [dict(r) for r in self._exec(
            "SELECT * FROM fetch_rounds ORDER BY id DESC LIMIT ?", (limit,))]
        for r in rounds:
            r["sources"] = [dict(s) for s in self._exec(
                "SELECT source, started_at, finished_at, jobs, error FROM fetch_round_sources "
                "WHERE round_id = ? ORDER BY source", (r["id"],))]
        return rounds
