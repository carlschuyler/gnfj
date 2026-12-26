"""A guest's places to work, suggested from what they type (the guest form's Lookup): each US
ZIP code or city, or a city elsewhere with its country ("Naples Italy", "Naples, IT"), becomes
every place within RADIUS_MILES of it, by name, nearest first, then its state's or region's
name. Deterministic, from GeoNames' data (geonames.org, CC BY 4.0; tools/places_data.py).

Recall over precision: bare names ("Superior"), which match a job's location however it's
written ("Superior, CO", "Superior, Boulder County"), and "St."/"Saint", "Ft."/"Fort" both;
places are matched against a job's location only (classify), so a common word costs little."""

from __future__ import annotations

import gzip
import math
import re
import unicodedata
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

DATA = Path(__file__).parent / "data"
RADIUS_MILES = 50
# A US state alone becomes its largest metro areas: its biggest places, one per area (none
# within METRO_GAP_MILES of a bigger one taken), at most STATE_METROS of them
STATE_METROS, METRO_GAP_MILES = 8, 25

STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California",
    "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware", "DC": "District of Columbia",
    "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois",
    "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana",
    "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan",
    "MN": "Minnesota", "MS": "Mississippi", "MO": "Missouri", "MT": "Montana",
    "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire", "NJ": "New Jersey",
    "NM": "New Mexico", "NY": "New York", "NC": "North Carolina", "ND": "North Dakota",
    "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania",
    "PR": "Puerto Rico", "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota",
    "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia",
    "WA": "Washington", "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming"}
STATE_CODES = {**{c.lower(): c for c in STATES}, **{n.lower(): c for c, n in STATES.items()}}
# Other names people write for a country than GeoNames' (keys as compared: lower case)
COUNTRY_ALIASES = {"uk": "GB", "england": "GB", "scotland": "GB", "wales": "GB",
                   "great britain": "GB", "britain": "GB", "usa": "US", "u s a": "US",
                   "united states of america": "US", "america": "US", "holland": "NL",
                   "the netherlands": "NL", "czechia": "CZ", "korea": "KR", "russia": "RU",
                   "vietnam": "VN", "uae": "AE"}

ZIP = re.compile(r"(\d{5})(?:-\d{4})?")


@dataclass(frozen=True)
class City:
    name: str
    ascii: str
    country: str  # ISO code
    region: str  # GeoNames' admin1 code: a US state's postal code, else theirs
    lat: float
    lon: float
    population: int


@dataclass(frozen=True)
class Zip:
    state: str
    lat: float
    lon: float


def _rows(name: str) -> list[list[str]]:
    with gzip.open(DATA / name, "rt", encoding="utf-8") as f:
        return [line.rstrip("\n").split("\t") for line in f if not line.startswith("#")]


@cache
def cities() -> list[City]:
    return [City(n, a, c, r, float(la), float(lo), int(p)) for n, a, c, r, la, lo, p in
            _rows("cities.tsv.gz")]


@cache
def zips() -> dict[str, Zip]:
    return {z: Zip(s, float(la), float(lo)) for z, s, la, lo in _rows("us-zips.tsv.gz")}


@cache
def countries() -> dict[str, str]:
    """Country code -> name."""
    return dict(_rows("countries.tsv.gz"))


@cache
def regions() -> dict[tuple[str, str], str]:
    """(country, region code) -> the region's name (a state, province, ...)."""
    return {(c, r): n for c, r, n in _rows("regions.tsv.gz")}


def _plain(name: str) -> str:
    """The name without accents: "Zürich" -> "Zurich", "São Paulo" -> "Sao Paulo"."""
    return "".join(ch for ch in unicodedata.normalize("NFKD", name)
                   if not unicodedata.combining(ch))


def _key(name: str) -> str:
    """A name as compared: any case or accents, spaces, commas and periods aside, St./Ft. as
    Saint/Fort."""
    name = re.sub(r"[.,\s]+", " ", _plain(name).lower()).strip()
    return re.sub(r"^st ", "saint ", re.sub(r"^ft ", "fort ", name))


@cache
def _country_codes() -> dict[str, str]:
    """A country's name or code, as compared (_key) -> its code."""
    return {**{_key(n): c for c, n in countries().items()},
            **{c.lower(): c for c in countries()}, **COUNTRY_ALIASES}


@cache
def _by_name() -> dict[str, list[City]]:
    found: dict[str, list[City]] = {}
    for c in cities():
        for key in {_key(c.name), _key(c.ascii)}:
            found.setdefault(key, []).append(c)
    return found


