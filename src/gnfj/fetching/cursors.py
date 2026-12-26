"""Where a source's searches got to, so the next fetch can resume there (adzuna's paging).

The caller loads each source's cursors (DB.cursors), the running source reads and updates
its own in place through `cursors()`, and the caller saves them after (DB.save_cursors).
Keys and values are the source's own: e.g. a search's params, as JSON, to {"page": 12}.
"""

from contextvars import ContextVar
from typing import Any

current: ContextVar[dict[str, Any] | None] = ContextVar("cursors", default=None)


def cursors() -> dict[str, Any]:
    """The running source's cursors; a throwaway dict outside a fetch."""
    got = current.get()
    return got if got is not None else {}
