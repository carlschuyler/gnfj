"""User prefs: each user's preferences (Preferences), and the rules their fits are worked out
by (MatchConfig, parse_match, rules_key). Their table is the store's (store.py)."""

import hashlib
import json
from dataclasses import asdict, dataclass, field


@dataclass
class MatchConfig:
    """What `classify` scores against. Whole words; places match in any case, skills with
    a capital letter match exactly."""

    preferred_locations: list[str] = field(default_factory=list)  # bonus points
    locations: list[str] = field(default_factory=list)  # acceptable
    relocate: list[str] = field(default_factory=list)  # acceptable, moving there; a filter
    languages: dict[str, str] = field(default_factory=dict)  # name -> "fluent", other level
    home: list[str] = field(default_factory=list)  # for the "On-Site" filter
    skills: list[str] = field(default_factory=list)
    avoid: list[str] = field(default_factory=list)  # terms that cost points (classify)
    # A persona (personas.ROLES, personas.CAREERS' keys); "": none, classify's own rules
    role: str = ""
    career: str = ""


# Raised when scoring (classify) gives something else for the same rules, so every fit from
# before counts as stale (Admin's Profiles changed since scored) and isn't copied. 2: places
# matched by where a location is (places.resolve), lower points with no state. 3: avoided
# terms and technologies not among your skills cost points only where the job requires them.
SCORING_VERSION = 3


def rules_key(m: MatchConfig) -> str:
    """A fingerprint of scoring rules, and of how scoring applies them (SCORING_VERSION): the
    same for equal rules, else (all but surely) different. Each fit records the rules' it
    was worked out under, so one can be copied to another user with the same rules
    (DB.copy_fits), and stale ones told apart."""
    text = json.dumps({"version": SCORING_VERSION, **asdict(m)}, sort_keys=True,
                      ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


# The scoring rules as kept and edited (Preferences): one entry per line, "#" lines are
# notes; languages are "Spanish: fluent" lines.
MATCH_FIELDS = ("home", "preferred_locations", "locations", "relocate", "skills", "avoid",
                "languages")
# The persona, if any: a personas.ROLES key and a personas.CAREERS key ("" for none)
PERSONA_ROLE, PERSONA_CAREER = "persona_role", "persona_career"
# Not scoring: companies whose jobs the job list leaves out (the Company filter's Hide).
HIDDEN_COMPANIES = "hidden_companies"
# Sources unchecked in My Sources: also left out of the job list.
HIDDEN_SOURCES = "hidden_sources"
# Opt-in: "1" to list jobs that require a security clearance, which are left out otherwise.
INCLUDE_CLEARANCE = "include_clearance"
# The job list's filters when it opens with none set, as a URL query ("remote=home&age=7");
# saved from the list's "Make these my defaults".
DEFAULT_FILTERS = "default_filters"
PREFERENCE_FIELDS = (*MATCH_FIELDS, PERSONA_ROLE, PERSONA_CAREER, HIDDEN_COMPANIES,
                     HIDDEN_SOURCES, INCLUDE_CLEARANCE, DEFAULT_FILTERS)


def entries(text: str) -> list[str]:
    """A preference's entries: its lines, trimmed, without blanks and # notes."""
    return [s for line in text.splitlines() if (s := line.strip()) and not s.startswith("#")]


def parse_match(texts: dict[str, str]) -> MatchConfig:
    """MatchConfig from each field's text (see MATCH_FIELDS). Raises ValueError on a language
    line without a level."""
    def lines(name: str) -> list[str]:
        return entries(texts.get(name, ""))

    languages = {}
    for line in lines("languages"):
        name, sep, level = line.partition(":")
        if not (sep and name.strip() and level.strip()):
            raise ValueError(f'"{line}": write a language as "Spanish: fluent"')
        languages[name.strip()] = level.strip().lower()
    return MatchConfig(preferred_locations=lines("preferred_locations"),
                       locations=lines("locations"), relocate=lines("relocate"),
                       languages=languages,
                       home=lines("home"), skills=lines("skills"), avoid=lines("avoid"),
                       role=texts.get(PERSONA_ROLE, "").strip(),
                       career=texts.get(PERSONA_CAREER, "").strip())


# Set by `serve --reload` for its server: pages then reload themselves on changes.
