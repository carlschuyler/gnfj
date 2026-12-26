"""Which search returned which job: a source records each (job, search) as it reads them,
for working out what each search is worth (good jobs per request, overlap with others).

The caller passes a Hits to the fetch and saves what's gathered with each batch
(DB.save_hits(hits.drain())). Sources record through `record()`, from any thread.
"""

import threading
from contextvars import ContextVar

current: ContextVar[tuple["Hits", str] | None] = ContextVar("hits", default=None)


class Hits:
    def __init__(self) -> None:
        self._rows: list[tuple[str, str, str, str]] = []
        self._lock = threading.Lock()

    def add(self, source: str, external_id: str, search: str, country: str) -> None:
        with self._lock:
            self._rows.append((source, external_id, search, country))

    def drain(self) -> list[tuple[str, str, str, str]]:
        """What's been recorded since the last drain: (source, external_id, search, country)."""
        with self._lock:
            rows, self._rows = self._rows, []
        return rows


def record(external_id: str, search: str, country: str = "") -> None:
    """The running source's search `search` (its cursor key) returned this job."""
    if (cur := current.get()) is not None:
        hits, source = cur
        hits.add(source, external_id, search, country)
