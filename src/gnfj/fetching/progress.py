"""Fetch progress across sources running side by side. Sources announce the requests they
plan with `expect(n)` as they learn of them (list pages first, then a request per job),
so progress can show requests made out of requests announced."""

import threading
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

current: ContextVar[tuple[Any, str] | None] = ContextVar("progress", default=None)


def expect(requests: int) -> None:
    """The running source plans `requests` more HTTP requests."""
    bound()(requests)


def skip(requests: int) -> None:
    """Planned requests that won't happen after all, e.g. pages past the last one."""
    bound()(-requests)


def note(text: str) -> None:
    """A word from the running source on how it's going, shown with its progress (and when
    it's done), e.g. adzuna's "1,800 new, 500 catch-up". Each replaces the last."""
    if (cur := current.get()) is not None:
        progress, source = cur
        progress.note(source, text)


def bound() -> Callable[[int], None]:
    """`expect` for the running source, callable from the source's own worker threads
    (which don't see the running source)."""
    if (cur := current.get()) is None:
        return lambda requests: None
    progress, source = cur
    return lambda requests: progress.expect(source, requests)


@dataclass
class _Run:
    made: int = 0
    expected: int = 0
    listed: int = 0  # listings so far
    note: str = ""  # the source's own word on how it's going (note)


class Tracker:
    """Counts requests and listings per source. Subclasses display them in `show`, and may
    report each finished source in `finished`; both are called under the lock."""

    def __init__(self, total: int) -> None:
        self.total, self.finished_count, self.requests, self.listings = total, 0, 0, 0
        self.running: dict[str, _Run] = {}
        self.notes: dict[str, str] = {}  # each source's last note, kept when it's done
        self.lock = threading.Lock()  # sources, and some sources' own threads, report at once

    def start(self, source: str) -> None:
        with self.lock:
            self.running[source] = _Run()
            self.show()

    def tick(self, source: str) -> None:
        with self.lock:
            self.requests += 1
            if run := self.running.get(source):
                run.made += 1
            self.show()

    def expect(self, source: str, requests: int) -> None:
        with self.lock:
            if run := self.running.get(source):
                run.expected += requests
            self.show()

    def listed(self, source: str) -> None:
        """The source has one more listing: counted as it comes, not when the source ends."""
        with self.lock:
            self.listings += 1
            if run := self.running.get(source):
                run.listed += 1
            self.show()

    def note(self, source: str, text: str) -> None:
        with self.lock:
            if run := self.running.get(source):
                run.note = text
            self.notes[source] = text
            self.show()

    def done(self, source: str, count: int, error: str | None) -> None:
        with self.lock:
            self.running.pop(source, None)
            self.finished_count += 1
            self.finished(source, count, error)
            self.show()

    def running_text(self) -> str:
        """`workday 40% (120), hn, adzuna (8; 6 new, 2 catch-up)`: requests made out of
        requests announced, listings so far, unless they're all the listings (then the total
        says it), and the source's note."""
        def one(s: str, r: _Run) -> str:
            pct = f" {min(100, r.made * 100 // r.expected)}%" if r.expected > 0 else ""
            own = r.listed and r.listed != self.listings
            said = "; ".join(filter(None, [str(r.listed) if own else "", r.note]))
            return f"{s}{pct}" + (f" ({said})" if said else "")  # retries pass 100
        return ", ".join(one(s, r) for s, r in self.running.items())

    def show(self) -> None:
        pass

    def finished(self, source: str, count: int, error: str | None) -> None:
        pass
