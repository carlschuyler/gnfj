"""`gnfj worker`: the fetching machine's one long-running process: the pipeline (pipeline.py:
scoring, fitting and saving to Jobs, each in a thread), and alongside, a fetch round at each
of the day's fetch times (config.toml's `[worker] fetch_times`, this machine's local time),
or when Admin's Fetch asks (ASKED, in the Jobs store).

A round missed while the worker wasn't running (the machine off, say) runs as soon as it
starts again: when the last round began before the latest fetch time that's passed. The
first start ever runs none, only noting the time, so a new setup doesn't fetch at once."""

import logging
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from gnfj.db import DB

log = logging.getLogger(__name__)

LAST_ROUND = "last_fetch_round"  # sync_state: when the last round began (local, ISO)
ASKED = "fetch_asked"  # sync_state, in the Jobs store: Admin's Fetch, waiting for a round
ASKED_BY = "fetch_asked_by"  # sync_state, in the Jobs store: the user who asked
# sync_state, in the Jobs store: the version the worker serving it runs, and when it started
# (UTC ISO), for Admin
VERSION = "worker_version"
STARTED = "worker_started"
NAP = 60.0  # seconds at most between looks at the clock


def _at(day: datetime, hhmm: str) -> datetime:
    hours, minutes = (int(p) for p in hhmm.split(":"))
    return day.replace(hour=hours, minute=minutes, second=0, microsecond=0)


def latest_time(times: list[str], now: datetime) -> datetime | None:
    """The latest fetch time at or before `now` (today's, else yesterday's); None if none."""
    if not times:
        return None
    today = [t for hhmm in times if (t := _at(now, hhmm)) <= now]
    return max(today) if today else max(_at(now - timedelta(days=1), hhmm) for hhmm in times)


def round_due(times: list[str], last: datetime | None, now: datetime) -> bool:
    """Whether a round is due: the last began before the latest fetch time that's passed."""
    latest = latest_time(times, now)
    return latest is not None and last is not None and last < latest


def _utc(t: datetime) -> str:
    return t.astimezone(UTC).isoformat(timespec="seconds")


def fetch_rounds(db: DB, times: list[str], fetch: Callable[[], Any],
                 now: Callable[[], datetime] = datetime.now,
                 sleep: Callable[[float], None] = time.sleep,
                 stop: threading.Event | None = None,
                 say: Callable[[str], None] = print,
                 asked: Callable[[], tuple[str, str | None] | None] = lambda: None,
                 fetching: threading.Event | None = None,
                 shown: DB | None = None) -> None:
    """Run `fetch` whenever a round is due (round_due) or `asked()` says so, noting each
    round's start in `db` (the worker's own store), and each round in its fetch_rounds
    (with each source's run, when `fetch` returns them, as pipeline.FetchRound does), and in
    `shown`'s too (the app's database, for Admin's Most recent fetch), until `stop` is set.
    `asked()`: when Admin's Fetch asked (UTC ISO) and who, if it has; `fetching` is set
    while one runs. A failed round is logged; the next comes at its time."""
    stop = stop or threading.Event()
    fetching = fetching or threading.Event()
    while not stop.is_set():
        started = now()
        last, ask = db._sync_state(LAST_ROUND), asked()
        if last is None and not ask:  # the first start: from now on
            db._set_sync_state(LAST_ROUND, started.isoformat(timespec="seconds"))
        elif ask or (last is not None
                     and round_due(times, datetime.fromisoformat(last), started)):
            db._set_sync_state(LAST_ROUND, started.isoformat(timespec="seconds"))
            requested, by = ask or (_utc(latest_time(times, started) or started), None)
            kept = [db, *([shown] if shown is not None else [])]
            ids = [k.start_fetch_round(requested, by, "asked" if ask else "scheduled",
                                       _utc(started)) for k in kept]
            say("fetch round starting")
            fetching.set()
            try:
                done = fetch()
                ended = _utc(now())
                for k, round_id in zip(kept, ids, strict=True):
                    k.finish_fetch_round(round_id, ended, "done", getattr(done, "runs", None))
                say("fetch round done")
            except Exception:
                log.exception("fetch round failed")
                ended = _utc(now())
                for k, round_id in zip(kept, ids, strict=True):
                    k.finish_fetch_round(round_id, ended, "failed")
            finally:
                fetching.clear()
        sleep(NAP)
