"""Rule-based job scoring: no LLM. Every reason it gives is a fact found in the listing.

Configured by [match] in config.toml (see MatchConfig): locations, languages, skills.
"""

import re
from dataclasses import dataclass, field
from functools import cache, lru_cache
from typing import Literal, NamedTuple

from gnfj import personas
from gnfj.models import Job, JobScore
from gnfj.personas import places
from gnfj.personas.tech import TECH
from gnfj.userprefs import MatchConfig

# Raise by hand whenever the rules here change how jobs score: reviews of scores (the Review
# tab) are of one version of the rules, so a new one shows every sampled job unreviewed.
RULES_VERSION = 5

# Languages a listing might require. English is assumed.
LANGUAGES = [
    "Arabic", "Armenian", "Bengali", "Bulgarian", "Burmese", "Cantonese", "Chinese",
    "Croatian", "Czech", "Danish", "Dari", "Dutch", "Estonian", "Farsi", "Finnish", "French",
    "Georgian", "German", "Greek", "Gujarati", "Haitian Creole", "Hausa", "Hebrew", "Hindi",
    "Hungarian", "Icelandic", "Indonesian", "Irish", "Italian", "Japanese", "Kazakh",
    "Khmer", "Korean", "Kurdish", "Lao", "Latvian", "Lithuanian", "Malay", "Mandarin",
    "Marathi", "Mongolian", "Nepali", "Norwegian", "Pashto", "Persian", "Polish",
    "Portuguese", "Punjabi", "Romanian", "Russian", "Serbian", "Slovak", "Slovenian",
    "Somali", "Spanish", "Swahili", "Swedish", "Tagalog", "Tamil", "Telugu", "Thai",
    "Tigrinya", "Turkish", "Ukrainian", "Urdu", "Uzbek", "Vietnamese", "Yoruba",
]
LANGUAGE_NEED = r"(?:fluen\w*|native|proficien\w*|bilingual|speak\w*|written and spoken)"
# Case-sensitive, so "polish" and "turkish" in ordinary prose don't count.
LANGUAGE_NAMES = "(?-i:" + "|".join(LANGUAGES) + ")"
# A language named as needed ("fluent in Spanish", "Spanish speakers")
LANGUAGE_NEAR = re.compile(rf"{LANGUAGE_NEED}\W+(?:\w+\W+){{0,3}}({LANGUAGE_NAMES})\b|"
                           rf"\b({LANGUAGE_NAMES})\W+(?:\w+\W+){{0,2}}{LANGUAGE_NEED}", re.I)

# A clearance requirement. Between "obtain" and "clearance": anything but a sentence's end,
# so an abbreviation's full stops ("U.S.") don't stop it. "Clearance Required:" as a
# heading, unless what follows says none is.
CLEARANCE = re.compile(
    r"\b(TS/SCI|top secret|secret (security )?clearance|security clearance (is )?required|"
    r"active (security )?clearance|(must|ability to) (have|hold|obtain|possess)"
    r"(?:[^.]|(?<=\b[A-Z])\.){0,60}clearance|polygraph|"
    r"Security clearance: (Secret|Top Secret|Q|L)\b|"
    r"clearance required:(?!\s*(no|none|not|n/?a)\b))",
    re.I,
)

HYBRID = re.compile(r"\bhybrid\b|\b\d+ days? (a|per) week in (the |an )?office\b|"
                    r"\bin[- ]office \d+ days\b|\b\d+% of the time\b", re.I)
REMOTE = re.compile(r"\b(fully remote|100% remote|remote[- ]first|work from anywhere|"
                    r"(this|the) (role|position|job) is remote|remote (role|position))\b", re.I)
ONSITE = re.compile(r"\b(on[- ]?site|in[- ]person|in the office)\b", re.I)
# A listing's own Location line ("On-site in Palo Alto, California, United States."): it beats
# a board's "Remote" location, which some boards (Himalayas) give jobs that aren't. Not
# "Hybrid in-office locations include: …", which goes on to allow remote work.
STATED_MODE = re.compile(r"^(?:(on[- ]?site)|(hybrid)) in (?-i:[A-Z])", re.I | re.M)

# Remote jobs: who may work from where. No restriction at all also counts as open, and so
# does a list of US offices ("Remote-Friendly | San Francisco, CA | Seattle, WA").
US_STATES = ("AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS "
             "MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY")