def _splits(piece: str) -> list[tuple[str, str]]:
    """(name, what follows it) ways to read `piece`: after its last comma, or its last one to
    three words ("Boulder CO", "Salt Lake City Utah", "Naples Italy", "Rome, Lazio, Italy")."""
    if "," in piece:
        name, _, rest = piece.rpartition(",")
        return [(name.strip(), rest.strip())]
    words = piece.split()
    return [(" ".join(words[:-n]), " ".join(words[-n:])) for n in (3, 2, 1) if len(words) > n]


def _biggest(name: str, country: str, region: str | None = None) -> City | None:
    same = [c for c in _by_name().get(_key(name), []) if c.country == country
            and (region is None or c.region == region)]
    return max(same, key=lambda c: c.population) if same else None


def _city(piece: str) -> City | None:
    """The city `piece` names: in the US, with or without its state ("Boulder", "Boulder,
    CO", "Boulder Colorado"); elsewhere only with its country ("Naples Italy", "Naples, IT",
    "Toronto CA": a US state first, so "Naples FL" is Florida's). Of those with the name
    there, the most populous."""
    splits = _splits(piece)
    for name, state in splits:  # in a US state
        if (code := STATE_CODES.get(state.lower())) and (city := _biggest(name, "US", code)):
            return city
    for name, country in splits:  # with its country
        if (code := _country_codes().get(_key(country))) and (city := _biggest(name, code)):
            return city
        if "," in name:  # "Rome, Lazio, Italy": the region aside
            if code and (city := _biggest(name.rpartition(",")[0], code)):
                return city
    return _biggest(piece, "US")  # a US city alone


def _region_name(city: City) -> str:
    if city.country == "US":
        return STATES.get(city.region, "")
    return regions().get((city.country, city.region), "")


def _miles(a: tuple[float, float], b: tuple[float, float]) -> float:
    (la1, lo1), (la2, lo2) = (tuple(map(math.radians, p)) for p in (a, b))
    h = math.sin((la2 - la1) / 2) ** 2 + (math.cos(la1) * math.cos(la2)
                                         * math.sin((lo2 - lo1) / 2) ** 2)
    return 3958.8 * 2 * math.asin(math.sqrt(h))


def _variants(city: City) -> list[str]:
    """The ways a job's location may write the city: its name, without accents ("Zurich"),
    GeoNames' ASCII spelling ("Zuerich"), without a note in brackets ("Middlebury" for
    "Middlebury (village)"), and St./Saint, Ft./Fort the other way."""
    out: list[str] = []
    names = [city.name, _plain(city.name), city.ascii]
    names += [bare for n in names if (bare := re.sub(r"\s*\([^)]*\)$", "", n)) != n]
    for name in dict.fromkeys(names):
        out.append(name)
        for short, long in (("St.", "Saint"), ("Ft.", "Fort")):
            if name.startswith(short + " "):
                out.append(long + name[len(short):])
            elif name.startswith(long + " "):
                out.append(short + name[len(long):])
    return list(dict.fromkeys(out))


def qualified(city: City) -> list[str]:
    """How Lookup writes a place, so a list says which one it means: "Glendale, CO" (a US
    state's code), "Naples, Italy" (elsewhere, the country), each way of writing the name
    (_variants)."""
    where = city.region if city.country == "US" else countries().get(city.country, city.country)
    return [f"{name}, {where}" for name in _variants(city)]


def term_name(term: str) -> str:
    """The place a list entry names, as a job's location would: "Glendale" for "Glendale,
    CO" (the state is checked apart, places.resolve); the entry itself otherwise."""
    r = resolve(term)
    return r.name if r is not None and r.exact and r.points else term


def near(point: tuple[float, float], radius: float = RADIUS_MILES) -> list[City]:
    """The places within `radius` miles of `point`, nearest first."""
    lat, lon = point
    box = radius / 69 + 0.01  # degrees of latitude: a quick cut before measuring
    dist = [(_miles(point, (c.lat, c.lon)), i, c) for i, c in enumerate(cities())
            if abs(c.lat - lat) <= box and (abs(c.lon - lon) <= box / max(
                math.cos(math.radians(lat)), 0.01) or abs(lat) > 80)]
    return [c for d, _, c in sorted(dist) if d <= radius]


