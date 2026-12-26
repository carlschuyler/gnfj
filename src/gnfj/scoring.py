import logging
from collections.abc import Callable

from gnfj.classify import classify
from gnfj.db import DB
from gnfj.models import Job, JobScore
from gnfj.userprefs import MatchConfig

log = logging.getLogger(__name__)

MODEL = "rules"  # recorded with each score
SAVE_BATCH = 500  # scores saved at a time
NO_RULES = MatchConfig()  # facts come from the job alone: classify with no preferences


def score_unscored(
    db: DB,
    limit: int | None = None,
    progress: Callable[[Job, JobScore, int, int], None] | None = None,
    users: list[str] | None = None,
) -> int:
    """Every job's facts, and each user's fit for every job they have none for (every job
    is meant to be scored: AGENTS.md). `users`: those with scoring rules, unless given.
    Returns how many fits were worked out. progress(job, result, done, total) after each."""
    todo: list[tuple[str | None, Job]] = [  # None: facts only
        (None, j) for j in db.jobs(no_facts=True, every=True, limit=1_000_000)]
    for user in db.users_with_rules() if users is None else users:
        todo += [(user, j) for j in db.jobs(user=user, unscored=True, every=True,
                                             limit=1_000_000)]
    if limit:
        todo = todo[:limit]
    facts: list[tuple[int, JobScore]] = []  # saved a batch at a time: a remote database
    fits: dict[str, list[tuple[int, JobScore]]] = {}  # costs a round trip per save
    known: dict[str, MatchConfig] = {}
    n = 0
    for done, (user, job) in enumerate(todo, 1):
        if user is None:
            result = classify(job, NO_RULES)
            facts.append((job.id, result))
        else:
            if user not in known:  # once each: a query per job is a round trip each
                known[user] = db.match(user)
            m = known[user]
            result = classify(job, m)
            fits.setdefault(user, []).append((job.id, result))
            n += 1
        if len(facts) + sum(map(len, fits.values())) >= SAVE_BATCH or done == len(todo):
            db.save_scores(facts, MODEL)
            for u, scored in fits.items():
                db.save_fits(u, scored, MODEL, known[u])
            facts, fits = [], {}
        if progress:
            progress(job, result, done, len(todo))
    return n


def rescore_all(db: DB, users: list[str] | None = None,
                progress: Callable[[int, int], None] | None = None,
                days: int | None = None) -> int:
    """Work out every job's facts and each user's fit again, hidden jobs too, e.g. after
    changing Preferences or the rules. `users`: those with scoring rules, unless given.
    `days`: only jobs that recent, by the Freshness filter's age (posted, else first seen).
    Returns how many fits. progress(done, total) after each job."""
    jobs = db.jobs(every=True, limit=1_000_000, max_age_days=days)
    users = db.users_with_rules() if users is None else users
    rules = {u: db.match(u) for u in users}
    total = len(jobs) * (1 + len(users))
    done = 0
    for i in range(0, len(jobs), SAVE_BATCH):
        batch = jobs[i:i + SAVE_BATCH]
        db.save_scores([(j.id, classify(j, NO_RULES)) for j in batch], MODEL)
        done += len(batch)
        for u, m in rules.items():
            db.save_fits(u, [(j.id, classify(j, m)) for j in batch], MODEL, m)
            done += len(batch)
        if progress:
            progress(done, total)
    return len(jobs) * len(users)