REMOTE_OPEN = re.compile(r"\b(US|USA|U\.S\.|United States|North America|Americas|"
                         r"Worldwide|Global|Anywhere)\b|"
                         rf", (?-i:{'|'.join(US_STATES.split())})\b", re.I)

# Title kinds the candidate wants, with points. First match wins.
ROLE_KINDS = [
    ("language work", 25, r"linguist|translat|locali[sz]|interpret|language specialist|"
                          r"bilingual|transcri|annotat"),
    ("software engineering", 25, r"engineer|developer|architect|programmer|\bSRE\b"),
    ("technical product", 20, r"product manager|product owner|technical product"),
    ("data / search / research", 20,
     r"\bdata (analyst|scien\w*|engineer|wrangl\w*|curat\w*|quality|annotat\w*)|"
     r"\bsearch\b|research|intelligence|osint|"
     r"\b(policy|research|intelligence|data|geospatial|open[- ]source|news) analyst"),
    ("writing / editing", 15, r"writer|editor|reporter|correspondent|journalist"),
]
# Engineer titles that aren't software engineering: selling or supporting a product
NOT_SOFTWARE = re.compile(r"\b(sales|pre-?sales|support)\s+engineer", re.I)
AVOID_TITLE, AVOID_TEXT, AVOID_TEXT_MOST = 20, 5, 15  # points off for avoided terms
UNFAMILIAR, UNFAMILIAR_MOST = 3, 24  # points off per technology not among your skills
# A description's section headings, for what it requires: avoided terms and technologies
# not among your skills cost points only under a requirements heading (or in the title).
# A heading is a short line of its own; its first words say which kind. Bonus wins over
# required ("Preferred qualifications"); any other kind ends the section.
BONUS_HEADING = re.compile(r"^(preferred|desired|nice[- ]to[- ]haves?|bonus|extra credit|"
                           r"pluses|plus|it'?s a plus|even better)\b", re.I)
REQUIRED_HEADING = re.compile(
    r"^(requirements?|required|(minimum|basic|required)?\s*qualifications|must[- ]haves?|"
    r"what (you'll|you will|you) need|you'll need|(what )?we('re| are) looking for|"
    r"you have|what you bring|you bring|who you are)\b", re.I)
OTHER_HEADING = re.compile(
    r"^(about|who we are|what (you'll|you will|you'd|we|we'll) (do|offer)|responsibilities|"
    r"your role|the role|role|our (tech )?stack|tech stack|stack|benefits|perks|"
    r"compensation|salary|pay|why|how we|location|equal|eeo|(the |our )?team|culture|"
    r"mission|overview|day[- ]to[- ]day|interview|(how to )?apply|employment|open to)\b",
    re.I)
# Offered with an alternative, so not required: "NestJS or similar", "React/Next.js" (you
# have React). Between the two: a slash or "or".
ALT_AFTER = re.compile(r"\s*(?:/|,?\s+or\s+)\s*(?:an?\s+|any\s+)?"
                       r"(similar|equivalent|comparable|related|other|another)\b", re.I)
OR_AFTER = re.compile(r"\s*(?:/|,?\s+or\s+)\s*", re.I)
OR_BEFORE = re.compile(r"(?:/|\s+or)\s*$", re.I)
DOMAIN = re.compile(r"\b(geopolitic\w*|foreign (policy|affairs)|international (relations|"
                    r"affairs|development)|national security|diplomac\w*|journalis\w*|"
                    r"newsroom|humanitarian|historian|historical research|"
                    r"open[- ]source intelligence|OSINT|elections?|democracy)\b", re.I)
CONTRACT = re.compile(r"\b(contract(or)?|freelance|part[- ]time|temporary|gig)\b", re.I)

# Experience level, for the Level filter: from the title, first match wins; else guessed from
# the years of experience the text asks for. Roman numerals are case-sensitive ("Engineer II").
LEVELS = ("new-hire", "junior", "senior", "super-senior")
LEVEL_TITLES = [
    ("new-hire", re.compile(r"\b(intern(ship)?|new[- ]grad(uate)?|entry[- ]level|early[- ]career|"
                            r"apprentice(ship)?|graduate program)\b", re.I)),
    ("junior", re.compile(r"\b(junior|jr\.?)(?!\w)", re.I)),
    ("super-senior", re.compile(r"\b(staff|principal|distinguished|fellow|architect)\b", re.I)),
    ("senior", re.compile(r"\b(senior|sr\.?|lead)(?!\w)", re.I)),
    ("senior", re.compile(r"\b(II|III)\b")),
    ("junior", re.compile(r"\bI\b")),  # "Engineer I"; after the words, so "Senior I" is senior
]
NEW_GRAD = re.compile(r"\bnew[- ]grad(uate)?s?\b", re.I)  # in the text: a guess
YEARS = re.compile(r"\b(\d{1,2})\s*\+?\s*(?:(?:-|–|to)\s*\d{1,2}\s*\+?\s*)?years?\b"
                   r"(?:\W+\w+){0,4}?\W+experience", re.I)


