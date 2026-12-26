"""The web app's own data: users and sessions, job flags, My Jobs, resumes, Review's
samples, feedback, guests."""


import json
import logging
import sqlite3
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg

from gnfj import accounts
from gnfj.errors import UserError
from gnfj.models import FLAGS, Flag, job_name
from gnfj.store import (
    FIT_COLUMNS,
    GUEST_JOB_DAYS,
    LATEST,
    PROVENANCE_FILE,
    SENT_NOW,
    _like_literal,
    _now,
)

log = logging.getLogger(__name__)


class WebData:
    """The web app's own tables and the SQL that writes them."""

    TABLES = [
        """
CREATE TABLE IF NOT EXISTS users (
    email         TEXT PRIMARY KEY,  -- the user name: an email or anything else, lower case
    password_hash TEXT NOT NULL,     -- scrypt
    created_at    BIGINT NOT NULL
)""",
        """
CREATE TABLE IF NOT EXISTS sessions (
    digest     TEXT PRIMARY KEY,  -- SHA-256 of the cookie's token; the token isn't stored
    email      TEXT NOT NULL,
    expires_at BIGINT NOT NULL
)""",
        """
CREATE TABLE IF NOT EXISTS resumes (
    id           {id},
    email        TEXT NOT NULL,  -- whose it is
    title        TEXT NOT NULL,  -- optional: "" for none
    filename     TEXT NOT NULL,  -- as uploaded
    content_type TEXT NOT NULL,
    data         {blob} NOT NULL,
    uploaded_at  TEXT NOT NULL   -- the file's upload, or its last replacement
)""",
        """
CREATE TABLE IF NOT EXISTS applications (
    -- A My Jobs entry: a saved job, an application's files (application_versions), or both
    id        {id},
    email     TEXT NOT NULL,  -- whose it is
    name      TEXT NOT NULL,  -- e.g. the company, or the folder it was saved from
    saved_at  TEXT NOT NULL,  -- when it was added or last saved
    sent_at TEXT,           -- once sent: when (the version sent: sent_version)
    -- Where the job came from: a job in this database, by its key (ids differ between
    -- databases), or else a URL elsewhere. NULL: not said.
    job_source      TEXT,
    job_external_id TEXT,
    url             TEXT,
    UNIQUE (email, name)
)""",
        """
CREATE TABLE IF NOT EXISTS application_versions (
    -- Each save of an application's files; the latest is the current one
    id             {id},
    application_id INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    saved_at       TEXT NOT NULL
)""",
        """
CREATE TABLE IF NOT EXISTS application_notes (
    -- The user's notes on a My Jobs entry, any time (freezing stops new versions, not notes)
    id             {id},
    application_id INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    created_at     TEXT NOT NULL,
    text           TEXT NOT NULL
)""",
        """
CREATE TABLE IF NOT EXISTS application_version_files (
    version_id   INTEGER NOT NULL REFERENCES application_versions(id) ON DELETE CASCADE,
    filename     TEXT NOT NULL,
    content_type TEXT NOT NULL,
    data         {blob} NOT NULL,
    PRIMARY KEY (version_id, filename)
)""",
        """
CREATE TABLE IF NOT EXISTS job_statuses (
    -- Each user's unwanted flag on a job (0 or 1, ADDED); no row: not. saved and applied:
    -- retired, the job's My Jobs entry now (store.FLAG_SQL; _flags_to_my_jobs); ignored:
    -- retired, merged into unwanted. status: retired (new, saved, applied or hidden, as
    -- one), what the flags were set from once (FLAGS_FROM_STATUS); rows written since say
    -- 'new'.
    email  TEXT NOT NULL,
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    status TEXT NOT NULL,
    PRIMARY KEY (email, job_id)
)""",
        """
CREATE TABLE IF NOT EXISTS features (
    -- Features turned on for a user (gnfj feature), e.g. "review": the Review tab
    email TEXT NOT NULL,
    name  TEXT NOT NULL,
    PRIMARY KEY (email, name)
)""",
        """
CREATE TABLE IF NOT EXISTS samples (
    -- A user's sample of jobs to review the scores of (gnfj sample; the Review tab), with the
    -- rules it was drawn under: the code's version and the Profile as it was. Done (kept,
    -- not shown) once replaced by a new one, or the rules or Profile change; then `continues`
    -- links the one carrying on with the same jobs.
    id           {id},
    email        TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    code_version INTEGER NOT NULL,  -- classify.RULES_VERSION
    profile      TEXT NOT NULL,     -- JSON: the Profile's fields (userprefs.MATCH_FIELDS) as edited
    rules_version TEXT NOT NULL,    -- both together (review.version)
    size         INTEGER NOT NULL,  -- asked for
    seed         INTEGER,
    continues    INTEGER,           -- the sample this one carries on from, with its jobs
    done_at      TEXT,
    done_why     TEXT               -- replaced, rules changed
)""",
        """
CREATE TABLE IF NOT EXISTS sample_jobs (
    -- A sample's jobs, with what they represent and how the sample's rules scored them
    sample_id INTEGER NOT NULL REFERENCES samples(id) ON DELETE CASCADE,
    job_id    INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    position  INTEGER NOT NULL,  -- in the order drawn
    stratum   TEXT NOT NULL,     -- source | search or board | first-seen day
    score     INTEGER,
    verdict   TEXT,
    pros      TEXT,              -- JSON
    cons      TEXT,
    PRIMARY KEY (sample_id, job_id)
)""",
        """
CREATE TABLE IF NOT EXISTS sample_reviews (
    -- A user's judgement of a sampled job's score, under its sample's rules
    sample_id     INTEGER NOT NULL REFERENCES samples(id) ON DELETE CASCADE,
    job_id        INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    should_be     TEXT NOT NULL,     -- strong, maybe, weak, no; "" if only bad location
    bad_location  INTEGER NOT NULL,  -- 1: it should be marked bad location
    reasons       TEXT NOT NULL,     -- JSON list: location, level, role, skills, pay
    note          TEXT NOT NULL,
    reviewed_at   TEXT NOT NULL,
    PRIMARY KEY (sample_id, job_id)
)""",
        """
CREATE TABLE IF NOT EXISTS feedback (
    id         {id},
    email      TEXT NOT NULL,  -- who sent it
    page       TEXT NOT NULL,  -- the page it was sent from
    message    TEXT NOT NULL,
    created_at TEXT NOT NULL
)""",
        """
CREATE TABLE IF NOT EXISTS guest_nonces (
    -- Guest links used (guests.verify): each works once; kept until it would have expired
    nonce      TEXT PRIMARY KEY,
    expires_at BIGINT NOT NULL
)""",
        """
CREATE TABLE IF NOT EXISTS guest_tickets (
    -- A guest link's sign-in form, good for one sign-in for a few minutes
    digest     TEXT PRIMARY KEY,  -- SHA-256 of the form's ticket; the ticket isn't stored
    expires_at BIGINT NOT NULL
)""",
        """
CREATE TABLE IF NOT EXISTS guest_logins (
    -- Every guest sign-in, kept after the guest's account is deleted
    id       {id},
    at       TEXT NOT NULL,
    name     TEXT NOT NULL,  -- as the guest gave it
    role     TEXT NOT NULL,  -- personas.ROLES key
    career   TEXT NOT NULL,  -- personas.CAREERS key
    location TEXT NOT NULL,  -- "" for none
    email    TEXT NOT NULL   -- the account made
)""",
        """
CREATE TABLE IF NOT EXISTS folder_downloads (
    -- Each Download to Jobs Folder: who, which job (by its key: ids differ between
    -- databases), when. Where it was saved isn't known: browsers don't say.
    id              {id},
    email           TEXT NOT NULL,
    job_source      TEXT NOT NULL,
    job_external_id TEXT NOT NULL,
    at              TEXT NOT NULL
)"""
    ]

    # Columns renamed after the tables were first created: (table, old name, new name), done
    # when a database that has the old one connects. applications.frozen_at: entries aren't
    # frozen once sent (later files are versions after sending), so it's when they were sent.
    RENAMED = [("applications", "frozen_at", "sent_at")]
    ADDED = {"applications": [("job_source", "TEXT"), ("job_external_id", "TEXT"),
                              ("url", "TEXT"),
                              # once sent: the version sent (later ones are after sending);
                              # NULL for one sent before this was kept: its latest then
                              # (SENT_VERSION)
                              ("sent_version", "INTEGER")],
             # dismissed: 1, declined to review (NULL, 0: not); level: what it should be
             # (classify.LEVELS, "unspecified"; NULL: not said)
             "sample_reviews": [("dismissed", "INTEGER"), ("level", "TEXT")],
             # A guest's: when its account is deleted (unix seconds), and the name it gave.
             # NULL: not a guest.
             "users": [("guest_expires_at", "BIGINT"), ("display_name", "TEXT")],
             # saved, applied and ignored: retired (_schema_ready), still made so that its
             # steps find them
             "job_statuses": [(f, "INTEGER NOT NULL DEFAULT 0")
                              for f in ("saved", "applied", "unwanted", "ignored")]}
    # A job's My Jobs entry, by the job (FROM's join, _entry)
    INDEXES = ["CREATE INDEX IF NOT EXISTS applications_job "
               "ON applications (email, job_source, job_external_id)",
               "CREATE INDEX IF NOT EXISTS folder_downloads_job "
               "ON folder_downloads (email, job_source, job_external_id)"]
    # When the flags are added to job_statuses: each set from the status they replace
    # (hidden: unwanted)
    FLAGS_FROM_STATUS = {"saved": "saved", "applied": "applied", "unwanted": "hidden"}

    def _column_added(self, table: str, col: str) -> None:
        if table == "job_statuses" and col in self.FLAGS_FROM_STATUS:
            with self._tx():
                self._exec(f"UPDATE job_statuses SET {col} = 1 WHERE status = ?",
                           (self.FLAGS_FROM_STATUS[col],))

    def _schema_ready(self) -> None:
        self._retire_application_files()
        self._retire_ignored()
        self._flags_to_my_jobs()

    def _flags_to_my_jobs(self) -> None:
        """Saved and applied were job_statuses' columns; they're the job's My Jobs entry now
        (store.FLAG_SQL). Once: each job flagged saved or applied without an entry gets one,
        and one flagged applied is sent (now: when wasn't kept). The old columns stay as they
        are, unused."""
        if self._sync_state("flags_in_my_jobs") is not None:
            return
        with self._tx():
            self._entries_from_old_flags()
            self._set_sync_state("flags_in_my_jobs", "1")

    def _entries_from_old_flags(self, user: str | None = None) -> None:
        """A My Jobs entry for each job job_statuses' retired columns flag saved or applied
        (`user`'s, or everyone's), unless it has one; sent (now) if applied."""
        for r in self._exec(
                "SELECT st.email, st.applied, j.source, j.external_id FROM job_statuses st "
                "JOIN jobs j ON j.id = st.job_id WHERE (st.saved = 1 OR st.applied = 1)"
                + (" AND st.email = ?" if user is not None else ""),
                (user,) if user is not None else ()).fetchall():
            self.add_to_my_jobs(r["email"], r["source"], r["external_id"])
            if r["applied"]:
                self._exec(f"UPDATE applications SET {SENT_NOW} "
                           "WHERE email = ? AND job_source = ? AND job_external_id = ? "
                           "AND sent_at IS NULL",
                           (_now(), r["email"], r["source"], r["external_id"]))

    def _retire_ignored(self) -> None:
        """Ignored was the same as unwanted (each only left the job out of the list): ignored
        jobs become unwanted, and ignored is never set again."""
        with self._tx():
            self._exec("UPDATE job_statuses SET unwanted = 1, ignored = 0 WHERE ignored = 1")

    def set_flag(self, job_id: int, flag: Flag, on: bool, user: str = "") -> None:
        """`user`'s flag on the job, on or off. Unwanted is job_statuses'; saved and applied
        are the job's My Jobs entry (store.FLAG_SQL), so a job is one or the other. Saved: an
        entry (made unless there is one); off, taken out unless it has files or notes or is
        sent (remove_from_my_jobs). Applied: the entry (made if need be) sent, now; off,
        un-sent, still in My Jobs (saved)."""
        if flag not in FLAGS:
            raise ValueError(flag)
        with self._tx():
            if flag == "unwanted":
                self._exec("INSERT INTO job_statuses (email, job_id, status, unwanted) "
                           "VALUES (?, ?, 'new', ?) "
                           "ON CONFLICT (email, job_id) DO UPDATE SET unwanted = excluded.unwanted",
                           (user, job_id, int(on)))
                return
            key = self._exec("SELECT source, external_id FROM jobs WHERE id = ?",
                             (job_id,)).fetchone()
            job = (user, key["source"], key["external_id"])
            if flag == "saved" and not on:
                self.remove_from_my_jobs(*job)
                return
            if on:
                self.add_to_my_jobs(*job)
            if flag == "applied" and on:
                self._exec(f"UPDATE applications SET {SENT_NOW} "
                           "WHERE email = ? AND job_source = ? AND job_external_id = ? "
                           "AND sent_at IS NULL", (_now(), *job))
            elif flag == "applied":
                self._exec("UPDATE applications SET sent_at = NULL, sent_version = NULL "
                           "WHERE email = ? AND job_source = ? AND job_external_id = ?", job)

    def sent_at(self, user: str, source: str, external_id: str) -> datetime | None:
        """When `user`'s application for the job was sent (its My Jobs entry marked sent)."""
        e = self._entry(user, key=(source, external_id))
        return datetime.fromisoformat(e["sent_at"]) if e and e["sent_at"] else None

    def log_folder_download(self, user: str, source: str, external_id: str) -> None:
        """A Download to Jobs Folder of the job by `user`, now."""
        with self._tx():
            self._exec("INSERT INTO folder_downloads (email, job_source, job_external_id, at) "
                       "VALUES (?, ?, ?, ?)", (user, source, external_id, _now()))

    def folder_downloaded_at(self, user: str, source: str,
                             external_id: str) -> datetime | None:
        """When `user` last downloaded the job's folder; None if never."""
        r = self._exec("SELECT MAX(at) AS at FROM folder_downloads WHERE email = ? AND "
                       "job_source = ? AND job_external_id = ?",
                       (user, source, external_id)).fetchone()
        return datetime.fromisoformat(r["at"]) if r and r["at"] else None

    def set_flag_by_key(self, source: str, external_id: str, flag: Flag, on: bool,
                        user: str = "") -> bool:
        r = self._exec("SELECT id FROM jobs WHERE source = ? AND external_id = ?",
                       (source, external_id)).fetchone()
        if r:
            self.set_flag(r["id"], flag, on, user)
        return r is not None

    def set_feature(self, user: str, name: str, on: bool) -> None:
        with self._tx():
            self._exec("DELETE FROM features WHERE email = ? AND name = ?", (user, name))
            if on:
                self._exec("INSERT INTO features (email, name) VALUES (?, ?)", (user, name))

    def has_feature(self, user: str, name: str) -> bool:
        return self._exec("SELECT 1 FROM features WHERE email = ? AND name = ?",
                          (user, name)).fetchone() is not None

    def sample_candidates(self, user: str) -> list[dict[str, Any]]:
        """Every job, for drawing a review sample: its source, board (for BOARDS-style ids),
        a search that returned it (search_hits; None if none recorded), first-seen day, and
        the user's score."""
        return [dict(r) for r in self._exec(
            "SELECT j.id, j.source, j.external_id, SUBSTR(j.first_seen, 1, 10) AS day, "
            "f.score, (SELECT MIN(h.search) FROM search_hits h WHERE h.source = j.source "
            "AND h.external_id = j.external_id) AS search FROM jobs j "
            "LEFT JOIN fits f ON f.job_id = j.id AND f.email = ?", (user,))]

    def active_sample(self, user: str) -> dict[str, Any] | None:
        """The user's sample in use (not done), if any."""
        r = self._exec("SELECT * FROM samples WHERE email = ? AND done_at IS NULL "
                       "ORDER BY id DESC", (user,)).fetchone()
        return dict(r) if r else None

    def add_sample(self, user: str, code_version: int, profile: dict[str, str],
                   rules_version: str, size: int, seed: int | None,
                   jobs: list[tuple[int, str, Any]], continues: int | None = None) -> int:
        """A new sample of (job id, stratum, its JobScore by the sample's rules), in order;
        returns its id."""
        with self._tx():
            self._exec("INSERT INTO samples (email, created_at, code_version, profile, "
                       "rules_version, size, seed, continues) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       (user, _now(), code_version, json.dumps(profile), rules_version, size,
                        seed, continues))
            sample_id = self._exec("SELECT MAX(id) AS id FROM samples WHERE email = ?",
                                   (user,)).fetchone()["id"]
            self._exec_many(
                "INSERT INTO sample_jobs (sample_id, job_id, position, stratum, score, verdict, "
                "pros, cons) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [(sample_id, job_id, i, stratum, s.score, s.verdict, json.dumps(s.pros),
                  json.dumps(s.cons)) for i, (job_id, stratum, s) in enumerate(jobs)])
        return sample_id

    def add_to_sample(self, sample_id: int, job_id: int, stratum: str, scored: Any) -> None:
        """One more job at the end of a sample, with its JobScore by the sample's rules."""
        with self._tx():
            position = self._exec("SELECT COALESCE(MAX(position), -1) + 1 AS p FROM "
                                  "sample_jobs WHERE sample_id = ?", (sample_id,)).fetchone()["p"]
            self._exec("INSERT INTO sample_jobs (sample_id, job_id, position, stratum, score, "
                       "verdict, pros, cons) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                       "ON CONFLICT (sample_id, job_id) DO NOTHING",
                       (sample_id, job_id, position, stratum, scored.score, scored.verdict,
                        json.dumps(scored.pros), json.dumps(scored.cons)))

    def finish_sample(self, sample_id: int, why: str) -> None:
        with self._tx():
            self._exec("UPDATE samples SET done_at = ?, done_why = ? WHERE id = ? AND "
                       "done_at IS NULL", (_now(), why, sample_id))

    def sample_jobs(self, sample_id: int) -> list[dict[str, Any]]:
        """A sample's jobs in the order drawn: job_id, stratum, score, verdict, pros, cons."""
        return [{**dict(r), "pros": json.loads(r["pros"] or "[]"),
                 "cons": json.loads(r["cons"] or "[]")} for r in self._exec(
            "SELECT * FROM sample_jobs WHERE sample_id = ? ORDER BY position", (sample_id,))]

    def in_sample(self, sample_id: int, job_id: int) -> bool:
        return self._exec("SELECT 1 FROM sample_jobs WHERE sample_id = ? AND job_id = ?",
                          (sample_id, job_id)).fetchone() is not None

    def save_review(self, sample_id: int, job_id: int, should_be: str, bad_location: bool,
                    reasons: list[str], note: str, dismissed: bool = False,
                    level: str | None = None) -> None:
        """A review of a sampled job, replacing any; `dismissed`: declined to review it;
        `level`: what its level should be (None: not said)."""
        cols = ["sample_id", "job_id", "should_be", "bad_location", "reasons", "note",
                "reviewed_at", "dismissed", "level"]
        updates = ", ".join(f"{c} = excluded.{c}" for c in cols[2:])
        with self._tx():
            self._exec(f"INSERT INTO sample_reviews ({', '.join(cols)}) VALUES "
                       f"({', '.join('?' * len(cols))}) ON CONFLICT (sample_id, job_id) "
                       f"DO UPDATE SET {updates}",
                       (sample_id, job_id, should_be, int(bad_location), json.dumps(reasons),
                        note, _now(), int(dismissed), level))

    def reviews(self, sample_id: int) -> dict[int, dict[str, Any]]:
        """A sample's reviews, by job id."""
        return {r["job_id"]: {**dict(r), "reasons": json.loads(r["reasons"])}
                for r in self._exec("SELECT * FROM sample_reviews WHERE sample_id = ?",
                                    (sample_id,))}

    def assign_shared(self, user: str) -> dict[str, int]:
        """Make the shared preferences, job statuses and scores (from before they were per
        user) `user`'s: copied into user_preferences, job_statuses and fits; the shared
        tables stay as they are. Refuses if `user` has any already. Returns counts copied."""
        for table in ("user_preferences", "job_statuses", "fits"):
            if self._exec(f"SELECT 1 FROM {table} WHERE email = ?", (user,)).fetchone():
                raise UserError(f"{user} already has their own {table.replace('_', ' ')}; "
                                "nothing copied")
        with self._tx():
            prefs = self._exec("INSERT INTO user_preferences (email, name, value) "
                               "SELECT ?, name, value FROM preferences", (user,)).rowcount
            flags = ", ".join(self.FLAGS_FROM_STATUS)
            statuses = self._exec(
                f"INSERT INTO job_statuses (email, job_id, status, {flags}) SELECT ?, id, "
                "'new', " + ", ".join(f"CASE WHEN status = '{s}' THEN 1 ELSE 0 END"
                                      for s in self.FLAGS_FROM_STATUS.values())
                + " FROM jobs WHERE status != 'new'", (user,)).rowcount
            self._entries_from_old_flags(user)  # saved and applied: My Jobs entries
            fits = self._exec(f"INSERT INTO fits ({', '.join(FIT_COLUMNS)}) SELECT ?, job_id, "
                              "score, verdict, COALESCE(home, 0), summary, pros, cons, model, "
                              "scored_at, 0 FROM scores", (user,)).rowcount
        return {"preferences": prefs, "statuses": statuses, "fits": fits}

    def save_user(self, email: str, password_hash: str, created_at: int | None = None) -> bool:
        """Add the user or replace their password, ending their sessions. True if they existed."""
        existed = self._exec("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone() is not None
        with self._tx():
            self._exec("DELETE FROM sessions WHERE email = ?", (email,))
            self._exec("INSERT INTO users (email, password_hash, created_at) VALUES (?, ?, ?) "
                       "ON CONFLICT (email) DO UPDATE SET password_hash = excluded.password_hash",
                       (email, password_hash, created_at or int(time.time())))
        return existed

    def authenticate(self, email: str, password: str) -> bool:
        r = self._exec("SELECT password_hash FROM users WHERE email = ?", (email,)).fetchone()
        return accounts.password_ok(password, r["password_hash"] if r else None)

    def create_session(self, email: str, ttl: int = accounts.SESSION_TTL) -> str:
        """A new session for email, lasting `ttl` seconds; returns its token (for the cookie)."""
        now, token = int(time.time()), accounts.new_token()
        with self._tx():
            self._exec("DELETE FROM sessions WHERE expires_at < ?", (now,))
            self._exec("INSERT INTO sessions (digest, email, expires_at) VALUES (?, ?, ?)",
                       (accounts.digest(token), email, now + ttl))
        return token

    def session_user(self, token: str) -> str:
        """The user a live session token belongs to, or ""."""
        if not token:
            return ""
        r = self._exec("SELECT email FROM sessions WHERE digest = ? AND expires_at >= ?",
                       (accounts.digest(token), int(time.time()))).fetchone()
        return r["email"] if r else ""

    def end_session(self, token: str) -> None:
        with self._tx():
            self._exec("DELETE FROM sessions WHERE digest = ?", (accounts.digest(token),))

    def add_resume(self, email: str, title: str, filename: str, content_type: str,
                   data: bytes) -> None:
        with self._tx():
            self._exec("INSERT INTO resumes (email, title, filename, content_type, data, "
                       "uploaded_at) VALUES (?, ?, ?, ?, ?, ?)",
                       (email, title, filename, content_type, data, _now()))

    def resumes(self, email: str) -> list[dict[str, Any]]:
        """The user's resumes, newest upload first, without their files."""
        rows = self._exec("SELECT id, title, filename, content_type, uploaded_at FROM resumes "
                          "WHERE email = ? ORDER BY uploaded_at DESC, id DESC", (email,))
        return [{**r, "uploaded_at": datetime.fromisoformat(r["uploaded_at"])}
                for r in map(dict, rows.fetchall())]

    def resume_file(self, email: str, resume_id: int) -> dict[str, Any] | None:
        """One of the user's resumes with its file (data), or None."""
        r = self._exec("SELECT filename, content_type, data FROM resumes "
                       "WHERE email = ? AND id = ?", (email, resume_id)).fetchone()
        return {**dict(r), "data": bytes(r["data"])} if r else None

    def replace_resume(self, email: str, resume_id: int, filename: str, content_type: str,
                       data: bytes) -> bool:
        """A new file for one of the user's resumes, keeping its title. False if there's none."""
        with self._tx():
            cur = self._exec("UPDATE resumes SET filename = ?, content_type = ?, data = ?, "
                             "uploaded_at = ? WHERE email = ? AND id = ?",
                             (filename, content_type, data, _now(), email, resume_id))
        return cur.rowcount == 1

    def delete_resume(self, email: str, resume_id: int) -> bool:
        with self._tx():
            cur = self._exec("DELETE FROM resumes WHERE email = ? AND id = ?", (email, resume_id))
        return cur.rowcount == 1

    def user_names(self) -> list[str]:
        return [r["email"] for r in self._exec("SELECT email FROM users ORDER BY email")]

    def add_guest(self, email: str, password_hash: str, name: str, expires_at: int) -> None:
        with self._tx():
            self._exec("INSERT INTO users (email, password_hash, created_at, guest_expires_at, "
                       "display_name) VALUES (?, ?, ?, ?, ?)",
                       (email, password_hash, int(time.time()), expires_at, name))

    def guest(self, email: str) -> dict[str, Any] | None:
        """A guest's name and expiry (unix seconds), or None if `email` isn't a guest."""
        r = self._exec("SELECT display_name, guest_expires_at FROM users WHERE email = ? AND "
                       "guest_expires_at IS NOT NULL", (email,)).fetchone()
        return {"name": r["display_name"], "expires_at": r["guest_expires_at"]} if r else None

    def expired_guests(self, now: int) -> list[str]:
        return [r["email"] for r in self._exec(
            "SELECT email FROM users WHERE guest_expires_at IS NOT NULL AND "
            "guest_expires_at < ?", (now,))]

    def delete_user(self, email: str) -> None:
        """The user and everything of theirs, but not what they left for others to read
        (feedback, the guest sign-in log)."""
        with self._tx():
            for table in ("fits", "job_statuses", "user_preferences", "features", "samples",
                          "resumes", "applications", "sessions", "score_requests",
                          "folder_downloads", "users"):
                self._exec(f"DELETE FROM {table} WHERE email = ?", (email,))

    def user_exists(self, email: str) -> bool:
        return self._exec("SELECT 1 FROM users WHERE email = ?", (email,)).fetchone() is not None

    def guest_since(self, email: str) -> str | None:
        """For a guest, the oldest their jobs may be (by AGE, ISO, UTC): GUEST_JOB_DAYS ago;
        None for anyone else (every job)."""
        if self.guest(email) is None:
            return None
        return (datetime.now(UTC) - timedelta(days=GUEST_JOB_DAYS)).isoformat(timespec="seconds")

    def use_guest_nonce(self, nonce: str, expires_at: int, now: int) -> bool:
        """Record a guest link's nonce; False if it was used before."""
        with self._tx():
            self._exec("DELETE FROM guest_nonces WHERE expires_at < ?", (now,))
            if self._exec("SELECT 1 FROM guest_nonces WHERE nonce = ?", (nonce,)).fetchone():
                return False
            self._exec("INSERT INTO guest_nonces (nonce, expires_at) VALUES (?, ?)",
                       (nonce, expires_at))
        return True

    def add_guest_ticket(self, digest: str, expires_at: int) -> None:
        with self._tx():
            self._exec("INSERT INTO guest_tickets (digest, expires_at) VALUES (?, ?)",
                       (digest, expires_at))

    def guest_ticket_live(self, digest: str, now: int) -> bool:
        """Whether there's a live guest ticket with this digest (not using it up)."""
        return self._exec("SELECT 1 FROM guest_tickets WHERE digest = ? AND expires_at >= ?",
                          (digest, now)).fetchone() is not None

    def use_guest_ticket(self, digest: str, now: int) -> bool:
        """Use up a live guest ticket; False if there's none."""
        with self._tx():
            self._exec("DELETE FROM guest_tickets WHERE expires_at < ?", (now,))
            return self._exec("DELETE FROM guest_tickets WHERE digest = ?",
                              (digest,)).rowcount == 1

    def log_guest_login(self, name: str, role: str, career: str, location: str,
                        email: str) -> None:
        with self._tx():
            self._exec("INSERT INTO guest_logins (at, name, role, career, location, email) "
                       "VALUES (?, ?, ?, ?, ?, ?)", (_now(), name, role, career, location, email))

    def guest_logins(self, limit: int = 500) -> list[dict[str, Any]]:
        """Guest sign-ins, newest first."""
        return [{**r, "at": datetime.fromisoformat(r["at"])} for r in map(dict, self._exec(
            "SELECT at, name, role, career, location, email FROM guest_logins "
            "ORDER BY id DESC LIMIT ?", (limit,)).fetchall())]

    @staticmethod
    def provenance(text: str) -> tuple[str | None, str | None, str | None]:
        """Where a job came from, as start-application writes it (PROVENANCE_FILE)."""
        try:
            p = json.loads(text)
            return p["job_source"], p["job_external_id"], None
        except (ValueError, KeyError, TypeError) as e:
            raise UserError(f"{PROVENANCE_FILE} isn't as start-application writes it ({e}): "
                            "fix it, delete it, or say where from") from None

    def job_from(self, where: str) -> tuple[str | None, str | None, str | None]:
        """An application's provenance from a job id or a URL: (job source, external id, url).
        A URL of a job in this database is that job. UserError for an id with no job."""
        if where.isdigit():
            r = self._exec("SELECT source, external_id FROM jobs WHERE id = ?",
                           (int(where),)).fetchone()
            if not r:
                raise UserError(f"no job {where} in this database")
            return r["source"], r["external_id"], None
        r = self._exec("SELECT source, external_id FROM jobs WHERE url = ?", (where,)).fetchone()
        return (r["source"], r["external_id"], None) if r else (None, None, where)

    # My Jobs. An entry is found by its job (source and external id, as ids differ between
    # databases) first, then by name; a name another job's entry has is never merged into.

    def _entry(self, email: str, *, key: tuple[str, str] | None = None,
               name: str | None = None) -> dict[str, Any] | None:
        if key:
            sql, args = "job_source = ? AND job_external_id = ?", key
        else:
            sql, args = "name = ?", (name,)
        r = self._exec(f"SELECT * FROM applications WHERE email = ? AND {sql}",
                       (email, *args)).fetchone()
        return dict(r) if r else None

    def _free_name(self, email: str, wanted: str) -> str:
        """wanted, or "wanted (2)" and so on when another entry has it."""
        name, n = wanted, 1
        while self._entry(email, name=name):
            n += 1
            name = f"{wanted} ({n})"
        return name

    def _versions(self, app_id: int) -> int:
        return self._exec("SELECT COUNT(*) AS n FROM application_versions WHERE application_id = ?",
                          (app_id,)).fetchone()["n"]

    def entry_job(self, email: str, name: str) -> tuple[str, str] | None:
        """The job (source, external id) of the user's entry with this name, if it has one."""
        e = self._entry(email, name=name)
        return (e["job_source"], e["job_external_id"]) if e and e["job_source"] else None

    def my_jobs_entry(self, email: str, source: str, external_id: str) -> int | None:
        """The id of the user's My Jobs entry for the job, if it has one."""
        e = self._entry(email, key=(source, external_id))
        return e["id"] if e else None

    def posting_in_my_jobs(self, email: str, source: str, external_id: str) -> bool:
        """Whether the user's My Jobs entry for the job has files (a version): its posting
        put there, or more."""
        e = self._entry(email, key=(source, external_id))
        return bool(e and self._versions(e["id"]))

    def entry_files_are(self, email: str, source: str, external_id: str,
                        files: dict[str, bytes]) -> bool:
        """Whether the user's My Jobs entry for the job holds just these files: its latest
        version these (by name, the same data), and no version any other file. E.g. its
        posting as saving put it there, at version 1 or later, nothing more."""
        e = self._entry(email, key=(source, external_id))
        if not e:
            return False
        rows = [(r["version_id"], r["filename"], bytes(r["data"])) for r in self._exec(
            "SELECT f.version_id, f.filename, f.data FROM application_version_files f "
            "JOIN application_versions v ON v.id = f.version_id WHERE v.application_id = ?",
            (e["id"],))]
        if not rows or any(name not in files for _, name, _ in rows):
            return False
        latest = max(v for v, _, _ in rows)
        return {name: data for v, name, data in rows if v == latest} == files

    def add_to_my_jobs(self, email: str, source: str, external_id: str) -> None:
        """The job's My Jobs entry, made (no files) unless there is one. For saving the job."""
        with self._tx():
            if self._entry(email, key=(source, external_id)):
                return
            name = self._free_name(email, self._job_entry_name(source, external_id))
            self._exec("INSERT INTO applications (email, name, saved_at, job_source, "
                       "job_external_id) VALUES (?, ?, ?, ?, ?)",
                       (email, name, _now(), source, external_id))

    def _job_entry_name(self, source: str, external_id: str) -> str:
        """A new entry's name for the job: "Company - Role", as its folder's (models.job_name),
        else its id."""
        r = self._exec("SELECT company, title FROM jobs WHERE source = ? AND external_id = ?",
                       (source, external_id)).fetchone()
        return (r and job_name(r["company"], r["title"])) or external_id

    def _keeps(self, e: dict[str, Any]) -> set[str]:
        """What entry e has that keeps it in My Jobs: "sent", "notes", "files"."""
        notes = self._exec("SELECT 1 FROM application_notes WHERE application_id = ?",
                           (e["id"],)).fetchone()
        return {k for k, v in (("sent", e["sent_at"]), ("notes", notes),
                               ("files", self._versions(e["id"]))) if v}

    def entry_keeps(self, email: str, source: str, external_id: str) -> set[str]:
        """What the job's My Jobs entry has that keeps it there (_keeps); none if no entry."""
        e = self._entry(email, key=(source, external_id))
        return self._keeps(e) if e else set()

    def remove_from_my_jobs(self, email: str, source: str, external_id: str,
                            files: bool = False) -> bool:
        """Take the job's entry out of My Jobs, for unsaving it, unless it has files (unless
        `files`: they go with it) or notes, or is sent. False if it stays."""
        with self._tx():
            e = self._entry(email, key=(source, external_id))
            if not e:
                return True
            if self._keeps(e) - ({"files"} if files else set()):
                return False
            self._exec("DELETE FROM applications WHERE id = ?", (e["id"],))
            return True

    def delete_entry(self, email: str, app_id: int) -> bool:
        """My Jobs' Delete: the user's entry out of My Jobs, as unsaving its job does (a saved
        job goes back to new). Only one with no files or notes, not sent; UserError if it has
        any. False if there's no such entry."""
        with self._tx():
            e = self._exec("SELECT * FROM applications WHERE email = ? AND id = ?",
                           (email, app_id)).fetchone()
            if not e:
                return False
            if self._keeps(dict(e)):
                raise UserError(f"{e['name']} has files or notes, or was sent: it stays.")
            self._exec("DELETE FROM applications WHERE id = ?", (app_id,))
        return True

    def save_application(self, email: str, name: str | None,
                         files: list[tuple[str, str, bytes]],
                         came_from: tuple[str | None, str | None, str | None] | None = None
                         ) -> dict[str, Any]:
        """Add these files (filename, type, data) as a new version of the user's application:
        the entry for came_from's job (job_from) if there is one, else the one named `name`,
        else a new entry (named `name`, or after the job). came_from None keeps where it came
        from as it was. A job in gnfj saved this way is a saved job. Returns the entry's
        name, the version's number and whether the entry is new. UserError when the name is
        another job's."""
        key = (came_from[0], came_from[1]) if came_from and came_from[0] else None
        with self._tx():
            e = self._entry(email, key=key) if key else None
            if not e and name:
                e = self._entry(email, name=name)
                if e and key and e["job_source"] and (e["job_source"], e["job_external_id"]) != key:
                    raise UserError(f"{name} is another job's application: give this one "
                                    "another name.")
            if not e and not name and not key:
                raise UserError("Give the application a name, or say which job it's for.")
            new = e is None
            if new:
                if not name:
                    name = self._free_name(email, self._job_entry_name(*key))
                self._exec("INSERT INTO applications (email, name, saved_at) VALUES (?, ?, ?)",
                           (email, name, _now()))
                e = self._entry(email, name=name)
            number = self._new_version(e, files, came_from)
        return {"name": e["name"], "version": number, "new": new}

    def update_application(self, email: str, app_id: int, files: list[tuple[str, str, bytes]]
                           ) -> dict[str, Any] | None:
        """A new version of the user's entry app_id (My Jobs' Upload): its latest files with
        these added, one of the same name replaced; the entry's job stays its job. Files the
        same as the latest's are left out; none left, no new version (version: its latest's,
        unchanged: True). None if there's no such entry."""
        with self._tx():
            r = self._exec("SELECT * FROM applications WHERE email = ? AND id = ?",
                           (email, app_id)).fetchone()
            if not r:
                return None
            e = dict(r)
            latest = [(f["filename"], f["content_type"], bytes(f["data"])) for f in self._exec(
                "SELECT filename, content_type, data FROM application_version_files WHERE "
                "version_id = (SELECT MAX(id) FROM application_versions WHERE application_id = ?)",
                (app_id,))]
            have = {name: data for name, _, data in latest}
            files = [f for f in files if have.get(f[0]) != f[2]]
            if not files:
                return {"name": e["name"], "version": self._versions(app_id), "unchanged": True}
            new = {name for name, _, _ in files}
            kept = [f for f in latest if f[0] not in new]
            number = self._new_version(e, [*kept, *files], None)
        return {"name": e["name"], "version": number, "unchanged": False}

    def _new_version(self, e: dict[str, Any], files: list[tuple[str, str, bytes]],
                     came_from: tuple[str | None, str | None, str | None] | None) -> int:
        """Entry e's next version, setting where it came from if given; its job (if in gnfj)
        becomes a saved job. Returns the version's number. Sent already: a version after
        sending; the one sent stays as it was (sent_version, recorded first if it wasn't)."""
        if e["sent_at"] and e.get("sent_version") is None:  # sent before it was recorded:
            self._exec(f"UPDATE applications SET sent_version = ({LATEST}) WHERE id = ?",
                       (e["id"], e["id"]))  # its latest, as nothing could be added since
        if came_from:
            self._exec("UPDATE applications SET job_source = ?, job_external_id = ?, url = ? "
                       "WHERE id = ?", (*came_from, e["id"]))
            e = {**e, "job_source": came_from[0], "job_external_id": came_from[1]}
        now = _now()
        self._exec("UPDATE applications SET saved_at = ? WHERE id = ?", (now, e["id"]))
        number = self._add_version(e["id"], files, now)
        return number

    def _add_version(self, app_id: int, files: list[tuple[str, str, bytes]], at: str) -> int:
        """A new version of the application with these files; returns its number (1, 2, ...)."""
        self._exec("INSERT INTO application_versions (application_id, saved_at) VALUES (?, ?)",
                   (app_id, at))
        version_id = self._exec("SELECT MAX(id) AS id FROM application_versions "
                                "WHERE application_id = ?", (app_id,)).fetchone()["id"]
        self._exec_many("INSERT INTO application_version_files (version_id, filename, "
                        "content_type, data) VALUES (?, ?, ?, ?)",
                        [(version_id, *f) for f in files])
        return self._versions(app_id)

    def _retire_application_files(self) -> None:
        """application_files held applications' files before versions. Where it's still
        there, each application's files become its version 1, then the table goes."""
        try:
            self._columns("application_files")
        except (sqlite3.OperationalError, psycopg.errors.UndefinedTable):
            return  # gone already, or never there
        apps = [r for r in self._exec(
            "SELECT DISTINCT a.id, a.saved_at FROM applications a "
            "JOIN application_files f ON f.application_id = a.id "
            "WHERE NOT EXISTS (SELECT 1 FROM application_versions v "
            "WHERE v.application_id = a.id)")]
        for a in apps:
            with self._tx():
                files = [(r["filename"], r["content_type"], bytes(r["data"])) for r in self._exec(
                    "SELECT filename, content_type, data FROM application_files "
                    "WHERE application_id = ?", (a["id"],))]
                self._add_version(a["id"], files, a["saved_at"])
        self._exec("DROP TABLE application_files")

    def application_links(self, email: str) -> list[dict[str, Any]]:
        """The user's My Jobs entries' names and URLs: their own, else their job's."""
        return [dict(r) for r in self._exec(
            "SELECT a.name, COALESCE(a.url, j.url) AS url FROM applications a "
            "LEFT JOIN jobs j ON j.source = a.job_source AND j.external_id = a.job_external_id "
            "WHERE a.email = ? AND COALESCE(a.url, j.url) IS NOT NULL", (email,))]

    def applications(self, email: str) -> list[dict[str, Any]]:
        """The user's My Jobs entries, last saved first: each with its job (if it's in gnfj),
        and its versions, newest first, each with its file names."""
        apps = [dict(r) for r in self._exec(
            "SELECT a.id, a.name, a.saved_at, a.sent_at, a.sent_version, a.job_source, "
            "a.job_external_id, "
            "a.url, j.id AS job_id, j.title AS job_title, j.url AS job_url, "
            "COALESCE(st.unwanted, 0) AS job_unwanted FROM applications a "
            "LEFT JOIN jobs j ON j.source = a.job_source AND j.external_id = a.job_external_id "
            "LEFT JOIN job_statuses st ON st.job_id = j.id AND st.email = a.email "
            "WHERE a.email = ? ORDER BY a.saved_at DESC, a.id DESC", (email,))]
        versions: dict[int, list[dict[str, Any]]] = {a["id"]: [] for a in apps}
        for r in self._exec("SELECT v.id, v.application_id, v.saved_at FROM application_versions v "
                            "JOIN applications a ON a.id = v.application_id WHERE a.email = ? "
                            "ORDER BY v.id", (email,)):
            vs = versions[r["application_id"]]
            vs.append({"id": r["id"], "number": len(vs) + 1, "files": [],
                       "saved_at": datetime.fromisoformat(r["saved_at"])})
        by_id = {v["id"]: v for vs in versions.values() for v in vs}
        for r in self._exec("SELECT f.version_id, f.filename FROM application_version_files f "
                            "JOIN application_versions v ON v.id = f.version_id "
                            "JOIN applications a ON a.id = v.application_id WHERE a.email = ? "
                            "ORDER BY f.filename", (email,)):
            by_id[r["version_id"]]["files"].append(r["filename"])
        notes: dict[int, list[dict[str, Any]]] = {a["id"]: [] for a in apps}
        for r in self._exec("SELECT n.id, n.application_id, n.created_at, n.text "
                            "FROM application_notes n JOIN applications a "
                            "ON a.id = n.application_id WHERE a.email = ? "
                            "ORDER BY n.created_at DESC, n.id DESC", (email,)):
            notes[r["application_id"]].append(
                {"id": r["id"], "text": r["text"],
                 "created_at": datetime.fromisoformat(r["created_at"])})
        for a in apps:  # sent: which version was ("as sent"), which came after
            vs = versions[a["id"]]
            sent = a["sent_version"] if a["sent_version"] is not None else (
                vs[-1]["id"] if a["sent_at"] and vs else 0)  # sent before it was kept
            for v in vs:
                v["sent"] = ("" if not a["sent_at"] else "as sent" if v["id"] == sent
                             else "after sending" if v["id"] > sent else "")
        return [{**a, "versions": versions[a["id"]][::-1], "notes": notes[a["id"]],
                 "saved_at": datetime.fromisoformat(a["saved_at"]),
                 "sent_at": a["sent_at"] and datetime.fromisoformat(a["sent_at"])}
                for a in apps]

    def application_file(self, email: str, version_id: int, filename: str
                         ) -> dict[str, Any] | None:
        r = self._exec("SELECT f.content_type, f.data FROM application_version_files f "
                       "JOIN application_versions v ON v.id = f.version_id "
                       "JOIN applications a ON a.id = v.application_id "
                       "WHERE a.email = ? AND v.id = ? AND f.filename = ?",
                       (email, version_id, filename)).fetchone()
        return {"content_type": r["content_type"], "data": bytes(r["data"])} if r else None

    def add_note(self, email: str, app_id: int, text: str) -> bool:
        """A note on the user's entry app_id. False if there's no such entry."""
        with self._tx():
            if not self._exec("SELECT 1 FROM applications WHERE email = ? AND id = ?",
                              (email, app_id)).fetchone():
                return False
            self._exec("INSERT INTO application_notes (application_id, created_at, text) "
                       "VALUES (?, ?, ?)", (app_id, _now(), text))
        return True

    def delete_note(self, email: str, note_id: int) -> int | None:
        """Delete one of the user's notes. Its My Jobs entry's id; None if there's no such
        note."""
        with self._tx():
            r = self._exec("SELECT n.application_id FROM application_notes n JOIN applications a "
                           "ON a.id = n.application_id WHERE n.id = ? AND a.email = ?",
                           (note_id, email)).fetchone()
            if r:
                self._exec("DELETE FROM application_notes WHERE id = ?", (note_id,))
        return r["application_id"] if r else None

    def mark_sent(self, email: str, app_id: int, when: str | None = None) -> bool:
        """Mark the user's application sent `when` (now if not given), as its latest version
        stands (sent_version; later uploads are versions after sending), with or without
        files; its job, if it's in gnfj, becomes applied (application sent), no longer saved.
        False if there's no such entry. One sent already keeps its date and version."""
        with self._tx():
            e = self._exec("SELECT id, job_source, job_external_id FROM applications "
                           "WHERE email = ? AND id = ?", (email, app_id)).fetchone()
            if not e:
                return False
            self._exec(f"UPDATE applications SET {SENT_NOW} WHERE id = ? AND sent_at IS NULL",
                       (when or _now(), app_id))
        return True

    def set_sent_date(self, email: str, app_id: int, when: str) -> bool:
        """Change when the user's application was sent. False unless it's marked sent."""
        with self._tx():
            cur = self._exec("UPDATE applications SET sent_at = ? WHERE email = ? AND id = ? "
                             "AND sent_at IS NOT NULL", (when, email, app_id))
        return cur.rowcount == 1

    def unmark_sent(self, email: str, app_id: int) -> bool:
        """Undo marking the user's application sent: no date, no version sent; its job isn't
        applied, and is saved (it's in My Jobs). False if no such entry."""
        with self._tx():
            e = self._exec("SELECT id, job_source, job_external_id FROM applications "
                           "WHERE email = ? AND id = ?", (email, app_id)).fetchone()
            if not e:
                return False
            self._exec("UPDATE applications SET sent_at = NULL, sent_version = NULL "
                       "WHERE id = ?", (app_id,))
        return True

    def add_feedback(self, email: str, page: str, message: str) -> None:
        with self._tx():
            self._exec("INSERT INTO feedback (email, page, message, created_at) "
                       "VALUES (?, ?, ?, ?)",
                       (email, page, message, _now()))

    def feedback(self, q: str = "") -> list[dict[str, Any]]:
        """Feedback sent, newest first; q: only what has it in the message or the user name."""
        sql, args = "SELECT * FROM feedback", []
        if q:  # LOWER: Postgres LIKE is case-sensitive
            sql += " WHERE LOWER(message) LIKE ? ESCAPE '\\' OR LOWER(email) LIKE ? ESCAPE '\\'"
            args = [f"%{_like_literal(q.lower())}%"] * 2
        rows = self._exec(sql + " ORDER BY created_at DESC, id DESC", args).fetchall()
        return [{**r, "created_at": datetime.fromisoformat(r["created_at"])}
                for r in map(dict, rows)]
