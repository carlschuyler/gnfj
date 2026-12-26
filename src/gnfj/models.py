from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

# A user's flags on a job, each on or off; none: a new job. Saved and applied are the job's
# My Jobs entry (store.FLAG_SQL): saved, it has one not sent; applied, sent (with the date).
# So a job is one or the other; unwanted goes with either (DB.set_flag). Unwanted is "not
# interested" on the pages; it took in "ignored", which was the same.
Flag = Literal["saved", "applied", "unwanted"]
FLAGS: tuple[Flag, ...] = ("saved", "applied", "unwanted")
# The kinds of job the list can include (its Show filter): "other" (no flag, not from a
# hidden company or source), each flag's, and "hidden" (from a hidden company or source, or
# requiring a clearance unless opted in). A job shows if any of its kinds is included.
INCLUDES: tuple[str, ...] = ("other", *FLAGS, "hidden")
DEFAULT_INCLUDE: tuple[str, ...] = ("other", "saved")
# As the pages name them
FLAG_NAMES: dict[str, str] = {"saved": "saved", "applied": "application sent",
                              "unwanted": "not interested"}


def job_name(company: str, title: str) -> str:
    """A job as its application folder and My Jobs entry are named: "Company - Role" (either
    alone if the other's empty; "" if both are)."""
    return " - ".join(p for p in (company.strip(), title.strip()) if p)


@dataclass
class Listing:
    """A job as produced by a source, before persistence."""

    source: str
    external_id: str
    company: str
    title: str
    url: str
    description: str = ""
    location: str = ""
    remote: bool | None = None
    posted_at: datetime | None = None


@dataclass
class Job(Listing):
    id: int = 0
    saved: bool = False  # the user's flags (FLAGS)
    applied: bool = False
    unwanted: bool = False
    score: int | None = None
    verdict: str | None = None
    work_mode: str | None = None
    salary: str | None = None
    summary: str | None = None
    pros: list[str] | None = None
    cons: list[str] | None = None
    level: str = ""  # from scoring (JobScore.level)
    level_guessed: bool = False
    level_why: str = ""

    @property
    def flags(self) -> list[str]:
        """The flags set, in FLAGS' order."""
        return [f for f in FLAGS if getattr(self, f)]


WorkMode = Literal["remote", "hybrid", "onsite", "unknown"]


class JobScore(BaseModel):
    """A job's fit score, from `classify`."""

    model_config = ConfigDict(extra="forbid")

    work_mode: WorkMode
    salary: str = ""
    pay_min: float | None = None  # salary's numbers, per pay_period: "hr", "mo", "" a year
    pay_max: float | None = None
    pay_period: str = ""
    home: bool = False
    relocate: bool = False  # in a place you'd relocate to (Preferences, Relocate)
    remote_us: bool = False  # remote work open to the US (or worldwide, or unrestricted)
    clearance: bool = False  # requires a security clearance
    level: str = ""  # experience level, one of classify.LEVELS; "" if nothing says
    level_guessed: bool = False  # from the years of experience asked, not the title
    level_why: str = ""  # what decided it: the title's words, or the text's
    location_ok: bool
    score: int
    verdict: Literal["strong", "maybe", "weak", "no", "bad location"]
    summary: str
    pros: list[str]
    cons: list[str]