@dataclass
class _Tally:
    score: int = 30
    pros: list[str] = field(default_factory=list)
    cons: list[str] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)


def classify(job: Job, m: MatchConfig) -> JobScore:
    text = f"{job.title}\n{job.location}\n{job.description}"
    t = _Tally()

    mode = work_mode(job)
    place = _location(job, mode, m, t)
    home = _place_match(m.home, job.location)  # the On-Site filter's, not the score's: said
    if home:
        t.pros.append(_said(home, "On-Site"))

    # A persona's role sets the title kinds, domains and two bonuses; none: these rules
    role = personas.ROLES.get(m.role)
    kinds = role.kinds if role else ROLE_KINDS
    kind = next(((name, pts) for name, pts, pat in kinds
                 if re.search(pat, job.title, re.I)), None)
    if kind and kind[0] == "software engineering" and NOT_SOFTWARE.search(job.title):
        kind = None
    if kind:
        t.score += kind[1]
        t.pros.append(f"role: {kind[0]}")
    else:
        t.cons.append("role type not on your list")

    # Avoided terms and technologies not among your skills cost points where the job
    # requires them; mentioned anywhere else, they're only noted
    sections = _required_sections(job.description)
    alternatives = _your_names(m)

    def required(names: tuple[str, ...]) -> bool:
        return any(_required(n, job.description, sections, alternatives) for n in names)

    avoided = {a.casefold() for a in m.avoid}
    in_title = [a for a in m.avoid if _has_skill(a, job.title)]
    in_text = [a for a in m.avoid if a not in in_title and _has_skill(a, text)]
    avoid_needed = [a for a in in_text if required((a,))]
    free = [f"{a} (you avoid)" for a in in_text if a not in avoid_needed]
    if in_title:
        t.score -= AVOID_TITLE
        t.blockers.append("title has " + ", ".join(in_title) + " (you avoid)")
    if avoid_needed:
        t.score -= min(AVOID_TEXT_MOST, AVOID_TEXT * len(avoid_needed))
        t.cons.append("requires " + ", ".join(avoid_needed[:5]) + " (you avoid)")

    # An avoided term isn't one of your skills, whatever the skills list says
    skills = [s for s in m.skills if s.casefold() not in avoided and _has_skill(s, text)]
    if skills:
        t.score += min(30, 4 * len(skills))
        t.pros.append("skills: " + ", ".join(skills[:6]) + ("…" if len(skills) > 6 else ""))
    elif kind and kind[0] == "software engineering":
        t.cons.append("none of your skills mentioned")

    if not role or role.tech_penalty:
        unfamiliar = _unfamiliar(text, m, avoided)
        needed = [names[0] for names in unfamiliar
                  if any(_has_skill(n, job.title) for n in names) or required(names)]
        free += [names[0] for names in unfamiliar if names[0] not in needed]
        if needed:
            t.score -= min(UNFAMILIAR_MOST, UNFAMILIAR * len(needed))
            t.cons.append("not among your skills: " + ", ".join(needed[:5])
                          + ("…" if len(needed) > 5 else ""))

    domain = (_pattern(role.domain) if role.domain else None) if role else DOMAIN
    domains = sorted({d.group(0).lower() for d in domain.finditer(text)}) if domain else []
    if domains:
        t.score += min(15, 5 * len(domains))
        t.pros.append("domain: " + ", ".join(domains[:3]))

    _languages(job, text, m, t)

    found_level = level(job)
    if career := personas.CAREERS.get(m.career):
        _career(job, found_level, career, t)

    if ((not role or role.contract_bonus)
            and (CONTRACT.search(job.title) or CONTRACT.search(job.description[:600]))):
        t.score += 5
        t.pros.append("contract / part-time")
    if clearance := CLEARANCE.search(text):
        t.score -= 40
        t.blockers.append(f"requires clearance ({clearance.group(0).strip()[:30]})")
    if free:  # last: a note, not a reason the score is lower
        t.cons.append("also mentions: " + ", ".join(free[:5]) + ("…" if len(free) > 5 else ""))

    score = max(0, min(100, t.score))
    verdict = "bad location" if place is False else band(score)
    cons = t.blockers + t.cons
    return JobScore(
        work_mode=mode,
        salary=found.text if (found := pay(job.description)) else "",
        pay_min=found.low if found else None,
        pay_max=found.high if found else None,
        pay_period=found.period if found else "",
        home=home is not None,
        relocate=_place_match(m.relocate, job.location) is not None,
        remote_us=remote_us(job, mode),
        clearance=clearance is not None,
        level=found_level.name,
        level_guessed=found_level.guessed,
        level_why=found_level.why,
        location_ok=place is not False,
        score=score,
        verdict=verdict,
        summary="; ".join((cons if verdict in ("bad location", "no", "weak") else t.pros)[:2])
        or verdict,
        pros=t.pros[:4],
        cons=cons[:4],
    )