def _states(piece: str) -> list[str] | None:
    """The US states `piece` names, if that's all it is: full names, one or several
    ("Oregon", "oregon vermont", "Oregon, Vermont and Idaho"); None otherwise. Not the
    two-letter codes alone: "OR", "IN", "ME" are words too."""
    words = [w for w in re.split(r"[\s,;/&]+", piece.lower()) if w and w != "and"]
    names = {n.lower(): c for c, n in STATES.items()}
    found, i = [], 0
    while i < len(words):
        for n in (3, 2, 1):  # "District of Columbia", "New York", "Ohio"
            if (code := names.get(" ".join(words[i:i + n]))) and i + n <= len(words):
                found.append(code)
                i += n
                break
        else:
            return None
    return found or None


@cache
def state_metros(code: str) -> list[City]:
    """A US state's largest metro areas: its places by size, each but those within
    METRO_GAP_MILES of a bigger one taken (Beaverton is Portland's), at most STATE_METROS."""
    taken: list[City] = []
    for c in sorted((c for c in cities() if c.country == "US" and c.region == code),
                    key=lambda c: -c.population):
        if all(_miles((c.lat, c.lon), (t.lat, t.lon)) > METRO_GAP_MILES for t in taken):
            taken.append(c)
            if len(taken) == STATE_METROS:
                break
    return taken


def suggest(text: str) -> list[str]:
    """Places to work for what a guest typed: each line (or ;-separated piece) that's a US
    ZIP code or city, or a city elsewhere with its country, becomes the places within
    RADIUS_MILES of it, nearest first, each with its state or country (qualified), then its
    state's or region's name ("Colorado", "Campania": any job there); a US state's name, or
    several, becomes each state's name and its largest metro areas (state_metros); any other
    (a country, a place already in the list) is kept as typed. No repeats."""
    out: list[str] = []
    for piece in (p.strip() for line in text.splitlines() for p in line.split(";")):
        if not piece:
            continue
        point, region = None, ""
        if states := _states(piece):
            names = [n for code in states for n in [
                STATES[code], *(q for c in state_metros(code) for q in qualified(c))]]
        elif (z := ZIP.fullmatch(piece)) and z[1] in zips():
            at = zips()[z[1]]
            point, region = (at.lat, at.lon), STATES.get(at.state, "")
        elif (city := _city(piece)) is not None:
            point, region = (city.lat, city.lon), _region_name(city)
        if not states:
            names = [piece] if point is None else [
                *(q for c in near(point) for q in qualified(c)), *([region] if region else [])]
        seen = {o.lower() for o in out}
        for n in names:  # no repeats, within a piece's names too (Zurich's region: Zurich)
            if n.lower() not in seen:
                seen.add(n.lower())
                out.append(n)
    return out


# ---- Resolving where a job is, for scoring (classify): a location's parts, and a user's
# list of places, to points and states, so a name that also names somewhere else
# ("Glendale" in "Glendale Heights, Illinois") isn't taken for one of the user's places.

PART_SEPARATORS = re.compile(r"\s*[;|/\n]\s*")
STATE_CODE = re.compile(r"(?<![A-Za-z])(?:US-)?([A-Z]{2})(?![A-Za-z])")  # "CO", "US-CO"
CODE_FIRST = re.compile(r"^(?:US-)?([A-Z]{2})-(.+)$")  # "CO-Denver", "US-CO-Boulder"
US_NAMES = {"us", "usa", "u s a", "united states", "united states of america", "america"}
CONTEXT_MILES = 30  # "Glendale, Denver": the Glendale within this of a Denver


@dataclass(frozen=True)
class Resolved:
    """Where a location part is: its candidate points (one if `exact` by a ZIP code or a
    state or country given), the US states and countries they're in, and the place's name
    as the part gives it. Points can be none when only the state is known."""
    name: str
    points: tuple[tuple[float, float], ...]
    states: frozenset[str]
    countries: frozenset[str]
    exact: bool


def _state_in(text: str) -> str | None:
    """A US state the text names: a two-letter code in capitals ("IL", "US-IL") or a full
    name, as a whole word ("Illinois"; "West Virginia" before "Virginia")."""
    for code in STATE_CODE.findall(text):
        if code in STATES:
            return code
    low = text.lower()
    return next((c for n, c in _state_names() if re.search(rf"(?<!\w){re.escape(n)}(?!\w)", low)),
                None)


@cache
def _state_names() -> list[tuple[str, str]]:
    """(full name in lower case, code), the longest names first."""
    return sorted(((n.lower(), c) for c, n in STATES.items()), key=lambda nc: -len(nc[0]))


def _country_in(segments: list[str]) -> str | None:
    """A country, other than the US, one of the segments names (its name or code)."""
    for s in segments:
        key = _key(s)
        if key in US_NAMES:
            continue
        if (code := _country_codes().get(key)) and code != "US":
            return code
    return None


