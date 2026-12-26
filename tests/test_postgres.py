"""The database code against Postgres: the rest of the tests use SQLite, and the SQL must run on
both. Skipped unless GNFJ_TEST_DATABASE_URL names a database it may empty (./test-postgres.sh
starts a throwaway one)."""

import os

import pytest

from gnfj import accounts
from gnfj.classify import pay
from gnfj.db import DB
from gnfj.models import JobScore, Listing

URL = os.environ.get("GNFJ_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="GNFJ_TEST_DATABASE_URL isn't set")


@pytest.fixture
def db():
    d = DB(URL)
    for table in ("scores", "sessions", "users", "preferences", "sync_state", "jobs"):
        d._exec(f"DELETE FROM {table}")
    return d


def _score(**kw) -> JobScore:
    return JobScore(**{"work_mode": "onsite", "location_ok": True, "score": 50,
                       "verdict": "maybe", "summary": "", "pros": [], "cons": [], **kw})


def test_jobs_and_filters(db):
    assert db.upsert_listings([Listing("workday", "a_b:1", "Acme", "Backend Dev", "u"),
                               Listing("workday", "axb:2", "Beta", "Writer", "u"),
                               Listing("hn", "3", "Acme", "Analyst", "u", remote=True)]) == 3
    assert db.upsert_listings([Listing("hn", "3", "Acme", "Analyst II", "u")]) == 0
    ids = {j.external_id: j.id for j in db.jobs()}
    found = pay("Pay: $40-$60 per hour")
    db.save_score(ids["a_b:1"], _score(home=True, salary=found.text, pay_min=found.low,
                                       pay_max=found.high, pay_period=found.period), "rules")
    db.save_score(ids["a_b:1"], _score(home=True, score=80, salary=found.text,
                                       pay_min=found.low, pay_max=found.high,
                                       pay_period=found.period), "rules")  # replaces

    def ext(**kw):
        return sorted(j.external_id for j in db.jobs(**kw))

    assert ext(q="BACKEND") == ["a_b:1"]  # case-insensitive
    assert ext(source=["workday:a_b"]) == ["a_b:1"]  # "_" is literal, not a wildcard
    assert ext(company=["Acme"]) == ["3", "a_b:1"] and ext(hidden_company=["Acme"]) == ["axb:2"]
    assert ext(not_source=["workday:a_b"]) == ["3", "axb:2"]
    assert ext(pay="hourly", pay_min=50) == ["a_b:1"] and ext(min_score=70) == ["a_b:1"]
    assert ext(remote="local") == ["a_b:1"] and ext(max_age_days=1) == ["3", "a_b:1", "axb:2"]
    db.set_flag(ids["axb:2"], "unwanted", True)
    assert ext(include=["hidden"], hidden_company=["Acme"]) == ["3", "a_b:1"]
    assert ext(include=["other", "unwanted"]) == ["3", "a_b:1", "axb:2"]
    db.set_flag(ids["3"], "saved", True)  # saved or sent, not both
    db.set_flag(ids["3"], "applied", True)
    db.set_flag(ids["3"], "saved", True)
    assert db.job(ids["3"]).flags == ["applied"]
    db.set_flag(ids["3"], "applied", False)
    assert db.count_jobs() == 2 and db.jobs(limit=1, offset=1)[0].score is None
    assert db.companies() == [("Acme", 2)] and db.counts_by_source() == {"hn": 1, "workday": 1}
    assert db.source_tree({"workday"})[1] == ("workday", [("a_b", "Acme"), ("axb", "Beta")])


def test_preferences_users_sessions(db):
    db.save_preferences({"skills": "# notes\nPython", "hidden_companies": "Acme"})
    db.hide_company("Beta")
    assert db.match().skills == ["Python"] and db.hidden_companies() == ["Acme", "Beta"]
    assert db.save_user("me@example.com", accounts.hash_password("pw")) is False
    assert db.authenticate("me@example.com", "pw") and not db.authenticate("me@example.com", "x")
    token = db.create_session("me@example.com")
    assert db.session_user(token) == "me@example.com"
    db.end_session(token)
    assert db.session_user(token) == ""


@pytest.fixture
def fetch_and_app():
    """Two empty databases on the test server: the fetch store and the app's."""
    import psycopg

    admin = psycopg.connect(URL, autocommit=True)
    base = URL.rsplit("/", 1)[0]
    for name in ("gnfj_fetch", "gnfj_prod"):
        admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        admin.execute(f"CREATE DATABASE {name}")
    yield DB(f"{base}/gnfj_fetch"), DB(f"{base}/gnfj_prod")
    for name in ("gnfj_fetch", "gnfj_prod"):
        admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


def _fetched(db, *ids):
    """Jobs as fetch saves them: listings, then their facts."""
    from gnfj import scoring
    db.upsert_listings([Listing("hn", str(i), "Acme", f"Python Dev {i}", "u",
                                location="Denver") for i in ids])
    scoring.score_unscored(db, users=[])


def _rules(db, user="me@x", skills="Python"):
    db.save_user(user, "x")  # an account: scoring requests are only a user's
    db.save_preferences({**db.preferences(user), "locations": "Denver", "skills": skills},
                        user)


def _drain(own, jobs, **kw):
    """The worker's pipeline until there's nothing left; what it said."""
    from gnfj.fetching import pipeline

    said = []
    p = pipeline.Pipeline(own, jobs, say=said.append, **kw)
    p.drain()
    return said


def _queue(own, *ids):
    """Jobs as a fetch round queues them, in the worker's store."""
    own.queue_fetched([Listing("hn", str(i), "Acme", f"Python Dev {i}", "u", location="Denver")
                       for i in ids])


def test_pipeline_saves_queued_jobs_to_jobs_with_their_scores(fetch_and_app):
    own, jobs = fetch_and_app
    _rules(jobs)
    _queue(own, 1, 2, 3)
    _drain(own, jobs)
    assert own.queued() == 0  # saved: off the worker's queue
    assert sorted(j.external_id for j in jobs.jobs(user="me@x", every=True)) == ["1", "2", "3"]
    assert all(j.work_mode and j.score is not None for j in jobs.jobs(user="me@x", every=True))
    assert own.count_jobs() == 0  # the worker's store keeps no copy

    # Fetched again, changed: the one copy updated, its fit worked out again; flags kept
    first = jobs.jobs(every=True, q="Python Dev 1")[0]
    jobs.set_flag(first.id, "applied", True, "me@x")
    own.queue_fetched([Listing("hn", "1", "Acme", "Python Lead 1", "u", location="Denver")])
    _drain(own, jobs)
    again = jobs.job(first.id, "me@x")
    assert again.title == "Python Lead 1" and again.applied and jobs.count_jobs() == 3

    # Known jobs a round skipped: still listed, as of then
    from gnfj.fetching.known import Known
    own.queue_seen({"hn": Known(seen_ids={"2"})})
    before = jobs._exec("SELECT last_seen FROM jobs WHERE external_id = '2'").fetchone()
    _drain(own, jobs)
    after = jobs._exec("SELECT last_seen FROM jobs WHERE external_id = '2'").fetchone()
    assert after["last_seen"] >= before["last_seen"] and own.take_seen() == []


def test_pipeline_stages_run_in_their_own_threads(fetch_and_app):
    import threading
    import time

    from gnfj.fetching import pipeline

    own, jobs = fetch_and_app
    _rules(jobs)
    _queue(own, 1, 2, 3)
    stop = threading.Event()
    t = threading.Thread(target=pipeline.Pipeline(own, jobs, say=lambda _: None).run,
                         args=(stop,), daemon=True)
    t.start()
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline and not (jobs.count_jobs() == 3 and own.queued() == 0):
        time.sleep(0.2)
    stop.set()
    t.join(10)
    assert jobs.count_jobs() == 3 and own.queued() == 0 and not t.is_alive()
    assert all(j.score is not None for j in jobs.jobs(user="me@x", every=True))


def test_imported_jobs_get_their_facts(fetch_and_app):
    own, jobs = fetch_and_app
    jobs.upsert_listings([Listing("linkedin", "9", "Acme", "Imported", "u")])  # the userscript
    _drain(own, jobs)
    assert jobs.jobs(every=True)[0].work_mode


def test_a_fetch_round_queues_and_asks(fetch_and_app, monkeypatch):
    """gnfj fetch: a round into the worker's queue, nothing in Jobs till the pipeline saves
    it; a scoring request per regular user, from the start (Admin shows the round)."""
    import argparse

    import httpx

    from gnfj import cli, config
    from gnfj.fetching import sources

    own, jobs = fetch_and_app
    _rules(jobs)
    base = URL.rsplit("/", 1)[0]

    def board(client, cfg):
        for i in range(3):
            yield Listing("board", str(i), "Acme", f"Python Dev {i}", "u", location="Denver")

    monkeypatch.setitem(sources.REGISTRY, "board", board)
    monkeypatch.setattr(sources, "ThrottledTransport",
                        lambda *a: httpx.MockTransport(lambda req: httpx.Response(200)))
    monkeypatch.setenv("GNFJ_FETCH_DATABASE_URL", f"{base}/gnfj_fetch")
    monkeypatch.setenv("GNFJ_APP_DATABASE_URL", f"{base}/gnfj_prod")
    cli._run(argparse.Namespace(cmd="fetch", only=None, full=False),
             config.Config(sources={"board": {}}))
    assert own.queued() == 3 and jobs.count_jobs() == 0 and jobs.score_requested("me@x")
    assert own.requests_this_month() == {"board": 0} or "board" not in own.requests_this_month()
    monkeypatch.undo()
    _drain(own, jobs)
    assert jobs.count_jobs() == 3 and not jobs.score_requested("me@x")


def test_fitting_takes_turns_and_a_regular_request_waits_for_the_round(fetch_and_app):
    """Fitting goes round-robin: each turn, the next queued job (every regular user's fit),
    then a job of each request; a regular user's request stays open while a round runs."""
    import threading

    from gnfj import accounts, personas
    from gnfj.fetching import pipeline

    own, jobs = fetch_and_app
    _rules(jobs)
    jobs.upsert_listings([Listing("hn", str(i), "Acme", f"Dev {i}", "u") for i in (7, 8)])
    jobs.add_guest("guest-a", accounts.hash_password("x"), "Ada", 2_000_000_000)
    jobs.save_preferences(personas.seed("translator", "senior"), "guest-a")
    jobs.add_score_request("guest-a")
    jobs.add_score_request("me@x")
    _queue(own, 1, 2)
    fetching = threading.Event()
    fetching.set()  # a round still running
    p = pipeline.Pipeline(own, jobs, fetching, say=lambda _: None)
    p._requests_at = p._rules_at = -pipeline.RULES_AGE
    p.score()
    turns = []
    put = p.to_save.put

    def watch(x):
        turns.append(type(x).__name__ + ":" + getattr(x, "user", ""))
        put(x)

    p.to_save.put = watch
    p.fit()
    assert turns[0] == "_Queued:" and set(turns[1:]) == {"_Fit:guest-a", "_Fit:me@x"}
    for _ in range(6):
        p.fit()
        p.save(force=True)
    assert not jobs.score_requested("guest-a")  # all done: closed
    assert jobs.score_requested("me@x")  # its round is still running
    fetching.clear()
    p._requests_at = -pipeline.POLL
    p.fit()
    p.save(force=True)
    assert not jobs.score_requested("me@x")


def test_counts_in_one_query(db):
    from test_core import _counts_agree

    db.upsert_listings([Listing("workday", "a_b:1", "Acme", "Backend Dev", "u"),
                        Listing("workday", "axb:2", "Beta", "Dev", "u"),
                        Listing("hn", "3", "Acme", "Analyst", "u"),
                        Listing("hn", "4", "Beta", "Dev", "u")])
    _counts_agree(db)


def test_reconnects_when_the_server_closes_the_connection(db):
    import psycopg

    db.upsert_listings([Listing("hn", "1", "Acme", "Dev", "u")])
    with db._pool.connection() as c:  # closed: the pool makes another
        c.close()
    assert db.count_jobs() == 1
    pid = db._exec("SELECT pg_backend_pid() AS p").fetchone()["p"]
    with psycopg.connect(URL, autocommit=True) as admin:  # dropped by the server, unnoticed
        admin.execute("SELECT pg_terminate_backend(%s)", (pid,))
    assert db.count_jobs() == 1  # a read: tried again on a new connection
    job = db.jobs()[0].id
    pid = db._exec("SELECT pg_backend_pid() AS p").fetchone()["p"]
    with psycopg.connect(URL, autocommit=True) as admin:
        admin.execute("SELECT pg_terminate_backend(%s)", (pid,))
    with pytest.raises(psycopg.OperationalError):  # a write isn't: it may have happened
        db.set_flag(job, "saved", True)
    assert db.count_jobs() == 1  # and the next call reconnects


def test_requests_served_and_signed_out_guests_dropped(fetch_and_app):
    from gnfj import accounts, personas

    own, jobs = fetch_and_app
    jobs.upsert_listings([Listing("hn", str(i), "Acme", f"Dev {i}", "u") for i in (1, 2, 3)])
    jobs.add_guest("guest-a", accounts.hash_password("x"), "Ada", 2_000_000_000)
    jobs.save_preferences(personas.seed("programmer", "senior"), "guest-a")
    jobs.add_score_request("guest-a")
    jobs.add_score_request("gone")  # its user deleted meanwhile: just removed
    said = _drain(own, jobs)
    assert jobs.score_requests() == []
    assert all(j.score is not None for j in jobs.jobs(user="guest-a", every=True))
    assert "guest-a: 3 jobs to score" in said and "guest-a: done" in said


def test_frozen_at_renamed_sent_at_in_a_database_from_before(db):
    db._exec("DELETE FROM applications")
    with db._tx():  # as it was
        db._exec("ALTER TABLE applications RENAME COLUMN sent_at TO frozen_at")
        db._exec("INSERT INTO applications (email, name, saved_at, frozen_at) VALUES "
                 "('u', 'Acme', '2026-11-19T00:00:00+00:00', '2026-11-20T00:00:00+00:00')")
    again = DB(URL)  # connecting renames it, keeping what's there
    assert "frozen_at" not in again._columns("applications")
    assert again.applications("u")[0]["sent_at"].date().isoformat() == "2026-11-20"


def test_threads_dont_share_a_transaction(db):
    """Another thread's statements aren't in this one's transaction: its rollback keeps them."""
    import threading

    class Undo(Exception):
        pass

    with pytest.raises(Undo), db._tx():
        db.upsert_listings([Listing("hn", "1", "Acme", "Dev", "u")])
        other = threading.Thread(
            target=lambda: db.upsert_listings([Listing("hn", "2", "Beta", "Dev", "u")]))
        other.start()
        other.join()
        raise Undo
    assert [j.external_id for j in db.jobs(every=True)] == ["2"]