def _career(job: Job, found: "Level", career: personas.Career, t: _Tally) -> None:
    """A persona's career point: its title words, and the job's level against the one wanted
    (one step off: no points)."""
    if career.title and re.search(career.title, job.title, re.I):
        t.score += personas.TITLE_POINTS
        t.pros.append(f"title: {career.title_name}")
    if not found.name:
        return
    off = abs(LEVELS.index(found.name) - LEVELS.index(career.level))
    if off == 0:
        t.score += personas.LEVEL_MATCH
        t.pros.append(f"level: {found.name}, as you want")
    elif off >= 2:
        t.score += personas.LEVEL_FAR
        t.cons.append(f"level: {found.name}; you want {career.level}")


@cache
def _pattern(regex: str) -> re.Pattern[str]:
    return re.compile(regex, re.I)


def band(score: int) -> Literal["strong", "maybe", "weak", "no"]:
    """What a score alone says: the verdict, unless the location rules it out."""
    return "strong" if score >= 75 else "maybe" if score >= 55 else "weak" if score >= 35 else "no"


def work_mode(job: Job) -> str:
    if stated := STATED_MODE.search(job.description):
        return "onsite" if stated.group(1) else "hybrid"
    head = f"{job.title} {job.location}"
    if HYBRID.search(head):
        return "hybrid"
    if re.search(r"\bremote\b", head, re.I):
        return "remote"
    if HYBRID.search(job.description):
        return "hybrid"
    if job.remote or REMOTE.search(job.description):
        return "remote"
    if job.remote is False or ONSITE.search(job.description):
        return "onsite"
    return "unknown"


def _unfamiliar(text: str, m: MatchConfig, avoided: set[str]) -> list[tuple[str, ...]]:
    """The technologies (tech.TECH) the text names that aren't among your skills, by any of
    their names; avoided ones are counted as such instead."""
    yours = {s.casefold() for s in m.skills}
    return [names for names in TECH
            if not ({n.casefold() for n in names} & (yours | avoided))
            and any(_has_skill(n, text) for n in names)]


def _your_names(m: MatchConfig) -> list[str]:
    """Your skills, not avoided ones, by every name tech.TECH knows them by."""
    avoided = {a.casefold() for a in m.avoid}
    yours = [s for s in m.skills if s.casefold() not in avoided]
    folded = {s.casefold() for s in yours}
    return yours + [n for names in TECH if {x.casefold() for x in names} & folded
                    for n in names if n.casefold() not in folded]


def _required_sections(description: str) -> list[tuple[int, int]]:
    """Where the description says what the job requires: from each requirements heading
    to the next heading of another kind (or the end)."""
    sections, start, pos = [], None, 0
    for line in description.splitlines(keepends=True):
        kind = _heading(line)
        if kind and start is not None and kind != "required":
            sections.append((start, pos))
            start = None
        if kind == "required" and start is None:
            start = pos + len(line)
        pos += len(line)
    if start is not None:
        sections.append((start, pos))
    return sections


def _heading(line: str) -> str | None:
    """A line's kind of heading (required, bonus, other), or None: not a heading."""
    s = line.strip().strip("#*_ ").rstrip(":").strip()
    if (not s or len(s) > 60 or len(s.split()) > 8 or s.endswith(".")
            or s[0] in "-•*·▪◦–"):
        return None
    if BONUS_HEADING.search(s):
        return "bonus"
    if REQUIRED_HEADING.search(s):
        return "required"
    return "other" if OTHER_HEADING.search(s) else None


