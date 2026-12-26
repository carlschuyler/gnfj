"""Jobs: the one store of jobs, their facts (scores) and each user's fits. Saved by the
worker's pipeline (its only writer of jobs); read by the web app."""


import json
import logging
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from gnfj.errors import UserError
from gnfj.fetching.known import REFRESH_DAYS, Known
from gnfj.models import DEFAULT_INCLUDE, FLAGS, Job, JobScore, Listing
from gnfj.store import (
    AGE,
    FIT_COLUMNS,
    FROM,
    JOB_SELECT,
    LOCATION_ALIASES,
    SCORE_COLUMNS,
    SORTS,
    Counts,
    Kept,
    _flag,
    _from_args,
    _int,
    _like_literal,
    _now,
    _nulls_last,
    _row_to_job,
    _sources_sql,
    _upsert_score_sql,
    _utc,
)
from gnfj.userprefs import MatchConfig, rules_key

log = logging.getLogger(__name__)


UPSERT_ROWS = 500  # jobs inserted or refreshed by one statement
PRUNE_DAYS = 30  # gnfj prune: jobs no source has listed for this many days are deleted
PRUNE_ROWS = 500  # jobs deleted by one transaction

# A job prune_jobs deletes: not listed since the parameter (last_seen, UTC ISO), and in no one's
# My Jobs (applications refer to jobs by key, not id)
PRUNABLE = ("j.last_seen < ? AND NOT EXISTS (SELECT 1 FROM applications a "
            "WHERE a.job_source = j.source AND a.job_external_id = j.external_id)")


