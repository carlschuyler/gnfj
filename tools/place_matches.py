"""How place matching (classify: places resolved to where they are) decides a user's jobs
compared with matching names alone, to judge precision and recall before rescoring. Reads
only: the app's database GNFJ_APP_DATABASE_URL names (else config's).

    uv run python tools/place_matches.py USER [--samples N]

For each of the user's place lists (top choices, other places, relocate, home/On-Site) and
each job's location: kept (both match), dropped (the name matched, but the place is
elsewhere), incomplete (the name matched, no state), added (not named, but near one of the
list's places), and some locations of each; and how long the new matching took.
"""

import argparse
import re
import sys
import time
from collections import Counter, defaultdict

from gnfj import config
from gnfj.classify import _place_match, _word
from gnfj.db import DB


def by_name(terms: list[str], loc: str) -> str | None:
    """Scoring before: the first entry whose text is a whole word of the location."""
    return next((t for t in terms if _word(t, re.I).search(loc)), None)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("user")
    p.add_argument("--samples", type=int, default=8)
    args = p.parse_args()
    db = DB(config.load().database)
    m = db.match(args.user)
    lists = {"top choices": m.preferred_locations, "other places": m.locations,
             "relocate": m.relocate, "home": m.home}
    locations = Counter(r["location"] for r in db._exec("SELECT location FROM jobs")
                        if r["location"])
    print(f"{sum(locations.values()):,} jobs, {len(locations):,} different locations",
          file=sys.stderr)
    for name, terms in lists.items():
        if not terms:
            continue
        counts: Counter[str] = Counter()
        samples: dict[str, list[str]] = defaultdict(list)
        started = time.perf_counter()
        for loc, n in locations.items():
            new = _place_match(terms, loc)
            old = by_name(terms, loc)
            what = ("kept" if old and new and new.kind == "complete" else
                    "incomplete" if new and new.kind == "incomplete" else
                    "added" if new and not old else
                    "dropped" if old and not new else
                    "kept" if old and new else "")
            if what:
                counts[what] += n
                if len(samples[what]) < args.samples:
                    samples[what].append(f"{loc[:70]}  ({new.term if new else old})")
        took = time.perf_counter() - started
        print(f"\n{name} ({len(terms)} entries): " + ", ".join(
            f"{k} {counts[k]:,}" for k in ("kept", "dropped", "incomplete", "added")) +
            f"; {took * 1000 / max(len(locations), 1):.2f} ms a location")
        for what in ("dropped", "incomplete", "added"):
            for s in samples[what]:
                print(f"  {what:10} {s}")


if __name__ == "__main__":
    main()