def _required(term: str, text: str, sections: list[tuple[int, int]],
              yours: list[str]) -> bool:
    """Whether `term` is named in a requirements section, other than as an alternative."""
    for found in _word(term, _case(term)).finditer(text):
        s, e = found.span()
        if not any(a <= s < b for a, b in sections) or ALT_AFTER.match(text, e):
            continue
        after = OR_AFTER.match(text, e)
        if after and any(_word(y, _case(y)).match(text, after.end()) for y in yours):
            continue
        before = OR_BEFORE.search(text, max(0, s - 40), s)
        if before and any(_word_end(y, _case(y)).search(text, max(0, s - 60), before.start())
                          for y in yours):
            continue
        return True
    return False


def _case(term: str) -> int:
    return 0 if term != term.lower() else re.I


@cache
def _word_end(term: str, flags: int) -> re.Pattern[str]:
    """`term` as a whole word, at the end of what's searched."""
    return re.compile(rf"(?<!\w){re.escape(term)}\s*$", flags)


def _has_skill(skill: str, text: str) -> bool:
    # "REST", "Elm", "Swift" are ordinary words in lowercase, so capitalized skills match
    # exactly; all-lowercase ones ("distributed systems") match in any case.
    return _word(skill, _case(skill)).search(text) is not None


@cache
def _word(term: str, flags: int) -> re.Pattern[str]:
    """`term` as a whole word, compiled once (scoring matches the same terms in every job)."""
    return re.compile(rf"(?<!\w){re.escape(term)}(?!\w)", flags)


# What key_terms marks, by kind, in the order they win when two overlap at the same start
KEY_TERM_KINDS = ("clearance", "skill", "place", "language", "work mode", "domain")


# The kinds key_terms matches as one pattern for all their terms (_any_word)
ANY_WORD_KINDS = ("skill", "place", "language")


def key_terms(text: str, m: MatchConfig) -> list[tuple[int, int, str]]:
    """Where text names what scoring looks at, as (start, end, kind) in order, not
    overlapping: your skills and places (matched as scoring matches them), languages named
    as needed somewhere in it, clearance, work mode and domain words. For highlighting a
    listing."""
    patterns: dict[str, list[re.Pattern[str]]] = {
        "clearance": [CLEARANCE],
        # as _has_skill: a capitalized skill matches exactly, a lowercase one in any case
        "skill": _any_word(tuple((s, s == s.lower()) for s in m.skills)),
        "place": _any_word(tuple((places.term_name(t), True)
                                 for t in m.preferred_locations + m.locations + m.home)),
        "language": _any_word(tuple((g[0] or g[1], False)
                                    for g in LANGUAGE_NEAR.findall(text))),
        "work mode": [REMOTE, HYBRID, ONSITE, re.compile(r"\bremote\b", re.I)],
        "domain": [DOMAIN],
    }
    found = sorted(((hit.start(), -(hit.end() - hit.start()), KEY_TERM_KINDS.index(kind), kind)
                    for kind, pats in patterns.items() for p in pats
                    for hit in (_every_start(p, text) if kind in ANY_WORD_KINDS
                                else p.finditer(text))
                    if hit.end() > hit.start()))
    out: list[tuple[int, int, str]] = []
    for start, neg_len, _, kind in found:  # longest first at a start, then by kind
        if not out or start >= out[-1][1]:
            out.append((start, start - neg_len, kind))
    return out


def _any_word(terms: tuple[tuple[str, bool], ...]) -> list[re.Pattern[str]]:
    """One pattern for any of the terms (each with whether it matches in any case), as whole
    words, or none for no terms: one pass over a text, not one a term."""
    key = tuple(sorted({(t, i) for t, i in terms if t}))
    return [_any_word_pattern(key)] if key else []


@lru_cache(maxsize=256)  # a set per user's rules, and the languages texts name
def _any_word_pattern(terms: tuple[tuple[str, bool], ...]) -> re.Pattern[str]:
    """Compiled once per set of terms (the job list highlights the same ones in every job).
    Longest first, so at a start the longest term matches."""
    alts = [f"(?i:{re.escape(t)})" if any_case else re.escape(t)
            for t, any_case in sorted(terms, key=lambda ti: -len(ti[0]))]
    return re.compile(rf"(?<!\w)(?:{'|'.join(alts)})(?!\w)")


