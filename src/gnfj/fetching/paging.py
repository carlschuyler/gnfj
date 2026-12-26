"""Paging a newest-first listing with catch-up, for sources whose lists are free to read
but capped per fetch (himalayas, eightfold, reliefweb, workday without search words).

Each listing reads in two phases, as adzuna's searches do:
- top: from the start down to a page of jobs already known (or all of it with `full`);
- bottom: on from where the last fetch stopped (its cursor, gnfj.cursors), so what a cap or
  Ctrl+C cut short is carried on next time. New jobs push the old down by as many places;
  the jump allows for that, and re-reads a page in case some were taken down.
A listing ends at the page its source says is the last (the cursor then says so). A fetch
reads at most `per_fetch` pages of it. Positions are offsets (jobs from the start);
`aligned` rounds the jump down to a page for APIs that take page numbers.
"""

from typing import Any


class Resume:
    def __init__(self, saved: dict[str, Any] | None, size: int, per_fetch: int | None = None,
                 full: bool = False, aligned: bool = False) -> None:
        self.saved = dict(saved or {})
        self.size, self.per_fetch, self.full, self.aligned = size, per_fetch, full, aligned
        self.offset = 0  # the next to read
        self.top, self.new, self.read = True, 0, 0
        self.cursor: dict[str, Any] = dict(self.saved)

    @property
    def page(self) -> int:
        """The next page, 1-based, for APIs that take page numbers (`aligned`)."""
        return self.offset // self.size + 1

    def step(self, new: int, ended: bool) -> bool:
        """After reading the page at self.offset (`new` of its jobs unknown; `ended` if the
        source says it was the last): go on?"""
        self.read += 1
        if ended:
            self.cursor = {"end": True}
            return False
        self.offset += self.size
        self.cursor = {"offset": self.offset}
        if self.top and not self.full and new == 0:  # caught up with what's known
            self.top = False
            if self.saved.get("end"):
                self.cursor = dict(self.saved)
                return False
            if "offset" in self.saved:  # jump past it, pushed down by the new jobs
                jump = self.saved["offset"] + self.new - self.size
                if self.aligned:
                    jump -= jump % self.size
                self.offset = max(self.offset, jump)
                self.cursor = {"offset": self.offset}
        self.new += new
        return not (self.per_fetch and self.read >= self.per_fetch)
