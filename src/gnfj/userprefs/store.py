"""User prefs: each user's preferences, the rules their fits are worked out by (and the
job list's defaults, hidden companies and sources)."""


import logging

from gnfj.userprefs import (
    DEFAULT_FILTERS,
    HIDDEN_COMPANIES,
    HIDDEN_SOURCES,
    INCLUDE_CLEARANCE,
    PREFERENCE_FIELDS,
    MatchConfig,
    entries,
    parse_match,
)

log = logging.getLogger(__name__)


class UserPrefs:
    """User prefs' tables and the SQL that writes them."""

    TABLES = [
        """
CREATE TABLE IF NOT EXISTS preferences (
    name  TEXT PRIMARY KEY,  -- one of userprefs.PREFERENCE_FIELDS
    value TEXT NOT NULL      -- as edited: one entry per line
)""",
        """
CREATE TABLE IF NOT EXISTS user_preferences (
    -- Each user's preferences (scoring rules, hidden companies and sources, default filters)
    email TEXT NOT NULL,
    name  TEXT NOT NULL,  -- one of userprefs.PREFERENCE_FIELDS
    value TEXT NOT NULL,  -- as edited: one entry per line
    PRIMARY KEY (email, name)
)"""
    ]

    def preferences(self, user: str = "") -> dict[str, str]:
        """`user`'s preferences as edited, by field (userprefs.PREFERENCE_FIELDS); "" for unset."""
        texts = {name: "" for name in PREFERENCE_FIELDS}
        texts |= {r["name"]: r["value"] for r in self._exec(
            "SELECT name, value FROM user_preferences WHERE email = ?", (user,))}
        return texts

    def save_preferences(self, texts: dict[str, str], user: str = "") -> None:
        with self._tx():
            for name in PREFERENCE_FIELDS:
                self._exec("INSERT INTO user_preferences (email, name, value) VALUES (?, ?, ?) "
                           "ON CONFLICT (email, name) DO UPDATE SET value = excluded.value",
                           (user, name, texts.get(name, "")))

    def users_with_rules(self) -> list[str]:
        """The users whose preferences have places, skills or a persona to score against."""
        return sorted(self.rules_by_user())

    def rules_by_user(self) -> dict[str, MatchConfig]:
        """Each user with rules to score against (places, skills or a persona), and their
        rules: every user's preferences read in one statement, not one each."""
        texts: dict[str, dict[str, str]] = {}
        for r in self._exec("SELECT email, name, value FROM user_preferences"):
            texts.setdefault(r["email"], {n: "" for n in PREFERENCE_FIELDS})[r["name"]] = r["value"]
        rules = {u: parse_match(t) for u, t in texts.items()}
        return {u: m for u, m in rules.items() if m.locations or m.skills or m.role or m.career}

    def hidden_companies(self, user: str = "") -> list[str]:
        return entries(self.preferences(user)[HIDDEN_COMPANIES])

    def hide_company(self, company: str, user: str = "") -> None:
        """Add company to Preferences' My Hidden Companies, unless it's there already."""
        self._add_entry(HIDDEN_COMPANIES, company, user)

    def default_filters(self, user: str = "") -> str:
        """The job list's default filters, as a URL query; "" for none."""
        return self.preferences(user)[DEFAULT_FILTERS]

    def set_default_filters(self, query: str, user: str = "") -> None:
        self.save_preferences({**self.preferences(user), DEFAULT_FILTERS: query}, user)

    def include_clearance(self, user: str = "") -> bool:
        return self.preferences(user)[INCLUDE_CLEARANCE] == "1"

    def hidden_sources(self, user: str = "") -> list[str]:
        return entries(self.preferences(user)[HIDDEN_SOURCES])

    def hide_source(self, source: str, user: str = "") -> None:
        """Uncheck source in Preferences' My Sources."""
        self._add_entry(HIDDEN_SOURCES, source, user)

    def _add_entry(self, field: str, value: str, user: str = "") -> None:
        texts = self.preferences(user)
        if value not in entries(texts[field]):
            self.save_preferences({**texts, field: (texts[field].rstrip("\n") + f"\n{value}")
                                   .lstrip("\n")}, user)

    def match(self, user: str = "") -> MatchConfig:
        """What `user`'s jobs are scored against."""
        return parse_match(self.preferences(user))