def _every_start(p: re.Pattern[str], text: str):
    """p's matches at every start (the longest there), overlapping ones too, as finditer
    would give for each term on its own: a match inside another of the same kind may yet be
    the one kept, when another kind's covers the first."""
    at = 0
    while (hit := p.search(text, at)) is not None:
        yield hit
        at = hit.start() + 1


class Level(NamedTuple):
    name: str  # one of LEVELS, "" for none
    guessed: bool  # not from the title
    why: str  # what decided it, for showing: the title's words, or the text's


def level(job: Job) -> Level:
    """The job's experience level: from the title, else from the most years of experience the
    text asks for (the low end of a range): under 1 new-hire, 1-2 junior, 3-9 senior, 10+
    super-senior; else new-hire when the text says new grad."""
    for name, pattern in LEVEL_TITLES:
        if m := pattern.search(job.title):
            return Level(name, False, f"the title: “{m.group(0)}”")
    # Over 30 years: the company's ("50 years of experience serving clients"), not asked
    asks = [m for m in YEARS.finditer(job.description) if int(m.group(1)) <= 30]
    if not asks:
        if m := NEW_GRAD.search(job.description):
            return Level("new-hire", True, f"the text: “{_excerpt(job.description, m)}”")
        return Level("", False, "")
    m = max(asks, key=lambda m: int(m.group(1)))
    most = int(m.group(1))
    name = ("new-hire" if most < 1 else "junior" if most < 3 else "senior" if most < 10
            else "super-senior")
    return Level(name, True, f"the years of experience asked: “{_excerpt(job.description, m)}”")


def _excerpt(text: str, m: re.Match[str], most: int = 160) -> str:
    """The sentence (or line) around a match, cut to about `most` characters."""
    start = max(text.rfind(c, 0, m.start()) for c in ".\n!?") + 1
    ends = [i for c in ".\n!?" if (i := text.find(c, m.end())) != -1]
    end = min(ends) + 1 if ends else len(text)
    sentence = " ".join(text[start:end].split())
    return sentence if len(sentence) <= most else sentence[:most - 1].rstrip() + "…"


def remote_us(job: Job, mode: str) -> bool:
    """Remote work open to the US: says so, worldwide, or remote with no place named."""
    loc = job.location
    if not (mode == "remote" or re.search(r"\bremote\b", loc, re.I)):
        return False
    if STATED_MODE.search(job.description):  # on site or hybrid, whatever the location says
        return False
    if REMOTE_OPEN.search(loc):
        return True
    return mode == "remote" and not _remote_where(loc)


def _remote_where(loc: str) -> str:
    """The place a remote location is limited to: "India (REMOTE / ONSITE)" -> "India"."""
    where = re.sub(r"\b(remote|on[- ]?site|hybrid)\b", "", loc, flags=re.I)
    return " ".join(re.sub(r"[()/|]+", " ", where).strip(" ,;-–").split())


NEAR_MILES = 15  # a job this close to one of your places is there, named or not


@dataclass(frozen=True)
class PlaceMatch:
    """How a job's location matched a list of your places: `term`, the list's entry, in
    `part`, the part of the location; complete (its state or country agrees, or it's near
    one of the list's places), near (named nowhere in the list, but within NEAR_MILES of
    `term`, `miles` away) or incomplete (the name matches but the location doesn't say
    where: no state, or several places have the name)."""
    term: str
    part: str
    kind: Literal["complete", "near", "incomplete"]
    miles: float = 0.0


_RANK = {"complete": 3, "near": 2, "incomplete": 1}


def _place_match(terms: list[str], loc: str) -> PlaceMatch | None:
    """The best match of a job's location with a list of places, part by part ("Richmond,
    VA; Glendale Heights, IL"): by name, checked against where the part is (places.resolve)
    and where the list's places are (places.region), so "Glendale" doesn't match "Glendale
    Heights, Illinois" for a list around Denver; by distance, for a part near one of them."""
    if not terms or not loc.strip():
        return None
    reg = places.region(tuple(terms))
    best: PlaceMatch | None = None
    for part in places.PART_SEPARATORS.split(loc.strip()):
        found = _part_match(reg, part) if part else None
        if found and (best is None or _RANK[found.kind] > _RANK[best.kind]):
            best = found
            if best.kind == "complete":
                break
    return best


