import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from gnfj.errors import UserError

LIVE_RELOAD_ENV = "GNFJ_LIVE_RELOAD"
# The app's database (Jobs, User prefs, the web app's data), and the fetch store (the worker's
# own: its fetch state and the queue of fetched jobs; the app's database unless set). Postgres
# URLs: they hold passwords, so they're not in config.toml.
APP_DB_ENV, FETCH_DB_ENV = "GNFJ_APP_DATABASE_URL", "GNFJ_FETCH_DATABASE_URL"
# Set ("1") where a SQLite file must never stand in for the app's database (the Docker image,
# so production's): without GNFJ_APP_DATABASE_URL, nothing runs.
REQUIRE_APP_DB_ENV = "GNFJ_REQUIRE_APP_DATABASE_URL"


FETCH_TIMES = ("08:00", "13:00")  # gnfj worker's fetch rounds, unless config.toml says


@dataclass
class Config:
    db_path: Path = Path("gnfj.db")
    sources: dict[str, dict[str, Any]] = field(default_factory=dict)
    throttle: dict[str, Any] = field(default_factory=dict)  # default, hosts
    # gnfj worker's fetch rounds: each day at these times (HH:MM, the machine's local time)
    fetch_times: list[str] = field(default_factory=lambda: list(FETCH_TIMES))

    @property
    def database(self) -> str:
        """The app's database: $GNFJ_APP_DATABASE_URL, else db_path (SQLite), except where
        $GNFJ_REQUIRE_APP_DATABASE_URL says it's required (UserError)."""
        if url := os.environ.get(APP_DB_ENV):
            return url
        if os.environ.get(REQUIRE_APP_DB_ENV):
            raise UserError(f"set {APP_DB_ENV}: here (${REQUIRE_APP_DB_ENV}) the app's "
                            "database is never a SQLite file")
        return str(self.db_path)

    @property
    def fetch_database(self) -> str:
        """The fetch store: $GNFJ_FETCH_DATABASE_URL, else the app's database."""
        return os.environ.get(FETCH_DB_ENV) or self.database


def load(path: Path | str | None = None) -> Config:
    """The config from `path`, else config.toml; defaults if it's missing."""
    path = Path(path or "config.toml")
    if not path.exists():
        return Config()
    raw = tomllib.loads(path.read_text())
    return Config(
        db_path=Path(raw.get("db_path", "gnfj.db")),
        sources=raw.get("sources", {}),
        throttle=raw.get("throttle", {}),
        fetch_times=raw.get("worker", {}).get("fetch_times", list(FETCH_TIMES)),
    )