def _resolved(name: str, found: list[City], exact: bool) -> Resolved:
    return Resolved(name, tuple((c.lat, c.lon) for c in found),
                    frozenset(c.region for c in found if c.country == "US"),
                    frozenset(c.country for c in found), exact)


@cache
def counties() -> dict[str, frozenset[str]]:
    """A US county's name (as compared, _key) -> the states that have one by that name."""
    found: dict[str, set[str]] = {}
    for name, state in _rows("us-counties.tsv.gz"):
        found.setdefault(_key(name), set()).add(state)
    return {k: frozenset(v) for k, v in found.items()}


COUNTY = re.compile(r"\s+(county|parish|borough)$", re.I)


def _whole_state(text: str) -> str | None:
    """The US state `text` is, all of it: its code in capitals or its full name."""
    if text in STATES:
        return text
    return STATE_CODES.get(_key(text)) if _key(text) in {n.lower() for n in STATES.values()} \
        else None


@cache
def resolve(part: str) -> Resolved | None:
    """Where a part of a job's location is ("Glendale Heights, Illinois, USA, 60139",
    "Denver, CO", "CO-Denver", "IL, Chicago", "Superior, Boulder County", "Glendale, Denver",
    "Naples, Italy", "Colorado"), from the strongest evidence: a US ZIP code; a state alone;
    the place with its state, county or country; the place near the city named after it;
    the place alone, exact only if just one has its name and nothing else in the part is
    left unexplained ("Monument, Central London" isn't Monument, CO). None if nothing in it
    is known."""
    part = part.strip()
    if not part:
        return None
    segments = [s.strip() for s in part.split(",") if s.strip()]
    us = any(_key(s) in US_NAMES for s in segments)  # "USA, Washington DC", "Denver, US"
    segments = [s for s in segments if _key(s) not in US_NAMES] or segments
    if (m := CODE_FIRST.match(segments[0])) and m[1] in STATES:  # "CO-Denver"
        segments = [m[2], m[1], *segments[1:]]
    if (state := _whole_state(segments[0])) is not None:  # "Colorado", "IL, Chicago"
        rest = [s for s in segments[1:] if _key(s) not in US_NAMES]
        if not rest:
            return Resolved(STATES[state], (), frozenset({state}), frozenset({"US"}), True)
        segments = [rest[0], state, *rest[1:]]
    name, rest = segments[0], segments[1:]
    for z in re.findall(r"(?<!\d)(\d{5})(?:-\d{4})?(?!\d)", part):
        if (at := zips().get(z)) is not None:
            return Resolved(name, ((at.lat, at.lon),), frozenset({at.state}),
                            frozenset({"US"}), True)
    found = _by_name().get(_key(name), [])
    if not rest:  # "Denver CO": the state after the name
        words = name.split()
        if len(words) > 1 and words[-1].isupper() and words[-1] in STATES:
            name, rest = " ".join(words[:-1]), [words[-1]]
            found = _by_name().get(_key(name), [])
    states: frozenset[str] = frozenset()
    if state := next((s for s in map(_state_in, rest) if s), None):
        states = frozenset({state})
    elif county := next((counties()[k] for s in rest
                         if (k := _key(COUNTY.sub("", s))) in counties() and COUNTY.search(s)),
                        None):  # "Superior, Boulder County": Boulder counties' states
        states = county
    if states:  # one of these states (a county's name can be several's)
        same = [c for c in found if c.country == "US" and c.region in states]
        return _resolved(name, same, True) if same else Resolved(
            name, (), states, frozenset({"US"}), True)
    if country := _country_in(rest):
        there = [c for c in found if c.country == country]
        return _resolved(name, there, True) if there else Resolved(
            name, (), frozenset(), frozenset({country}), True)
    if us:  # "Denver, US"
        found = [c for c in found if c.country == "US"]
    if found and rest and (context := _by_name().get(_key(rest[0]))):  # "Glendale, Denver"
        near_it = [c for c in found if any(_miles((c.lat, c.lon), (x.lat, x.lon))
                                           <= CONTEXT_MILES for x in context)]
        if near_it:
            return _resolved(name, near_it, len(near_it) == 1)
    if found:  # the name alone: exact only if unique and the part says nothing else
        return _resolved(name, found, len(found) == 1 and not rest)
    if rest and (city := _by_name().get(_key(rest[0]))):  # "Montbello, Denver": in Denver
        return _resolved(rest[0], city, len(city) == 1 and len(rest) == 1)
    return None