def _part_match(reg: places.Region, part: str) -> PlaceMatch | None:
    # Each entry by the place it names ("Glendale" for "Glendale, CO": its state is checked
    # against where the part is, below)
    hits = reg.hits(part)
    regions = [t for t in hits if places.region_term(t)]
    names = [t for t in hits if not places.region_term(t)]
    res = places.resolve(part)
    if res is not None:  # the entry naming the part's own place first ("Glendale, Denver")
        names.sort(key=lambda t: places.term_name(t).lower() != res.name.lower())
    areas = [t for t in regions if places.region_term(t)[0] == "area"]
    if areas:  # a region outside the US ("Ontario"), matched by its name as written
        return PlaceMatch(areas[0], part, "complete")
    if res is not None and res.exact:  # where the part is, known
        # In the list's states or countries: wherever the part may be ("El Paso County" is
        # Colorado's and Texas's: not inside Colorado for sure)
        inside = (res.states and res.states <= reg.states
                  or not res.states and res.countries and res.countries <= reg.countries)
        near = reg.nearest(res.points, NEAR_MILES) if res.points else None
        known = reg.states | reg.hints
        if names and (near or not res.points and (res.states and res.states <= known
                                                  or res.countries & reg.countries)):
            return PlaceMatch(names[0], part, "complete")
        if names and not res.points and res.states & known:  # one of its states may be
            return PlaceMatch(names[0], part, "incomplete")
        if inside:  # in a state or country the list names whole ("Pueblo, CO": Colorado)
            whole = regions[0] if regions else next(
                reg.terms[c] for c in (*res.states, *res.countries) if c in reg.terms)
            return PlaceMatch(whole, part, "complete")
        if near:
            return PlaceMatch(near[0], part, "near", near[1])
        return None  # a name of the list's, but somewhere else (Glendale Heights, IL)
    if regions:
        return PlaceMatch(regions[0], part, "complete")
    # The name, where the part doesn't say where: incomplete, if the part is only the name or
    # the entry didn't say where either ("Glendale"); not an entry saying where ("Windsor,
    # CO") for a part that adds what isn't understood ("Windsor, Windsor & Maidenhead")
    only_name = "," not in part.strip()
    names = [t for t in names if only_name or places.term_name(t) == t]
    if names:
        return PlaceMatch(names[0], part, "incomplete")
    return None


def _said(found: PlaceMatch, label: str = "location", note: str = "") -> str:
    """The explanation's line for a place match: "location: Denver", "location: Glendale
    (no state given), in “Glendale”", "location: near Louisville (4 miles), in “…”"."""
    notes = [n for n in (note, "no state given" if found.kind == "incomplete" else "") if n]
    what = (f"near {found.term} ({found.miles:.0f} miles)" if found.kind == "near"
            else found.term)
    where = "" if found.part.lower() in {found.term.lower(),
                                         places.term_name(found.term).lower()} else (
        f", in “{found.part[:60]}{'…' if len(found.part) > 60 else ''}”")
    return f"{label}: {what}{f' ({", ".join(notes)})' if notes else ''}{where}"


def _location(job: Job, mode: str, m: MatchConfig, t: _Tally) -> bool | None:
    """True/False if the location is/isn't on the list; None if the listing doesn't say."""
    loc = job.location.strip()
    if preferred := _place_match(m.preferred_locations, loc):
        t.score += 5 if preferred.kind == "incomplete" else 10  # no state: half
        t.pros.append(_said(preferred, note="top choice"))
        return True
    if ok := _place_match(m.locations, loc):
        t.pros.append(_said(ok))
        return True
    if moving := _place_match(m.relocate, loc):
        t.pros.append(_said(moving, note="relocate"))
        return True
    says_remote = re.search(r"\bremote\b", loc, re.I)
    if (says_remote or mode == "remote") and REMOTE_OPEN.search(loc):
        t.pros.append("remote, open to US")  # even with an office option ("HYBRID or REMOTE (US)")
        return True
    if mode == "remote":
        if not (where := _remote_where(loc)):
            t.pros.append("remote, open to US")  # no restriction stated
            return True
        t.cons.append(f"remote only from {where[:40]}")
        return False
    if not loc or re.fullmatch(r"(multiple|various) locations?", loc, re.I):
        t.cons.append("location not stated")
        return None
    if not (m.preferred_locations or m.locations or m.relocate or m.home):
        return None  # no places given (e.g. a guest who left it blank): where it is doesn't count
    t.cons.append(f"location: {loc[:40]}, not on your list")
    return False


