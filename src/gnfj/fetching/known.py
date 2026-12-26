"""Jobs fetched recently, so sources that make a request per job can skip known ones.

A source checks `known().has_id(...)` (or `has_url`, when its list doesn't give the id) and
skips the request on a hit. Hits are recorded, so the caller can mark those jobs as still
listed. Jobs whose details are over REFRESH_DAYS old aren't known, so they're fetched again.
"""

from contextvars import ContextVar
from dataclasses import dataclass, field

REFRESH_DAYS = 7


@dataclass
class Known:
    ids: set[str] = field(default_factory=set)
    urls: set[str] = field(default_factory=set)
    seen_ids: set[str] = field(default_factory=set)
    seen_urls: set[str] = field(default_factory=set)

    def has_id(self, external_id: str) -> bool:
        if external_id in self.ids:
            self.seen_ids.add(external_id)
            return True
        return False

    def has_url(self, url: str) -> bool:
        if url in self.urls:
            self.seen_urls.add(url)
            return True
        return False


current: ContextVar[Known | None] = ContextVar("known", default=None)


def known() -> Known:
    """The running source's known jobs; none outside a fetch."""
    return current.get() or Known()