class Jobs:
    """Jobs' tables and the SQL that writes them."""

    TABLES = [
        """
CREATE TABLE IF NOT EXISTS jobs (
    id          {id},
    source      TEXT NOT NULL,
    external_id TEXT NOT NULL,
    company     TEXT NOT NULL,
    title       TEXT NOT NULL,
    url         TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    location    TEXT NOT NULL DEFAULT '',
    remote      INTEGER,
    posted_at   TEXT,
    first_seen  TEXT NOT NULL,
    last_seen   TEXT NOT NULL,
    fetched_at  TEXT,  -- when title, description etc. were last refreshed
    status      TEXT NOT NULL DEFAULT 'new',
    UNIQUE (source, external_id)
)""",
        """
CREATE TABLE IF NOT EXISTS scores (
    job_id    INTEGER PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
    score     INTEGER NOT NULL,
    verdict   TEXT NOT NULL,
    work_mode TEXT,
    salary    TEXT,
    home      INTEGER,
    remote_us INTEGER,
    clearance INTEGER,
    level     TEXT,     -- experience level (classify.LEVELS), "" for none
    level_guessed INTEGER,  -- 1: from the years of experience asked, not the title
    level_why TEXT,     -- what decided it, for showing
    pay_min   REAL,
    pay_max   REAL,
    pay_period TEXT,
    summary   TEXT NOT NULL,
    pros      TEXT NOT NULL,
    cons      TEXT NOT NULL,
    model     TEXT NOT NULL,
    scored_at TEXT NOT NULL
)""",
        """
CREATE TABLE IF NOT EXISTS fits (
    -- Each user's fit for a job, from their preferences; the job's facts are in scores
    email     TEXT NOT NULL,
    job_id    INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    score     INTEGER NOT NULL,
    verdict   TEXT NOT NULL,
    home      INTEGER NOT NULL,
    summary   TEXT NOT NULL,
    pros      TEXT NOT NULL,
    cons      TEXT NOT NULL,
    model     TEXT NOT NULL,
    scored_at TEXT NOT NULL,
    relocate  INTEGER NOT NULL DEFAULT 0,  -- in one of the user's Relocate places
    PRIMARY KEY (email, job_id)
)""",
    ]
    # Made after the added columns (ADDED), which they may index
    INDEXES = [
        # The Freshness filter's: a job's age, by posting date, else when first seen
        'CREATE INDEX IF NOT EXISTS jobs_age ON jobs ((COALESCE(posted_at, first_seen)))',
        # A user's jobs at or above a score (the job list's Score filter): the few fits that pass,
        # not every job's checked one by one
        'CREATE INDEX IF NOT EXISTS fits_score ON fits (email, score)',
        # The newest jobs first (a new guest's first jobs to score: newest_unscored)
        'CREATE INDEX IF NOT EXISTS jobs_first_seen ON jobs (first_seen)',
        # A user's fits by the rules they were worked out under: counted (scoring progress,
        # stale fits) from the index alone, not by reading every fit of theirs
        'CREATE INDEX IF NOT EXISTS fits_rules ON fits (email, rules)',
        # A source's job by its URL (mark_seen, for sources known by URL: Workday): looked
        # up, not each of the source's jobs read
        'CREATE INDEX IF NOT EXISTS jobs_url ON jobs (source, url)',
        # A job's fits (prune_jobs: a job deleted deletes its fits, ON DELETE CASCADE): found,
        # not every fit read for each job
        'CREATE INDEX IF NOT EXISTS fits_job ON fits (job_id)',
    ]

    ADDED = {"scores": [("work_mode", "TEXT"), ("salary", "TEXT"), ("home", "INTEGER"),
                        ("remote_us", "INTEGER"), ("pay_min", "REAL"), ("pay_max", "REAL"),
                        ("pay_period", "TEXT"), ("clearance", "INTEGER"),  # NULL: score again
                        ("level", "TEXT"), ("level_guessed", "INTEGER"),
                        ("level_why", "TEXT")],
             "jobs": [("fetched_at", "TEXT")],  # NULL: stale, fetch the details again
             "fits": [("relocate", "INTEGER NOT NULL DEFAULT 0"),  # 0 until scored again
                      # userprefs.rules_key of the rules it was worked out under; "": not known
                      # (from before, or another way), so never copied (copy_fits)
                      ("rules", "TEXT NOT NULL DEFAULT ''")]}

    def _part_opened(self) -> None:
        self._sources, self._days = Kept(self._read_sources), Kept(self._read_days)

    def upsert_listings(self, listings: Iterable[Listing]) -> int:
        """Insert new listings, refresh existing ones. Returns count of new rows."""
        return self.upsert_jobs(listings, count_new=True)[1]

    def upsert_jobs(self, listings: Iterable[Listing], count_new: bool = False
                    ) -> tuple[dict[tuple[str, str], int], int]:
        """Insert new listings, refresh existing ones (title, url, description, location,
        remote, last_seen, fetched_at), UPSERT_ROWS a statement: one round trip each, the
        ids coming back with it (RETURNING). Returns each (source, external id)'s job id, and
        (count_new) how many were new: one more statement a part, to see which were there
        already. A key given twice: its last listing."""
        now = _now()
        by_key = {(li.source, li.external_id): li for li in listings}
        rows = list(by_key.values())
        ids: dict[tuple[str, str], int] = {}
        new = 0
        with self._tx():
            for i in range(0, len(rows), UPSERT_ROWS):
                part = rows[i:i + UPSERT_ROWS]
                if count_new:
                    new += len(part) - len(self._existing(part))
                values = ", ".join(["(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"] * len(part))
                args = [v for li in part for v in (
                    li.source, li.external_id, li.company, li.title, li.url, li.description,
                    li.location, _int(li.remote), _utc(li.posted_at), now, now, now)]
                for r in self._exec(
                        "INSERT INTO jobs (source, external_id, company, title, url, description, "
                        "location, remote, posted_at, first_seen, last_seen, fetched_at) "
                        f"VALUES {values} ON CONFLICT (source, external_id) DO UPDATE SET "
                        "title = excluded.title, url = excluded.url, "
                        "description = excluded.description, location = excluded.location, "
                        "remote = excluded.remote, last_seen = excluded.last_seen, "
                        "fetched_at = excluded.fetched_at "
                        "RETURNING id, source, external_id", args).fetchall():
                    ids[(r["source"], r["external_id"])] = r["id"]
        if new or not count_new:  # perhaps a source or company not seen before
            self._sources.clear()
            self._days.clear()
        return ids, new

    def _existing(self, part: list[Listing]) -> set[tuple[str, str]]:
        """Which of these listings' keys are in jobs already."""
        wanted = {(li.source, li.external_id) for li in part}
        ext = sorted({e for _, e in wanted})
        return {key for r in self._exec(
                    "SELECT source, external_id FROM jobs WHERE external_id IN "
                    f"({', '.join('?' * len(ext))})", ext)
                if (key := (r["source"], r["external_id"])) in wanted}

    def known(self, sources: Iterable[str]) -> dict[str, Known]:
        """Per source, the jobs whose details were fetched in the last REFRESH_DAYS."""
        cutoff = (datetime.now(UTC) - timedelta(days=REFRESH_DAYS)).isoformat(timespec="seconds")
        out = {name: Known() for name in sources}
        rows = self._exec(
            "SELECT source, external_id, url FROM jobs WHERE fetched_at >= ?", (cutoff,))
        for r in rows:
            if k := out.get(r["source"]):
                k.ids.add(r["external_id"])
                k.urls.add(r["url"])
        return out

    def mark_seen(self, rows: list[tuple[str, str, str, str]]) -> None:
        """Jobs: these still listed as of their time (take_seen's rows)."""
        with self._tx():
            for by in ("external_id", "url"):
                self._exec_many(f"UPDATE jobs SET last_seen = ? WHERE source = ? AND {by} = ? "
                                "AND last_seen < ?",
                                [(at, s, v, at) for s, b, v, at in rows if b == by])

    def prune_jobs(self, before: str) -> int:
        """Delete the jobs no source has listed since `before` (UTC ISO), except those in
        someone's My Jobs, with what's theirs (scores, fits, flags, review samples: ON DELETE
        CASCADE), PRUNE_ROWS a transaction, each checked again as it goes (one listed or
        saved meanwhile stays). Returns how many."""
        ids = [r["id"] for r in self._exec(
            f"SELECT j.id FROM jobs j WHERE {PRUNABLE} ORDER BY j.id", (before,))]
        n = 0
        for i in range(0, len(ids), PRUNE_ROWS):
            part = ids[i:i + PRUNE_ROWS]
            with self._tx():
                n += self._exec(
                    f"DELETE FROM jobs AS j WHERE j.id IN ({', '.join('?' * len(part))}) "
                    f"AND {PRUNABLE}", [*part, before]).rowcount
        if n:
            self._sources.clear()
            self._days.clear()
        return n

    def jobs(self, *, user: str = "", limit: int = 500, offset: int = 0, sort: str = "",
             **filters: Any) -> list[Job]:
        """Jobs matching the filters (see _where), a page at a time: by `sort`, then best
        first. `sort` is SORTS keys, comma-separated, "-" first for descending: every sort
        the user made, the latest first. Ordering by all of them in that order gives what
        stably sorting by each in turn would: ties keep the earlier order. Jobs without a
        sort's value come last for it. Fit and status are `user`'s."""
        where, args = self._where(**filters)
        order = []
        for key in sort.split(","):
            if (by := SORTS.get(key.removeprefix("-"))) is not None:
                order += [_nulls_last(by), f"{by} {'DESC' if key.startswith('-') else 'ASC'}"]
        order += [_nulls_last("f.score"), "f.score DESC", "j.first_seen DESC"]
        sql = JOB_SELECT + where + f" ORDER BY {', '.join(order)} LIMIT ? OFFSET ?"
        return [_row_to_job(r) for r in self._exec(sql, [*_from_args(user), *args, limit, offset])]

    def unscored_ids(self, user: str, limit: int | None = None) -> list[int]:
        """The jobs `user` has no fit for under their rules now (none, or one from rules
        they've since changed: stale), newest posted first (AGE: else first found), all or
        the first `limit`. Worked out here from two plain reads, the user's fitted job ids
        (fits_pkey) and the job ids newest first (jobs_age), not by one query joining them:
        Postgres planned that join as every job checked against every fit of the user's
        (expecting a new user to have about one), which ran for minutes once they had
        thousands."""
        have = {r["job_id"] for r in self._exec(
            "SELECT job_id FROM fits WHERE email = ? AND rules = ?",
            (user, rules_key(self.match(user))))}
        since = self.guest_since(user) or ""  # a guest's: only the last GUEST_JOB_DAYS'
        if limit is None:  # every job read straight through, sorted here: faster than in
            # index order, which on a small database reads the table a row at a time
            rows = self._exec(f"SELECT j.id, {AGE} AS age FROM jobs j").fetchall()
            return [r["id"] for r in sorted(rows, key=lambda r: (r["age"], r["id"]),
                                            reverse=True)
                    if r["id"] not in have and r["age"] >= since]
        newest = f"SELECT j.id FROM jobs j WHERE {AGE} >= ? ORDER BY {AGE} DESC, j.id DESC"
        out: list[int] = []
        offset, page = 0, max(limit + len(have), 1000)  # pages growing till there are enough
        while True:
            ids = [r["id"] for r in self._exec(newest + " LIMIT ? OFFSET ?",
                                               (since, page, offset))]
            out += [i for i in ids if i not in have]
            if len(out) >= limit or len(ids) < page:
                return out[:limit]
            offset, page = offset + page, page * 2

    def newest_unscored(self, user: str, limit: int | None = None) -> list[Job]:
        """The jobs `user` has no fit for (unscored_ids), newest posted first."""
        return self.jobs_by_ids(self.unscored_ids(user, limit), user)

    def jobs_without_facts(self, limit: int) -> list[Job]:
        """Up to `limit` jobs with no facts (no scores row: imported, not yet scored). Their
        ids first, by the scores key alone, then those jobs: not the job list's query, whose
        joins and sort over every job take seconds on production."""
        ids = [r["id"] for r in self._exec(
            "SELECT j.id FROM jobs j WHERE NOT EXISTS "
            "(SELECT 1 FROM scores s WHERE s.job_id = j.id) LIMIT ?", (limit,))]
        return self.jobs_by_ids(ids) if ids else []

    def jobs_by_ids(self, ids: list[int], user: str = "") -> list[Job]:
        """These jobs, in this order (those that are gone left out), with `user`'s fit."""
        jobs: dict[int, Job] = {}
        for i in range(0, len(ids), 1000):
            chunk = ids[i:i + 1000]
            jobs.update((r["id"], _row_to_job(r)) for r in self._exec(
                JOB_SELECT + f" WHERE j.id IN ({', '.join('?' * len(chunk))})",
                (*_from_args(user), *chunk)))
        return [jobs[i] for i in ids if i in jobs]

    def counts_by_source(self, *, user: str = "", **filters: Any) -> dict[str, int]:
        """How many jobs matching the filters each source has."""
        where, args = self._where(**filters)
        sql = "SELECT j.source, COUNT(*) AS n" + FROM + where + " GROUP BY j.source"
        return {r["source"]: r["n"] for r in self._exec(sql, [*_from_args(user), *args])}

    def companies(self, *, user: str = "", **filters: Any) -> list[tuple[str, int]]:
        """Each company among the jobs matching the filters, with its job count, by name."""
        where, args = self._where(**filters)
        sql = ("SELECT j.company, COUNT(*) AS n" + FROM + where
               + " GROUP BY j.company ORDER BY LOWER(j.company), j.company")
        return [(r["company"], r["n"]) for r in self._exec(sql, [*_from_args(user), *args])]

    def counts(self, *, user: str = "", company: list[str] | None = None,
               source: list[str] | str = "", **filters: Any) -> "Counts":
        """In one query: how many jobs match the filters, and per company and per source how
        many match the rest (the company filter left out for the one, the source filter for
        the other), for the list's Only this / Hide."""
        where, args = self._where(**filters)
        company_ok, c_args = (f"j.company IN ({', '.join('?' * len(company))})", list(company)
                              ) if company else ("1 = 1", [])
        sources = [source] if isinstance(source, str) and source else list(source or [])
        source_ok, s_args = _sources_sql(sources) if sources else ("1 = 1", [])
        sql = (f"SELECT j.company, j.source, CASE WHEN {company_ok} THEN 1 ELSE 0 END AS c_ok, "
               f"CASE WHEN {source_ok} THEN 1 ELSE 0 END AS s_ok, COUNT(*) AS n" + FROM + where
               + " GROUP BY 1, 2, 3, 4")
        out = Counts()
        for r in self._exec(sql, [*c_args, *s_args, *_from_args(user), *args]):
            if r["c_ok"] and r["s_ok"]:
                out.total += r["n"]
            if r["s_ok"]:
                out.companies[r["company"]] = out.companies.get(r["company"], 0) + r["n"]
            if r["c_ok"]:
                out.sources[r["source"]] = out.sources.get(r["source"], 0) + r["n"]
        return out

    def count_jobs(self, *, user: str = "", **filters: Any) -> int:
        where, args = self._where(**filters)
        sql = "SELECT COUNT(*) AS n" + FROM + where
        return self._exec(sql, [*_from_args(user), *args]).fetchone()["n"]

    def _where(
        self,
        *,
        q: str = "",
        min_score: int | None = None,
        max_score: int | None = None,  # below this
        source: list[str] | str = "",  # one or several; empty means all
        company: list[str] | None = None,  # one of these; empty means any
        not_source: list[str] | None = None,  # none of these (unseen sources: never shown)
        # Hidden jobs: from these companies or sources (Preferences' hidden ones), and with
        # hidden_clearance, ones that require a clearance (unless opted in)
        hidden_company: list[str] | None = None,
        hidden_source: list[str] | None = None,
        hidden_clearance: bool = False,
        # The kinds of job shown (INCLUDES), any of: "other" (not hidden, no flag), "saved",
        # "applied", "unwanted" (the user's flags) and "hidden" (above). A job is shown if
        # it's of any kind included, whatever its other kinds. None: DEFAULT_INCLUDE.
        include: list[str] | None = None,
        every: bool = False,  # every job, whatever its kinds (scoring)
        # "only" (remote open to the US), "local" (home, on site or hybrid), "home" (either).
        # From scoring: every job is assumed scored (AGENTS.md).
        remote: str = "",
        # where, any of: "local", "remote", "relocate" (the Location filter); empty: any.
        # `remote`'s values are the ones before these: "only", "local", "home".
        location: list[str] | None = None,
        # with "local" or "home": also local jobs whose listing doesn't say on site, hybrid or
        # remote (work mode "unknown")
        unspecified: bool = False,
        max_age_days: int | None = None,  # by posting date, else when first seen
        # any of these levels (classify.LEVELS, "unspecified" for none); empty means any
        level: list[str] | None = None,
        pay: str = "",  # "hourly" (a pay rate per hour found when scoring), "not-hourly"
        # pay overlapping this range: per hour for "hourly", else per year (hours: 2080/year)
        pay_min: float | None = None,
        pay_max: float | None = None,
        unscored: bool = False,  # no fit yet (for the user)
        scored: bool = False,  # a fit already (a new guest's, while the rest are scored)
        no_facts: bool = False,  # no facts yet
    ) -> tuple[str, list[Any]]:
        """The WHERE clause (with its leading space, or "") and its arguments."""
        where, args = [], []
        if q:  # LOWER: Postgres LIKE is case-sensitive
            where.append("(LOWER(j.title) LIKE ? OR LOWER(j.company) LIKE ? "
                         "OR LOWER(j.description) LIKE ?)")
            args += [f"%{q.lower()}%"] * 3
        if min_score is not None:
            where.append("f.score >= ?")
            args.append(min_score)
        if max_score is not None:
            where.append("f.score < ?")
            args.append(max_score)
        if company:
            where.append(f"j.company IN ({', '.join('?' * len(company))})")
            args += company
        if not_source:
            sql, more = _sources_sql(not_source)
            where.append(f"NOT {sql}")
            args += more
        if sources := [source] if isinstance(source, str) and source else list(source or []):
            sql, more = _sources_sql(sources)
            where.append(sql)
            args += more
        if not every:
            hidden, h_args = ["1 = 0"], []  # none, if nothing's hidden
            if hidden_company:
                hidden.append(f"j.company IN ({', '.join('?' * len(hidden_company))})")
                h_args += hidden_company
            if hidden_source:
                sql, more = _sources_sql(hidden_source)
                hidden.append(sql)
                h_args += more
            if hidden_clearance:
                hidden.append("COALESCE(s.clearance, 0) = 1")  # NULL: from before it was noted
            is_hidden = f"({' OR '.join(hidden)})"
            kinds, k_args = [], []
            for kind in DEFAULT_INCLUDE if include is None else include:
                if kind == "other":
                    kinds.append(f"(NOT {is_hidden} AND "
                                 + " AND ".join(f"{_flag(f)} = 0" for f in FLAGS) + ")")
                    k_args += h_args
                elif kind == "hidden":
                    kinds.append(is_hidden)
                    k_args += h_args
                elif kind in FLAGS:
                    kinds.append(f"{_flag(kind)} = 1")
            where.append(f"({' OR '.join(kinds) or '1 = 0'})")
            args += k_args
        if kinds := [k for k in (location or LOCATION_ALIASES.get(remote, []))
                     if k in ("local", "remote", "relocate")]:
            # Remote: remote work open to the US (limited to other countries doesn't count).
            # Local: in the user's home places, on site or hybrid (or, asked for, not saying),
            # and with Remote, a local remote job too. Relocate: in a place they'd move to, on
            # site or hybrid (or not saying, asked for).
            modes = ["onsite", "hybrid", *(["unknown"] if unspecified else [])]
            def in_(column: str, more: list[str]) -> str:
                return (f"(f.{column} = 1 AND s.work_mode IN "
                        f"({', '.join(repr(m) for m in modes + more)}))")
            either = (["s.remote_us = 1"] if "remote" in kinds else []) + \
                ([in_("home", ["remote"] if "remote" in kinds else [])]
                 if "local" in kinds else []) + \
                ([in_("relocate", [])] if "relocate" in kinds else [])
            where.append(f"({' OR '.join(either)})")
        if level:
            either = []
            if named := [lv for lv in level if lv != "unspecified"]:
                either.append(f"s.level IN ({', '.join('?' * len(named))})")
                args += named
            if "unspecified" in level:
                either.append("COALESCE(s.level, '') = ''")
            where.append(f"({' OR '.join(either)})")
        if max_age_days is not None:
            cutoff = datetime.now(UTC) - timedelta(days=max_age_days)
            where.append("COALESCE(j.posted_at, j.first_seen) >= ?")
            args.append(cutoff.isoformat(timespec="seconds"))
        if pay in ("hourly", "not-hourly"):  # pattern as an argument: psycopg reads % in SQL
            hourly = "COALESCE(s.salary LIKE ?, FALSE)"
            where.append(hourly if pay == "hourly" else f"NOT {hourly}")
            args.append("%/hr")
        if pay_min is not None or pay_max is not None:
            per = ("1" if pay == "hourly"
                   else "CASE s.pay_period WHEN 'hr' THEN 2080 WHEN 'mo' THEN 12 ELSE 1 END")
            if pay_min is not None:
                where.append(f"s.pay_max * {per} >= ?")
                args.append(pay_min)
            if pay_max is not None:
                where.append(f"s.pay_min * {per} <= ?")
                args.append(pay_max)
        if unscored:
            where.append("f.job_id IS NULL")
        if scored:
            where.append("f.job_id IS NOT NULL")
        if no_facts:
            where.append("s.job_id IS NULL")
        return (" WHERE " + " AND ".join(where) if where else ""), args

    def job(self, job_id: int, user: str = "") -> Job | None:
        row = self._exec(JOB_SELECT + " WHERE j.id = ?", (*_from_args(user), job_id)).fetchone()
        return _row_to_job(row) if row else None

    def _read_sources(self) -> list[Any]:
        """Each (source, company) with a job id of theirs and how many jobs (kept: _sources)."""
        return self._exec("SELECT source, company, MIN(external_id) AS id, COUNT(*) AS n "
                          "FROM jobs GROUP BY source, company "
                          "ORDER BY source, company").fetchall()

    def _read_days(self) -> list[tuple[str, int]]:
        """(day, how many jobs were posted that day (UTC), else first found), oldest first
        (kept: _days)."""
        day = "SUBSTR(COALESCE(posted_at, first_seen), 1, 10)"
        return [(r["day"], r["n"]) for r in self._exec(
            f"SELECT {day} AS day, COUNT(*) AS n FROM jobs GROUP BY {day} ORDER BY 1")]

    def jobs_by_day(self) -> list[tuple[str, int]]:
        """(day, how many jobs were posted that day, else first found), oldest first: kept
        (KEPT_MAX_AGE)."""
        return self._days.get()

    def source_counts(self) -> dict[str, int]:
        rows = self._exec("SELECT source, COUNT(*) AS n FROM jobs GROUP BY source")
        return {r["source"]: r["n"] for r in rows}

    def linking(self, hosts: Iterable[str], skip_sources: Iterable[str], user: str
                ) -> list[dict[str, Any]]:
        """Jobs whose URL or description has one of `hosts` in it, from sources other than
        `skip_sources`: source, company, title, url, description, and `user`'s fit score
        (None if not fitted)."""
        hosts, skip = list(hosts), list(skip_sources)
        likes = " OR ".join(["j.url LIKE ? ESCAPE '\\' OR j.description LIKE ? ESCAPE '\\'"]
                            * len(hosts))
        not_in = f"j.source NOT IN ({', '.join('?' * len(skip))}) AND " if skip else ""
        args = [user, *skip] + [p for h in hosts for p in ["%" + _like_literal(h) + "%"] * 2]
        return [dict(r) for r in self._exec(
            "SELECT j.source, j.company, j.title, j.url, j.description, f.score FROM jobs j "
            "LEFT JOIN fits f ON f.job_id = j.id AND f.email = ? "
            f"WHERE {not_in}({likes})", args)]

    def source_tree(self, boards: Iterable[str]) -> list[tuple[str, list[tuple[str, str]]]]:
        """Each source with its (board, company) pairs, by company, for the `boards` sources
        (whose job ids are `<board>:<id>`); other sources get none."""
        boards = set(boards)
        rows = self._sources.get()
        tree: dict[str, dict[str, str]] = {r["source"]: {} for r in rows}
        for r in rows:
            if r["source"] in boards and ":" in r["id"]:
                tree[r["source"]].setdefault(r["id"].split(":", 1)[0], r["company"])
        return [(s, sorted(((b, c or b) for b, c in bs.items()), key=lambda bc: bc[1].lower()))
                for s, bs in tree.items()]

    def save_score(self, job_id: int, score: JobScore, model: str, user: str = "") -> None:
        """A job's facts and `user`'s fit, from one classify."""
        self.save_scores([(job_id, score)], model)
        self.save_fits(user, [(job_id, score)], model)

    def save_fits(self, user: str, scored: list[tuple[int, JobScore]], model: str,
                  rules: MatchConfig | None = None) -> None:
        """`user`'s fit for several jobs in one go: score, verdict, home, summary, pros, cons;
        and, given, the rules they were worked out under (so they can be copied: copy_fits)."""
        now, key = _now(), rules_key(rules) if rules else ""
        cols = [*FIT_COLUMNS, "rules"]
        updates = ", ".join(f"{c} = excluded.{c}" for c in cols[2:])
        with self._tx():
            self._exec_many(
                f"INSERT INTO fits ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))}) "
                f"ON CONFLICT (email, job_id) DO UPDATE SET {updates}",
                [(user, job_id, s.score, s.verdict, int(s.home), s.summary,
                  json.dumps(s.pros), json.dumps(s.cons), model, now, int(s.relocate), key)
                 for job_id, s in scored])

    def twin(self, user: str) -> str | None:
        """Another user with fits worked out under exactly `user`'s rules (a fit comes from
        the job and the rules alone, so those are `user`'s too): of the users whose rules are
        the same now, the one with the most such fits; None if there's none."""
        rules = self.match(user)
        same = [u for u in self.users_with_rules() if u != user and self.match(u) == rules]
        if not same:
            return None
        fits = {r["email"]: r["n"] for r in self._exec(
            f"SELECT email, COUNT(*) AS n FROM fits WHERE email IN ({', '.join('?' * len(same))})"
            " AND rules = ? GROUP BY email", [*same, rules_key(rules)])}
        return max(fits, key=lambda u: (fits[u], u)) if fits else None

    def copy_fits(self, src: str, dst: str) -> int:
        """`src`'s fits worked out under `dst`'s rules as `dst`'s, where `dst` has none for
        the job or a stale one (from other rules), in one statement in the database (src:
        twin). Only those: since then `src` may have changed their rules (fits aren't worked
        out again until asked). Returns how many."""
        cols = [*FIT_COLUMNS[1:], "rules"]
        recent = f"SELECT j.id FROM jobs j WHERE {AGE} >= ?"  # a guest's: their jobs only
        updates = ", ".join(f"{c} = excluded.{c}" for c in cols[1:])
        with self._tx():
            return self._exec(
                f"INSERT INTO fits ({', '.join(FIT_COLUMNS)}, rules) SELECT ?, {', '.join(cols)} "
                f"FROM fits WHERE email = ? AND rules = ? AND job_id IN ({recent}) "
                f"ON CONFLICT (email, job_id) DO UPDATE SET {updates} "
                "WHERE fits.rules <> excluded.rules",
                (dst, src, rules_key(self.match(dst)), self.guest_since(dst) or "")).rowcount

    def save_scores(self, scored: list[tuple[int, JobScore]], model: str) -> None:
        """Several jobs' facts in one go (one round trip's worth, not one each). The table's
        score, verdict, home, summary, pros and cons are from no one's preferences (no
        locations or skills) and go unread: each user's are in fits."""
        now = _now()
        with self._tx():
            self._exec_many(_upsert_score_sql(SCORE_COLUMNS), [
                (job_id, score.score, score.verdict, score.work_mode, score.salary,
                 int(score.home), int(score.remote_us), int(score.clearance),
                 score.level, int(score.level_guessed), score.level_why,
                 score.pay_min, score.pay_max, score.pay_period, score.summary,
                 json.dumps(score.pros), json.dumps(score.cons), model, now)
                for job_id, score in scored])

    def scoring_progress(self, email: str) -> tuple[int, int]:
        """How many jobs `email` has a fit for under their rules now (not stale), of how many
        there are. Asked every few seconds while their jobs are scored, so the jobs are
        counted from the kept jobs per day (jobs_by_day), not by reading every job each time;
        a guest's, only the last GUEST_JOB_DAYS' (guest_since), at most all of them."""
        fits = self._exec("SELECT COUNT(*) AS n FROM fits WHERE email = ? AND rules = ?",
                          (email, rules_key(self.match(email)))).fetchone()["n"]
        since = (self.guest_since(email) or "")[:10]
        total = sum(n for day, n in self.jobs_by_day() if day >= since)
        return min(fits, total), total

    def changed_profiles(self) -> list[dict[str, Any]]:
        """The users with stale fits (worked out under rules they've since changed, or from
        before fits recorded their rules), how many, and their name if a guest; for Admin's
        Rescore."""
        keys = {u: rules_key(m) for u, m in self.rules_by_user().items()}
        stale: dict[str, int] = {}
        for r in self._exec("SELECT email, rules, COUNT(*) AS n FROM fits GROUP BY email, rules"):
            if r["email"] in keys and r["rules"] != keys[r["email"]]:
                stale[r["email"]] = stale.get(r["email"], 0) + r["n"]
        if not stale:
            return []
        names = {r["email"]: r["display_name"] for r in self._exec(
            "SELECT email, display_name FROM users WHERE guest_expires_at IS NOT NULL")}
        asked = set(self.score_requests())
        return [{"email": u, "name": names.get(u), "stale": n, "asked": u in asked}
                for u, n in sorted(stale.items())]

    def copy_from(self, src: "Jobs") -> tuple[int, int]:
        """Copy every job and score from `src` into this database, which must have no jobs.
        Job ids are this database's own. Returns the counts copied."""
        if self._exec("SELECT COUNT(*) AS n FROM jobs").fetchone()["n"]:
            raise UserError("the target database already has jobs; copy-db only fills an "
                            "empty one")
        cols = sorted((src._columns("jobs") & self._columns("jobs")) - {"id"})
        jobs = [tuple(r[c] for c in cols) for r in src._exec("SELECT * FROM jobs")]
        score_cols = [c for c in SCORE_COLUMNS if c in src._columns("scores")]
        key = "SELECT j.id, j.source, j.external_id FROM jobs j"
        with self._tx():
            self._exec_many(f"INSERT INTO jobs ({', '.join(cols)}) "
                            f"VALUES ({', '.join('?' * len(cols))})", jobs)
            new_id = {(r["source"], r["external_id"]): r["id"] for r in self._exec(key)}
            old_key = {r["id"]: (r["source"], r["external_id"]) for r in src._exec(key)}
            scores = [tuple(new_id[old_key[r["job_id"]]] if c == "job_id" else r[c]
                            for c in score_cols)
                      for r in src._exec("SELECT * FROM scores")]
            self._exec_many(_upsert_score_sql(score_cols), scores)
            # each user's fits, flags and preferences, where src has them; saved and applied
            # are their My Jobs entries (without files or notes)
            for table, cols in (("fits", FIT_COLUMNS),
                                ("job_statuses", ["email", "job_id", "status", "unwanted"])):
                rows = [tuple(new_id[old_key[r["job_id"]]] if c == "job_id" else r[c]
                              for c in cols) for r in src._exec(f"SELECT * FROM {table}")]
                self._exec_many(f"INSERT INTO {table} ({', '.join(cols)}) "
                                f"VALUES ({', '.join('?' * len(cols))})", rows)
            entry = ["email", "name", "saved_at", "sent_at", "job_source", "job_external_id",
                     "url"]
            self._exec_many(f"INSERT INTO applications ({', '.join(entry)}) "
                            f"VALUES ({', '.join('?' * len(entry))})",
                            [tuple(r[c] for c in entry) for r in src._exec(
                                "SELECT * FROM applications WHERE job_source IS NOT NULL")])
            self._exec_many("INSERT INTO user_preferences (email, name, value) VALUES (?, ?, ?)",
                            [(r["email"], r["name"], r["value"]) for r in
                             src._exec("SELECT * FROM user_preferences")])
        return len(jobs), len(scores)
