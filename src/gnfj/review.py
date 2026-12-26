"""Reviewing scores: a sample of jobs a user judges the scores of (the Review tab).

A sample is drawn under one version of the rules: the code's (classify.RULES_VERSION) and the
user's Profile (the preferences scoring reads: userprefs.MATCH_FIELDS), both recorded with it,
and each job's score, verdict, pros and cons by them. When either changes, the sample is done
(kept, not shown) and one carrying on with the same jobs, scored by the new rules, takes its
place; so is a sample replaced by a new draw. Everything stays, for analysis.
"""

import hashlib
import random
from collections import defaultdict
from typing import Any

from gnfj.classify import RULES_VERSION, classify
from gnfj.db import DB
from gnfj.fetching import sources
from gnfj.userprefs import MATCH_FIELDS, PERSONA_CAREER, PERSONA_ROLE, entries

VERDICTS = ("strong", "maybe", "weak", "no")  # what a job should be; bad location apart
REASONS = ("location", "level", "role", "skills", "pay")  # what the score got wrong
FEATURE = "review"  # the per-user feature that shows the Review tab


def profile(db: DB, user: str) -> dict[str, str]:
    """The user's Profile as edited: the preferences scoring reads (the persona when set)."""
    prefs = db.preferences(user)
    return {name: prefs[name] for name in MATCH_FIELDS} | {
        name: prefs[name] for name in (PERSONA_ROLE, PERSONA_CAREER) if prefs[name]}


def version(db: DB, user: str) -> str:
    """The rules' version for the user: the code's, and a short digest of their Profile."""
    texts = profile(db, user)
    # A persona only when set, so the digest of a profile without one is as it was
    digest = "\n".join(f"{name}={'|'.join(entries(texts[name]))}" for name in texts)
    return f"{RULES_VERSION}.{hashlib.sha256(digest.encode()).hexdigest()[:6]}"


def _spread(n: int, offset: float) -> list[int]:
    """Positions 0..n-1 in an order whose every start is spread evenly over them (for a list
    sorted by score: the first few cover low, middle and high)."""
    order: list[int] = []
    seen: set[int] = set()
    k = 0
    while len(order) < n:
        x, f, i = 0.0, 0.5, k  # van der Corput: 0, .5, .25, .75, ...
        while i:
            x, i, f = x + f * (i & 1), i >> 1, f / 2
        pos = round(((x + offset) % 1) * (n - 1)) if n > 1 else 0
        for p in (pos, *range(n)):  # taken already: the next free one
            if p not in seen:
                seen.add(p)
                order.append(p)
                break
        k += 1
    return order


def pick(db: DB, user: str, size: int, seed: int | None = None) -> list[tuple[int, str]]:
    """`size` jobs to review: as many from each source as it can give, and within a source
    evenly over its strata (search or board, and the day jobs were first seen, as fetches
    go), and within those over the user's scores. (job id, stratum) each."""
    rng = random.Random(seed)
    by_source: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for c in db.sample_candidates(user):
        where = c["search"] or (c["external_id"].split(":", 1)[0]
                                if c["source"] in sources.BOARDS and ":" in c["external_id"]
                                else "")
        by_source[c["source"]][f"{c['source']} | {where or '-'} | {c['day']}"].append(c)
    queues: dict[str, list[list[tuple[int, str]]]] = {}  # per source: each stratum's picks
    for source, strata in by_source.items():
        names = sorted(strata)
        rng.shuffle(names)
        queues[source] = []
        for name in names:
            jobs = sorted(strata[name], key=lambda c: (c["score"] is None, c["score"] or 0))
            queues[source].append([(jobs[i]["id"], name)
                                   for i in _spread(len(jobs), rng.random())])
    picked: list[tuple[int, str]] = []
    turn: dict[str, int] = defaultdict(int)  # each source's next stratum
    while len(picked) < size and any(any(q) for q in queues.values()):
        for source in sorted(queues):  # a job from each source in turn
            strata = [q for q in queues[source] if q]
            if not strata or len(picked) >= size:
                continue
            q = strata[turn[source] % len(strata)]  # its strata in turn
            turn[source] += 1
            picked.append(q.pop(0))
    return picked


def _create(db: DB, user: str, jobs: list[tuple[int, str]], size: int, seed: int | None,
            continues: int | None = None) -> int:
    """A sample of these jobs under the current rules, each scored by them (the user's fit
    too, so the job panel shows the same); returns its id."""
    m = db.match(user)
    found = [(j, stratum) for job_id, stratum in jobs if (j := db.job(job_id, user))]
    scored = [(j.id, stratum, classify(j, m)) for j, stratum in found]
    db.save_fits(user, [(job_id, s) for job_id, _, s in scored], "rules", m)
    return db.add_sample(user, RULES_VERSION, profile(db, user), version(db, user), size,
                         seed, scored, continues)


def draw(db: DB, user: str, size: int, seed: int | None = None) -> int:
    """A new sample for the user (see pick), replacing the one in use, which is kept, done.
    Returns its id."""
    if old := db.active_sample(user):
        db.finish_sample(old["id"], "replaced")
    return _create(db, user, pick(db, user, size, seed), size, seed)


def current(db: DB, user: str) -> dict[str, Any] | None:
    """The user's sample in use, carried on with the same jobs under the current rules if
    they or the Profile changed since it was drawn (the old one done: "rules changed")."""
    s = db.active_sample(user)
    if s and s["rules_version"] != version(db, user):
        db.finish_sample(s["id"], "rules changed")
        jobs = [(j["job_id"], j["stratum"]) for j in db.sample_jobs(s["id"])]
        new = _create(db, user, jobs, s["size"], s["seed"], continues=s["id"])
        s = db.active_sample(user)
        assert s and s["id"] == new
    return s


BY_HAND = "added by hand"  # the stratum of a job added from the job list (Review This)


def add(db: DB, user: str, job_id: int) -> int | None:
    """Add a job to the user's sample in use (one is started if there's none), scored by its
    rules; returns the sample's id, None if there's no such job."""
    job = db.job(job_id, user)
    if not job:
        return None
    sample = current(db, user)
    sample_id = sample["id"] if sample else _create(db, user, [], 0, None)
    m = db.match(user)
    scored = classify(job, m)
    db.save_fits(user, [(job.id, scored)], "rules", m)
    db.add_to_sample(sample_id, job.id, f"{BY_HAND} | {job.source}", scored)
    return sample_id


def progress(db: DB, sample: dict[str, Any]) -> tuple[int, int]:
    """(reviewed, jobs) in a sample."""
    return len(db.reviews(sample["id"])), len(db.sample_jobs(sample["id"]))
