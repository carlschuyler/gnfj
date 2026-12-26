"""The database: one class, DB, composed of each owner's part, each with its own tables and
the SQL that writes them, on the shared connection (gnfj.store.Store). Parts come in the
order their tables are made: Jobs first (others refer to jobs).

- Jobs (jobs/store.py): jobs, their facts (scores), each user's fits.
- The worker's store (fetching/store.py): fetch state, the queue of fetched jobs, the inbox
  of scoring requests.
- User prefs (userprefs/store.py): each user's preferences, the rules fits are worked out by.
- The web app's own data (web/webdata.py): users, sessions, flags, My Jobs, resumes, Review,
  feedback, guests.
"""

from gnfj.fetching.store import WorkerStore
from gnfj.jobs.store import Jobs
from gnfj.store import (
    AGE,
    FIT_COLUMNS,
    GUEST_JOB_DAYS,
    JOB_SELECT,
    LOCATION_ALIASES,
    PROVENANCE_FILE,
    SCORE_COLUMNS,
    Counts,
    Kept,
    SqlTimes,
    Store,
    _now,
    _row_to_job,
    sql_times,
)
from gnfj.userprefs.store import UserPrefs
from gnfj.web.webdata import WebData

__all__ = ["AGE", "DB", "FIT_COLUMNS", "GUEST_JOB_DAYS", "JOB_SELECT", "LOCATION_ALIASES",
           "PROVENANCE_FILE", "SCORE_COLUMNS", "Counts", "Kept", "SqlTimes", "_now",
           "_row_to_job", "sql_times"]


class DB(Jobs, WorkerStore, UserPrefs, WebData, Store):
    """Every part on one connection."""