@cache
def _language(lang: str) -> re.Pattern[str]:
    return re.compile(rf"\b{lang}\b")


def _languages(job: Job, text: str, m: MatchConfig, t: _Tally) -> None:
    have = {k.lower(): v for k, v in m.languages.items()}
    in_title = {lang for lang in LANGUAGES if _language(lang).search(job.title)}
    needed = in_title | {g[0] or g[1] for g in LANGUAGE_NEAR.findall(text)}
    for lang in sorted(needed):
        level = have.get(lang.lower())
        if level is None:
            t.score -= 40 if lang in in_title else 20
            t.blockers.append(f"requires {lang}; not one of yours")
        elif level == "fluent":
            t.score += 15
            t.pros.append(f"uses your {lang}")
        else:  # needed at a level you don't have
            t.score -= 15
            t.cons.append(f"needs {lang}; yours is {level}")


# Salary: a pay range anywhere in the text, or a single amount on a "Salary:" line.
_NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"
_CODE = r"USD|EUR|GBP|CAD|AUD"
_AMOUNT = rf"([$€£])?\s?({_NUM})\s?([kK])?(?!\s?(?:[MmBb]\b|million|billion))"
_RANGE = re.compile(
    rf"{_AMOUNT}\s*(?:{_CODE})?\s*(?:-to-|-|–|—|\bto\b|\band\b)\s*{_AMOUNT}\s*({_CODE})?",
    re.I)
_HEADER = re.compile(r"^(?:Salary|Compensation|Pay(?: range)?):\s*(.+)$", re.I | re.M)
_SYMBOL = {"USD": "$", "EUR": "€", "GBP": "£", "CAD": "CA$", "AUD": "A$"}


class Pay(NamedTuple):
    text: str  # e.g. "$150K–$200K", "€80K", "$40–$60/hr"
    low: float
    high: float
    period: str  # "hr", "mo", or "" for a year


def salary(text: str) -> str:
    """e.g. "$150K–$200K", "€80K", "$40–$60/hr"; "" when the listing doesn't say."""
    found = pay(text)
    return found.text if found else ""


def pay(text: str) -> Pay | None:
    """The listing's pay, or None when it doesn't say."""
    for line in _HEADER.findall(text):
        if found := _parse_pay(line, header=True):
            return found
    for m in _RANGE.finditer(text):
        if found := _parse_pay(text[m.start():m.end() + 40], header=False):
            return found
    return None


def _parse_pay(s: str, header: bool) -> Pay | None:
    m = _RANGE.match(s.strip()) or _RANGE.search(s)
    if m:
        sym1, a, k1, sym2, b, k2, code = m.groups()
        tail = s[m.end():m.end() + 40]
    elif header and (m := re.search(_AMOUNT, s)):
        sym1, a, k1 = m.groups()
        sym2, b, k2, code = sym1, a, k1, None
        tail = s[m.end():m.end() + 40]
    else:
        return None
    if not code and (c := re.search(rf"\b({_CODE})\b", tail)):
        code = c.group(1)
    sym = sym1 or sym2
    if not (sym or code or header):
        return ""  # a bare number range isn't pay
    lo, hi = (_value(a, k1 or k2), _value(b, k2 or k1))
    if lo > hi:
        return None
    after = (tail + s[:m.start()][-20:]).lower()
    if re.search(r"hour|\bhr\b|/hr|hourly", after):
        period, ok = "/hr", 5 <= lo and hi <= 1000
    elif re.search(r"month|/mo\b", after):
        period, ok = "/mo", 500 <= lo and hi <= 100_000
    else:
        period, ok = "", 10_000 <= lo and hi <= 2_000_000
    if not ok:
        return None
    unit = _SYMBOL.get((code or "").upper(), sym or "$")
    if code and code.upper() == "CAD" and sym == "$":
        unit = "CA$"

    def fmt(n: float) -> str:
        if period:
            return f"{unit}{n:g}"
        return f"{unit}{round(n / 1000)}K"

    text = (fmt(lo) if lo == hi else f"{fmt(lo)}–{fmt(hi)}") + period
    return Pay(text, lo, hi, period.lstrip("/"))


def _value(num: str, k: str | None) -> float:
    n = float(num.replace(",", ""))
    return n * 1000 if k else n