@dataclass
class Region:
    """A user's list of places, as scoring checks a job against it: the US states and
    countries it names whole ("Colorado", "Italy"), the states it qualifies places with
    ("Aurora, CO"), and its places' points (an ambiguous name's in the list's states, else
    every place with the name), in a grid of GRID degrees for "within so many miles"."""
    states: frozenset[str]
    countries: frozenset[str]
    places: list[tuple[str, float, float]]  # (the list's entry, lat, lon)
    grid: dict[tuple[int, int], list[int]]
    hints: frozenset[str] = frozenset()  # states its places are in, where known
    terms: dict[str, str] = field(default_factory=dict)  # a state's or country's entry
    # Every entry's name in one pattern (longest first), and the entries by name, lower
    # case: a location part is read once, however long the list
    pattern: re.Pattern[str] | None = None
    by_name: dict[str, list[str]] = field(default_factory=dict)

    def hits(self, part: str) -> list[str]:
        """The list's entries whose names are whole words of `part`, in the list's order."""
        if self.pattern is None:
            return []
        found = {e for m in self.pattern.finditer(part) for e in self.by_name[m[0].lower()]}
        return [e for e in self.order if e in found]

    order: list[str] = field(default_factory=list)

    def nearest(self, points: tuple[tuple[float, float], ...],
                miles: float) -> tuple[str, float] | None:
        """The list's entry nearest any of `points`, within `miles`, and how far."""
        best: tuple[str, float] | None = None
        reach = int(miles / (69 * GRID)) + 1
        for lat, lon in points:
            cell = (int(lat // GRID), int(lon // GRID))
            for dlat in range(-reach, reach + 1):
                for dlon in range(-reach * 2, reach * 2 + 1):  # longitude cells are narrower
                    for i in self.grid.get((cell[0] + dlat, cell[1] + dlon), ()):
                        entry, plat, plon = self.places[i]
                        d = _miles((lat, lon), (plat, plon))
                        if d <= miles and (best is None or d < best[1]):
                            best = (entry, d)
        return best


GRID = 0.25


@cache
def _area_names() -> frozenset[str]:
    """The names of regions outside the US (provinces, states, ...: "Ontario", "Campania")."""
    return frozenset(_key(n) for (c, _), n in regions().items() if c != "US")


def region_term(term: str) -> tuple[str, str] | None:
    """("state", code) or ("country", code) if `term` names a whole US state or a country;
    ("area", name) for a region elsewhere ("Ontario"), matched by its name as written."""
    key = _key(term)
    if term.upper() == term and term in STATES:
        return ("state", term)
    if key in {n.lower() for n in STATES.values()}:
        return ("state", STATE_CODES[key])
    if key in US_NAMES:
        return ("country", "US")
    if (code := _country_codes().get(key)) and len(term) > 2:
        return ("country", code)
    if key in _area_names() and "," not in term:
        return ("area", term)
    return None


@cache
def region(terms: tuple[str, ...]) -> Region:
    """The Region of a user's list of places (cached: the same list for every job)."""
    states, countries, hints, named = set(), set(), set(), {}
    for t in terms:
        if (r := region_term(t)) is not None:
            (states if r[0] == "state" else countries).add(r[1])
            named.setdefault(r[1], t)
    hints |= states
    resolved = [(t, r) for t in terms if region_term(t) is None and (r := resolve(t))]
    for _, r in resolved:
        if r.exact and len(r.states) == 1:
            hints |= r.states
    places: list[tuple[str, float, float]] = []
    for t, r in resolved:
        if not r.points:
            continue
        pts = list(r.points)
        if not r.exact:  # ambiguous: the ones in the list's states, else all (recall)
            cands = _by_name().get(_key(r.name), [])
            inside = [c for c in cands if c.country == "US" and c.region in hints]
            pts = [(c.lat, c.lon) for c in inside] or pts
        places += [(t, la, lo) for la, lo in pts]
    grid: dict[tuple[int, int], list[int]] = {}
    for i, (_, la, lo) in enumerate(places):
        grid.setdefault((int(la // GRID), int(lo // GRID)), []).append(i)
    by_name: dict[str, list[str]] = {}
    for t in terms:
        by_name.setdefault(term_name(t).lower(), []).append(t)
    names = sorted(by_name, key=len, reverse=True)
    pattern = re.compile(rf"(?<!\w)(?:{'|'.join(map(re.escape, names))})(?!\w)",
                         re.I) if names else None
    return Region(frozenset(states), frozenset(countries), places, grid, frozenset(hints),
                  named, pattern, by_name, list(terms))
