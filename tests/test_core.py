import gzip
import json
import math
import re
import sqlite3
import threading
import tomllib
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

import httpx
import pytest

from gnfj import find
from gnfj.classify import classify, remote_us, work_mode
from gnfj.cli import main
from gnfj.db import DB
from gnfj.errors import UserError
from gnfj.fetching import sources, throttle
from gnfj.fetching.sources import (
    ashby,
    bamboohr,
    dover,
    getonbrd,
    greenhouse,
    himalayas,
    hn,
    lever,
    linguistlist,
    personio,
    pinpoint,
    recruitee,
    reliefweb,
    smartrecruiters,
    teamtailor,
    techjobsforgood,
    usajobs,
    workable,
    workday,
)
from gnfj.models import Job, Listing
from gnfj.scoring import score_unscored
from gnfj.text import html_to_text, parse_ts
from gnfj.userprefs import MatchConfig


def test_html_to_text_handles_double_escaped():
    assert html_to_text("&lt;p&gt;Hello &amp;amp; bye&lt;/p&gt;&lt;p&gt;Two&lt;/p&gt;") == (
        "Hello & bye\n\nTwo"
    )


def test_parse_ts_variants():
    assert parse_ts("2026-11-01T00:00:00Z") == datetime(2026, 11, 1, tzinfo=UTC)
    assert parse_ts(1_793_491_200_000) == parse_ts(1_793_491_200)
    assert parse_ts(None) is None


def test_greenhouse_parse():
    data = {"jobs": [{"id": 7, "title": "Backend Engineer", "absolute_url": "https://x/7",
                      "location": {"name": "Remote, US"}, "content": "&lt;p&gt;Go&lt;/p&gt;",
                      "updated_at": "2026-11-01T10:00:00-04:00", "company_name": "Acme"}]}
    [li] = greenhouse.parse("acme", data)
    assert (li.external_id, li.company, li.remote, li.description) == ("acme:7", "Acme", True, "Go")


def test_lever_parse():
    data = [{"id": "abc", "text": "SRE", "hostedUrl": "https://l/abc", "createdAt": 1793491200000,
             "categories": {"location": "NYC"}, "workplaceType": "onsite",
             "descriptionPlain": "Do ops.", "lists": [{"text": "Reqs", "content": "<li>k8s</li>"}]}]
    [li] = lever.parse("co", data)
    assert li.remote is False and "Reqs" in li.description


def test_ashby_parse_skips_unlisted():
    data = {"jobs": [{"id": "1", "title": "A", "jobUrl": "u", "isListed": False},
                     {"id": "2", "title": "B", "jobUrl": "u", "isRemote": True,
                      "compensation": {"compensationTierSummary": "$200K"}},
                     {"id": "3", "title": "C", "jobUrl": "u", "isRemote": True,
                      "workplaceType": "Hybrid", "location": "San Francisco"}]}
    b, c = ashby.parse("co", data)
    assert b.title == "B" and b.remote and b.description.startswith("Compensation: $200K")
    assert c.remote is False and work_mode(Job(**vars(c))) == "hybrid"


def test_himalayas_parse():
    data = {"jobs": [{"title": "French Linguist", "companyName": "Mercor",
                      "guid": "https://himalayas.app/companies/mercor/jobs/french-linguist",
                      "applicationLink": "https://himalayas.app/x?utm_source=api",
                      "employmentType": "Contractor", "locationRestrictions": [],
                      "minSalary": 40, "maxSalary": 60, "currency": "USD",
                      "salaryPeriod": "hourly", "description": "<p>Review &amp; edit.</p>",
                      "pubDate": 1793536393}]}
    [li] = himalayas.parse(data)
    assert (li.company, li.remote, li.location) == ("Mercor", True, "Remote (Worldwide)")
    assert li.description.startswith("Employment type: Contractor\nOpen to: Worldwide\n"
                                      "Salary: 40-60 USD hourly")
    assert li.posted_at == parse_ts(1793536393)


def test_eightfold_parse_and_fetch():
    from gnfj.fetching.known import Known
    from gnfj.fetching.known import current as current_known
    from gnfj.fetching.sources import eightfold

    listed = {"id": 790298014263, "name": "AI Engineer 6 - Ads Platform",
              "posting_name": "AI Engineer 6 - AI Foundation & Tooling, Ads Platform",
              "location": "Los Gatos,California,United States of America",
              "locations": ["Los Gatos,California,United States of America", "Remote, USA"],
              "t_create": 1721692800, "work_location_option": "remote",
              "canonicalPositionUrl": "https://explore.jobs.netflix.net/careers/job/790298014263",
              "job_description": ""}
    li = eightfold.parse("netflix", "Netflix", "https://explore.jobs.netflix.net",
                         {**listed, "job_description": "<p>Build &amp; ship.</p>"})
    assert (li.source, li.external_id, li.company) == ("eightfold", "netflix:790298014263",
                                                       "Netflix")
    assert li.title == "AI Engineer 6 - AI Foundation & Tooling, Ads Platform"
    assert li.location == ("Los Gatos, California, United States of America; Remote, USA")
    assert li.remote is True and li.description == "Work location: remote\n\nBuild & ship."
    assert li.posted_at == parse_ts(1721692800)

    # A site without the newer API: the older one. Pages of 10 up to the count; details
    # only for jobs not known
    other = {**listed, "id": 2, "posting_name": "Writer"}
    def handler(request):
        if "/pcsx/" in request.url.path:
            return httpx.Response(404)
        if request.url.path.endswith("/jobs"):
            start = int(request.url.params["start"])
            assert request.url.params["domain"] == "netflix.com"
            return httpx.Response(200, json={"count": 2, "positions": [listed, other][start:]})
        job_id = request.url.path.rsplit("/", 1)[1]
        return httpx.Response(200, json={"job_description": f"<p>job {job_id}</p>"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    token = current_known.set(Known(ids={"netflix:2"}))
    try:
        got = list(eightfold.fetch(client, {"sites": [
            {"url": "https://explore.jobs.netflix.net/", "domain": "netflix.com",
             "company": "Netflix"}]}))
    finally:
        current_known.reset(token)
    assert [x.external_id for x in got] == ["netflix:790298014263"]  # 2 is known: skipped
    assert got[0].description.endswith("job 790298014263")


def test_eightfold_newer_api():
    from gnfj.fetching.sources import eightfold

    listed = [{"id": f"{i}", "name": f"Engineer {i}", "locations": ["Boulder, CO, United States"],
               "postedTs": 1795392000, "workLocationOption": "hybrid",
               "positionUrl": f"/careers/job/{i}"} for i in range(12)]
    seen = []

    def handler(request):
        seen.append((request.url.path, dict(request.url.params)))
        if request.url.path == "/api/pcsx/search":
            start = int(request.url.params["start"])
            return httpx.Response(200, json={"status": 200, "data": {
                "count": 12, "positions": listed[start:start + 10]}})
        assert request.url.path == "/api/pcsx/position_details"
        job = request.url.params["position_id"]
        return httpx.Response(200, json={"data": {
            "jobDescription": f"<p>Job {job} &gt; details</p>",
            "publicUrl": f"https://q.eightfold.ai/careers/job/{job}"}})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    got = list(eightfold.fetch(client, {"sites": [
        {"url": "https://q.eightfold.ai", "domain": "qualcomm.com", "company": "Qualcomm",
         "location": "United States"}]}))
    assert [li.external_id for li in got] == [f"qualcomm:{i}" for i in range(12)]
    li = got[0]
    assert (li.company, li.title, li.location) == ("Qualcomm", "Engineer 0",
                                                   "Boulder, CO, United States")
    assert li.url == "https://q.eightfold.ai/careers/job/0"
    assert li.description == "Work location: hybrid\n\nJob 0 > details"
    assert li.posted_at == parse_ts(1795392000)
    searches = [params for path, params in seen if path == "/api/pcsx/search"]
    assert [p["start"] for p in searches] == ["0", "10"]
    assert all(p["location"] == "United States" for p in searches)


def test_eightfold_announces_its_requests():
    from gnfj.fetching import progress
    from gnfj.fetching.sources import eightfold

    jobs = [{"id": str(i), "name": f"Job {i}"} for i in range(23)]

    def handler(request):
        path, params = request.url.path, request.url.params
        if request.url.host == "old.test" and "/pcsx/" in path:
            return httpx.Response(404)  # on the older API only
        if path in ("/api/pcsx/search", "/api/apply/v2/jobs"):
            start = int(params["start"])
            page = {"count": 23, "positions": jobs[start:start + 10]}
            return httpx.Response(200, json={"data": page} if "pcsx" in path else page)
        return httpx.Response(200, json={"data": {}} if "pcsx" in path else {})

    tracker = progress.Tracker(1)
    tracker.start("eightfold")
    made = []
    client = httpx.Client(transport=httpx.MockTransport(lambda r: made.append(r) or handler(r)))
    token = progress.current.set((tracker, "eightfold"))
    try:
        got = list(eightfold.fetch(client, {"max_jobs": 15, "sites": [
            {"url": "https://new.test", "domain": "new.com"},
            {"url": "https://old.test", "domain": "old.com"}]}))
    finally:
        progress.current.reset(token)
    assert len(got) == 40  # max_jobs 15: 2 pages of 10 per site (whole pages, for catch-up)
    # Every request was announced, so the percentage reaches 100 only at the end
    assert tracker.running["eightfold"].expected == len(made)


def test_eightfold_sites_run_side_by_side():
    import threading

    from gnfj.fetching.sources import eightfold

    both = threading.Barrier(2, timeout=5)  # one site at a time would never get past it

    def handler(request):
        if request.url.path == "/api/pcsx/search":
            both.wait()
            return httpx.Response(200, json={"data": {"count": 1, "positions": [
                {"id": request.url.host, "name": "Job"}]}})
        return httpx.Response(200, json={"data": {"jobDescription": "x"}})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    got = list(eightfold.fetch(client, {"sites": [
        {"url": "https://a.test", "domain": "a.com"},
        {"url": "https://b.test", "domain": "b.com"}]}))
    assert sorted(li.external_id for li in got) == ["a:a.test", "b:b.test"]


def test_eightfold_stops_at_known_jobs_unless_full():
    from gnfj.fetching.known import Known
    from gnfj.fetching.known import current as current_known
    from gnfj.fetching.sources import eightfold

    jobs = [{"id": str(i), "name": f"Job {i}"} for i in range(50)]  # newest first
    starts = []

    def handler(request):
        if request.url.path == "/api/pcsx/search":
            assert request.url.params["sort_by"] == "timestamp"
            start = int(request.url.params["start"])
            starts.append(start)
            return httpx.Response(200, json={"data": {"count": 50,
                                                      "positions": jobs[start:start + 10]}})
        return httpx.Response(200, json={"data": {"jobDescription": "x"}})

    from gnfj.fetching.cursors import current as current_cursors

    saved: dict = {}

    def fetch(full):
        starts.clear()
        client = httpx.Client(transport=httpx.MockTransport(handler))
        token = current_known.set(Known(ids={f"q:{i}" for i in range(3, 50)}))  # 0-2 new
        token2 = current_cursors.set(saved)
        try:
            got = list(eightfold.fetch(client, {"max_jobs": 100, "full": full, "sites": [
                {"url": "https://q.test", "domain": "q.com"}]}))
        finally:
            current_known.reset(token)
            current_cursors.reset(token2)
        return [li.external_id for li in got]

    # No cursor yet: past the known ones to the end, so it's known to be read to the end
    assert fetch(False) == ["q:0", "q:1", "q:2"] and starts == [0, 10, 20, 30, 40]
    assert list(saved.values()) == [{"end": True}]
    # Then: page 1 has the new ones; page 2 is all known, and the rest was read: stop
    assert fetch(False) == ["q:0", "q:1", "q:2"] and starts == [0, 10]
    assert fetch(True) == ["q:0", "q:1", "q:2"] and starts == [0, 10, 20, 30, 40]


def test_fetch_full_reaches_the_sources(monkeypatch):
    seen = []
    monkeypatch.setitem(sources.REGISTRY, "probe", lambda client, cfg: seen.append(cfg) or [])
    monkeypatch.setattr(sources, "ThrottledTransport",
                        lambda *a: httpx.MockTransport(lambda req: httpx.Response(200)))
    sources.fetch_all({"probe": {"x": 1}})
    sources.fetch_all({"probe": {"x": 1}}, full=True)
    assert seen == [{"x": 1}, {"x": 1, "full": True}]


def test_eightfold_paces_every_site():
    from gnfj.fetching.sources import eightfold

    cfg = {"sites": [{"url": "https://explore.jobs.netflix.net/", "domain": "netflix.com"},
                     {"url": "https://careers.example.com", "domain": "example.com"}]}
    assert eightfold.host_delays(cfg) == {"explore.jobs.netflix.net": 2.0,
                                          "careers.example.com": 2.0}
    assert eightfold.host_delays({**cfg, "delay": 3})["careers.example.com"] == 3.0
    # The shared throttle gets them; [throttle] hosts still win for a host they name
    t = sources._transport({"hosts": {"careers.example.com": 5}}, {"eightfold": cfg})
    assert (t._delay("explore.jobs.netflix.net"), t._delay("careers.example.com")) == (2.0, 5)
    assert sources._transport(None, {"hn": {}})._delay("explore.jobs.netflix.net") == 0.5


def test_workingnomads_parse():
    from gnfj.fetching.sources import workingnomads

    data = [{"url": "https://www.workingnomads.com/job/go/2043539/", "title": "Backend Dev",
             "description": "<p>Kotlin &amp; Kafka</p>", "company_name": "Acme",
             "category_name": "Development", "tags": "kotlin", "location": "North America",
             "pub_date": "2026-11-23T04:14:27-05:00"},
            {"url": "https://www.workingnomads.com/job/go/7/", "title": "Teacher",
             "description": "", "company_name": "B", "category_name": "Education",
             "location": "Anywhere", "pub_date": "2026-11-23T04:14:27-05:00"}]
    [li] = workingnomads.parse(data, ["Development"])
    assert (li.source, li.external_id, li.company, li.remote) == (
        "workingnomads", "2043539", "Acme", True)
    assert li.description == "Kotlin & Kafka" and li.location == "North America"
    assert li.posted_at == parse_ts("2026-11-23T04:14:27-05:00")
    assert len(list(workingnomads.parse(data))) == 2  # no categories: every job


def test_simplify_parse():
    from gnfj.fetching.sources import simplify

    now = 1_800_000_000
    data = [
        {"id": "abc", "company_name": "Acme", "title": "Software Engineer", "active": True,
         "is_visible": True, "date_posted": now - 86400, "url": "https://x/1",
         "locations": ["Boulder, CO", "Remote in USA"], "category": "Software",
         "degrees": ["Bachelor's"], "sponsorship": "Does Not Offer Sponsorship"},
        {"id": "old", "company_name": "Acme", "title": "Old", "active": True,
         "date_posted": now - 90 * 86400, "url": "u", "category": "Software"},
        {"id": "closed", "company_name": "Acme", "title": "Closed", "active": False,
         "date_posted": now, "url": "u", "category": "Software"},
        {"id": "hw", "company_name": "Acme", "title": "Chip Designer", "active": True,
         "date_posted": now, "url": "u", "category": "Hardware"},
    ]
    [li] = simplify.parse(data, 60, ["Software"], now=now)
    assert (li.source, li.external_id, li.company, li.title) == (
        "simplify", "abc", "Acme", "Software Engineer")
    assert li.location == "Boulder, CO; Remote in USA" and li.remote is True
    assert li.description == ("New grad role (Simplify's New Grad Positions list).\n"
                              "Category: Software\nDegrees: Bachelor's\n"
                              "Sponsorship: Does Not Offer Sponsorship")
    assert li.posted_at == parse_ts(now - 86400)
    assert [x.external_id for x in simplify.parse(data, 60, None, now=now)] == ["abc", "hw"]
    # The title says nothing, so the level comes from "New grad" in the text: guessed
    from gnfj.classify import level

    assert level(li)[:2] == ("new-hire", True)
    assert level(li).why == "the text: “New grad role (Simplify's New Grad Positions list).”"


def test_himalayas_retries_429(monkeypatch):
    import httpx

    monkeypatch.setattr(himalayas.time, "sleep", lambda s: None)
    codes = iter([429, 200])
    client = httpx.Client(transport=httpx.MockTransport(
        lambda req: httpx.Response(next(codes), json={"jobs": [], "totalCount": 0})))
    assert list(himalayas.fetch(client, {"searches": [{"q": "x"}]})) == []


def test_workday_fetch_pages_and_details():
    import httpx

    pages = [{"total": 21, "jobPostings": [{"externalPath": f"/job/x/{i}"} for i in range(20)]},
             {"total": 0, "jobPostings": [{"externalPath": "/job/x/20"}]}]

    def handler(req):
        if req.method == "POST":
            return httpx.Response(200, json=pages[req.read().count(b'"offset":20')])
        i = str(req.url).rsplit("/", 1)[1]
        return httpx.Response(200, json={"jobPostingInfo": {
            "id": "abc", "jobReqId": f"R{i}", "title": "Researcher", "location": "Remote, US",
            "timeType": "Full time", "jobDescription": "<p>Study &amp; write.</p>",
            "startDate": "2026-11-04", "externalUrl": f"https://rand/job/{i}"}})

    from gnfj.fetching import progress

    t = progress.Tracker(1)
    t.start("workday")
    client = httpx.Client(transport=httpx.MockTransport(handler),
                          event_hooks={"request": [lambda _: t.tick("workday")]})
    cfg = {"sites": [{"url": "https://rand.wd5.myworkdayjobs.com/en-US/External_Career_Site",
                      "company": "RAND"}]}
    token = progress.current.set((t, "workday"))
    try:
        got = list(workday.fetch(client, cfg))
    finally:
        progress.current.reset(token)
    assert (t.running["workday"].made, t.running["workday"].expected) == (23, 23)
    assert len(got) == 21 and got[0].external_id == "rand:R0"
    assert (got[0].company, got[0].remote) == ("RAND", True)
    assert got[0].description == "Time type: Full time\n\nStudy & write."
    assert got[0].posted_at == datetime(2026, 11, 4, tzinfo=UTC)


def test_workday_sites_side_by_side():
    import httpx

    def handler(req):
        tenant = req.url.host.split(".")[0]
        if tenant == "down":
            return httpx.Response(500)
        if req.method == "POST":
            return httpx.Response(200, json={"total": 2, "jobPostings": [
                {"externalPath": f"/job/{i}"} for i in range(2)]})
        i = str(req.url).rsplit("/", 1)[1]
        return httpx.Response(200, json={"jobPostingInfo": {
            "id": i, "title": "T", "externalUrl": f"https://{tenant}/{i}"}})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    cfg = {"sites": [{"url": f"https://{t}.wd1.myworkdayjobs.com/S", "company": t.upper()}
                     for t in ("a", "down", "b")]}
    got = list(workday.fetch(client, cfg))
    # interleaved by site; the failing site is skipped
    assert [li.external_id for li in got] == ["a:0", "b:0", "a:1", "b:1"]
    assert {li.company for li in got} == {"A", "B"}


def test_workday_skips_known_jobs():
    import httpx

    from gnfj.fetching.known import Known, current

    asked = []

    def handler(req):
        if req.method == "POST":
            return httpx.Response(200, json={"total": 2, "jobPostings": [
                {"externalPath": f"/job/{i}"} for i in range(2)]})
        asked.append(str(req.url))
        return httpx.Response(200, json={"jobPostingInfo": {
            "id": "1", "title": "T", "externalUrl": "https://a.wd1.myworkdayjobs.com/S/job/1"}})

    k = Known(urls={"https://a.wd1.myworkdayjobs.com/S/job/0"})
    token = current.set(k)
    try:
        got = list(workday.fetch(httpx.Client(transport=httpx.MockTransport(handler)),
                                 {"sites": [{"url": "https://a.wd1.myworkdayjobs.com/S"}]}))
    finally:
        current.reset(token)
    assert asked == ["https://a.wd1.myworkdayjobs.com/wday/cxs/a/S/job/1"]
    assert [li.external_id for li in got] == ["a:1"]
    assert k.seen_urls == {"https://a.wd1.myworkdayjobs.com/S/job/0"}


def test_copy_db(tmp_path):
    src = DB(tmp_path / "src.db")
    src.upsert_listings([_listing(0), _listing(1), _listing(2)])
    src.conn.execute("DELETE FROM jobs WHERE external_id = '0'")  # src ids now 2, 3
    b = next(j for j in src.jobs() if j.external_id == "2")
    src.set_flag(b.id, "saved", True)
    src.save_score(b.id, classify(_job(location="Denver, CO"), MATCH), "rules")
    dst = DB(tmp_path / "dst.db")
    dst.upsert_listings([_listing(9)])
    with pytest.raises(UserError, match="already has jobs"):
        dst.copy_from(src)
    dst = DB(tmp_path / "empty.db")
    assert dst.copy_from(src) == (2, 1)
    got = {j.external_id: j for j in dst.jobs()}
    assert got["2"].id != b.id  # new ids; the score follows its job
    assert got["2"].flags == ["saved"] and got["2"].score is not None
    assert got["1"].score is None


def test_age_filter(tmp_path):
    from datetime import timedelta, timezone

    db = DB(tmp_path / "t.db")
    now = datetime.now(UTC)
    est = timezone(timedelta(hours=-5))
    db.upsert_listings([
        Listing("t", "new", "C", "T", "u", posted_at=(now - timedelta(hours=3)).astimezone(est)),
        Listing("t", "days", "C", "T", "u", posted_at=now - timedelta(days=2, hours=12)),
        Listing("t", "week", "C", "T", "u", posted_at=now - timedelta(days=5)),
        Listing("t", "old", "C", "T", "u", posted_at=now - timedelta(days=60)),
        Listing("t", "undated", "C", "T", "u"),  # first seen just now
    ])

    def ids(days):
        return sorted(j.external_id for j in db.jobs(max_age_days=days))

    assert ids(1) == ids(2) == ["new", "undated"]
    assert ids(3) == ["days", "new", "undated"]
    assert ids(7) == ["days", "new", "undated", "week"]
    assert len(ids(None)) == 5


def test_score_range_filter():
    from gnfj.models import JobScore

    db = DB(":memory:")
    scores = {"1": 40, "2": 60, "3": 84, "4": 85}
    db.upsert_listings([_listing(int(i)) for i in scores])
    for j in db.jobs(every=True):
        db.save_score(j.id, JobScore(work_mode="remote", home=False, remote_us=True,
                                     location_ok=True, score=scores[j.external_id],
                                     verdict="maybe", summary="", pros=[], cons=[]), "rules")

    def ids(**kw):
        return sorted(j.external_id for j in db.jobs(**kw))

    assert ids(min_score=60) == ["2", "3", "4"]
    assert ids(max_score=85) == ["1", "2", "3"]  # below it
    assert ids(min_score=60, max_score=85) == ["2", "3"]


def test_board_filter_and_tree(tmp_path):
    db = DB(tmp_path / "t.db")
    db.upsert_listings([
        Listing("workday", "rand:R1", "RAND", "T", "u"),
        Listing("workday", "a_b:R2", "AB", "T", "u"),
        Listing("workday", "axb:R3", "AXB", "T", "u"),  # "_" must not match any character
        Listing("hn", "123", "Acme", "T", "u"),
    ])

    def ids(*source):
        return sorted(j.external_id for j in db.jobs(source=list(source)))

    assert ids("workday:a_b") == ["a_b:R2"]
    assert ids("workday:rand", "hn") == ["123", "rand:R1"]
    assert len(ids("workday")) == 3
    assert db.source_tree({"workday"}) == [
        ("hn", []), ("workday", [("a_b", "AB"), ("axb", "AXB"), ("rand", "RAND")])]


def test_source_tree_is_kept_till_new_jobs_or_old(tmp_path, monkeypatch):
    from gnfj import store as dbmod

    db = DB(tmp_path / "t.db")
    db.upsert_listings([Listing("hn", "1", "Acme", "Dev", "u")])
    assert db.source_tree(()) == [("hn", [])]
    db._exec("INSERT INTO jobs (source, external_id, company, title, url, first_seen, "
             "last_seen) VALUES ('remoteok', '2', 'B', 'Dev', 'u', 'x', 'x')")  # as sync does
    assert db.source_tree(()) == [("hn", [])]  # kept
    db.upsert_listings([Listing("himalayas", "3", "C", "Dev", "u")])  # new jobs here: rebuilt
    assert [s for s, _ in db.source_tree(())] == ["himalayas", "hn", "remoteok"]
    db._exec("INSERT INTO jobs (source, external_id, company, title, url, first_seen, "
             "last_seen) VALUES ('usajobs', '4', 'D', 'Dev', 'u', 'x', 'x')")
    monkeypatch.setattr(dbmod, "KEPT_MAX_AGE", 0)
    rebuilt = threading.Event()
    real = db._sources.reread
    monkeypatch.setattr(db._sources, "reread", lambda: (real(), rebuilt.set()))
    assert "usajobs" not in dict(db.source_tree(()))  # old: the kept ones, rebuilt meanwhile
    assert rebuilt.wait(5)
    assert "usajobs" in dict(db.source_tree(()))


def test_pay_filter(tmp_path):
    db = DB(tmp_path / "t.db")
    db.upsert_listings([_listing(i) for i in range(1, 4)])
    a, b, c = sorted(db.jobs(), key=lambda j: j.id)
    db.save_score(a.id, classify(_job(description="Pay: $40-$60 per hour"), MATCH), "rules")
    db.save_score(b.id, classify(_job(description="Salary: $150,000 - $180,000"), MATCH), "rules")
    # c is unscored: no pay found, so not hourly
    assert [j.id for j in db.jobs(pay="hourly")] == [a.id]
    assert sorted(j.id for j in db.jobs(pay="not-hourly")) == [b.id, c.id]


def test_experience_level():
    from gnfj.classify import level

    def lv(title, description=""):
        return level(_job(title=title, description=description))[:2]

    assert lv("Software Engineering Intern") == ("new-hire", False)
    assert lv("New Grad Software Engineer") == ("new-hire", False)
    assert lv("Entry-Level Data Analyst") == ("new-hire", False)
    assert lv("Software Engineer (Early Career)") == ("new-hire", False)
    assert lv("Early-career Data Engineer") == ("new-hire", False)
    assert lv("Junior Developer") == ("junior", False)
    assert lv("Jr. Backend Engineer") == ("junior", False)
    assert lv("Software Engineer I") == ("junior", False)
    assert lv("Senior Software Engineer") == ("senior", False)
    assert lv("Sr. Engineer") == ("senior", False)
    assert lv("Tech Lead, Payments") == ("senior", False)
    assert lv("Software Engineer II") == ("senior", False)
    assert lv("Senior Software Engineer I") == ("senior", False)  # the word, not the numeral
    assert lv("Staff Engineer") == ("super-senior", False)
    assert lv("Principal Architect") == ("super-senior", False)
    assert lv("Senior Staff AI Engineer") == ("super-senior", False)
    # Nothing in the title: the most years of experience asked (a range's low end), guessed
    assert lv("Software Engineer", "7+ years of experience building software. "
              "At least 1 year of hands-on experience with LLMs.") == ("senior", True)
    assert lv("Software Engineer", "1-2 years of professional experience") == ("junior", True)
    assert lv("Software Engineer", "2+ years of experience") == ("junior", True)
    assert lv("Software Engineer", "3-5 years of professional experience") == ("senior", True)
    assert lv("Software Engineer", "4+ years' experience in delivery") == ("senior", True)
    assert lv("Software Engineer", "0-1 years of experience") == ("new-hire", True)
    assert lv("Software Engineer", "12 years of industry experience") == ("super-senior", True)
    assert lv("Software Engineer", "Founded 50 years ago; 50 years of experience") == ("", False)
    assert lv("Software Engineer", "Great benefits.") == ("", False)
    assert lv("Data Engineer", "intern mentoring") == ("", False)  # the title decides, not text
    # What decided it, for showing: the title's words, or the asking sentence (the most years)
    assert level(_job(title="Senior Software Engineer")).why == "the title: “Senior”"
    why = level(_job(title="Software Engineer", description=(
        "About us.\nWe want 7+ years of experience building software. At least 1 year of "
        "experience with LLMs."))).why
    assert why == ("the years of experience asked: “We want 7+ years of experience building "
                   "software.”")
    long = level(_job(title="Engineer", description="Must have " + "very " * 50
                      + "5 years of experience.")).why
    assert long.endswith("…”") and len(long) < 200
    assert level(_job(title="Engineer")) == ("", False, "")


def test_level_filter_and_display():
    from gnfj.web import app as web

    web.db.upsert_listings([_listing(1, "Senior Engineer"), _listing(2, "Software Engineer"),
                            _listing(3, "Software Engineer")])
    a, b, c = sorted(web.db.jobs(every=True, user=U), key=lambda j: j.id)
    web.db.save_score(a.id, classify(_job(title="Senior Engineer"), MATCH), "rules", user=U)
    web.db.save_score(b.id, classify(_job(title="Software Engineer",
                                          description="5+ years of experience"), MATCH), "rules",
                                                  user=U)
    web.db.save_score(c.id, classify(_job(title="Software Engineer"), MATCH), "rules", user=U)
    assert (web.db.job(b.id, user=U).level, web.db.job(b.id,
            user=U).level_guessed) == ("senior", True)
    client = _signed_in(web)

    def listed(levels):
        html = client.get("/jobs", params={"level": levels}).text
        return sorted(int(i) for i in re.findall(r'data-job="(\d+)"', html))

    assert listed(["senior"]) == [a.id, b.id]
    assert listed(["unspecified"]) == [c.id]
    assert listed(["senior", "unspecified"]) == [a.id, b.id, c.id]
    assert listed(["junior"]) == []
    assert listed([]) == [a.id, b.id, c.id]
    page = client.get("/", params={"level": "senior"}).text
    assert 'name="level" value="senior" checked' in page and "> Super-Senior</label>" in page
    shown = client.get("/jobs", params={"cols": ["role", "level"]}).text
    assert "Senior <span class=\"small\">(guessed)</span>" in shown
    panel = client.get(f"/jobs/{b.id}", headers={"hx-request": "true"}).text
    assert "· Senior <span class=\"muted\">(guessed)</span>" in panel
    assert ("<strong>Level</strong> Senior (guessed), from the years of experience asked: "
            "“5+ years of experience”") in panel
    assert "neither the title nor the text says" in client.get(
        f"/jobs/{c.id}", headers={"hx-request": "true"}).text


def test_local_means_on_site_or_hybrid_here():
    from gnfj.models import JobScore

    db = DB(":memory:")
    modes = {"1": ("onsite", True, False), "2": ("hybrid", True, False),
             "3": ("unknown", True, False), "4": ("remote", True, True),
             "5": ("remote", False, True), "6": ("onsite", False, False)}
    db.upsert_listings([_listing(int(i)) for i in modes])
    for j in db.jobs(every=True):
        mode, home, remote_us = modes[j.external_id]
        db.save_score(j.id, JobScore(work_mode=mode, home=home, remote_us=remote_us,
                                     location_ok=True, score=50, verdict="maybe", summary="",
                                     pros=[], cons=[]), "rules")

    def ids(**kw):
        return sorted(j.external_id for j in db.jobs(**kw))

    assert ids(remote="local") == ["1", "2"]  # on site or hybrid, here
    assert ids(remote="local", unspecified=True) == ["1", "2", "3"]  # and not saying
    assert ids(remote="home") == ["1", "2", "4", "5"]  # or remote
    assert ids(remote="home", unspecified=True) == ["1", "2", "3", "4", "5"]
    assert ids(remote="only") == ["4", "5"]


def test_include_unspecified_box():
    from gnfj.web import app as web

    client = _signed_in(web)
    assert '<label class="unspecified" hidden>' in client.get("/", params={"remote": ""}).text
    page = client.get("/", params={"remote": "local", "unspecified": "1"}).text
    assert ('<label class="unspecified"><input type="checkbox" name="unspecified" value="1" '
            'checked> Include unspecified</label>') in page


def test_default_filters():
    from gnfj.web import app as web

    client = _signed_in(web)
    assert '<input type="checkbox" class="loc-all" checked> All' in client.get("/").text
    assert "No defaults" in client.get("/preferences").text
    # The filter panel's button saves what's set, but not the search or companies
    out = client.post("/preferences/default-filters", data={
        "q": "kotlin", "source": "hn", "company": "Acme", "remote": "home", "age": "7",
        "level": ["senior", "super-senior"], "min_score": "60", "max_score": "85", "pay": "",
        "page": "2"})
    assert "Saved as your defaults." in out.text
    # The list takes them as its defaults at once (as the form sends them now)
    assert json.loads(out.headers["HX-Trigger"]) == {"defaultsSaved": {"query": (
        "min_score=60&max_score=85&age=7&level=senior&level=super-senior&source=hn&loc=local"
        "&loc=remote&include=other&include=saved")}}
    assert web.db.default_filters(user=U) == (
        "min_score=60&max_score=85&remote=home&age=7&level=senior&level=super-senior"
        "&source=hn")
    page = client.get("/").text  # opened with no filter set: the defaults
    # An old Local or Remote (remote=home): On-Site and Remote checked
    assert 'name="loc" value="local" checked' in page
    assert 'name="loc" value="remote" checked' in page
    assert 'name="loc" value="relocate" checked' not in page and 'loc-all" checked' not in page
    # Back to defaults knows them (as the form sends them now), to stay disabled while
    # they're what's set
    assert ('data-defaults="min_score=60&amp;max_score=85&amp;age=7&amp;level=senior&amp;'
            'level=super-senior&amp;source=hn&amp;loc=local&amp;loc=remote&amp;include=other&amp;'
            'include=saved"') in page
    assert '<option value="60" selected>≥ 60</option>' in page
    assert '<option value="85" selected>&lt; 85</option>' in page
    assert ('data-keys="min_score max_score loc remote unspecified age pay pay_min pay_max level '
            'include show hidden_view status saved hide_saved source company"') in page
    assert '<option value="7" selected>Past week</option>' in page
    assert ">Past 2 days</option>" in page and ">Past 3 days</option>" in page
    assert 'name="level" value="super-senior" checked' in page
    page = client.get("/", params={"q": "x", "cols": "role"}).text  # as Back to defaults leaves it
    assert 'name="loc" value="local" checked' in page
    # Any filter set in the URL: as given, no defaults (All chosen stays All)
    page = client.get("/", params={"min_score": ""}).text
    assert 'loc-all" checked' in page
    assert 'name="level" value="senior" checked' not in page
    prefs = client.get("/preferences").text
    for words in ("<th>Score</th><td>≥ 60, &lt; 85</td>",
                  "<th>Location</th><td>On-Site, Remote</td>",
                  "<th>Freshness</th><td>Past week</td>",
                  "<th>Level</th><td>Senior, Super-Senior</td>",
                  "<th>Sources</th><td>hn</td>"):
        assert words in prefs
    client.post("/preferences/default-filters/reset")
    assert web.db.default_filters(user=U) == "" and "No defaults" in client.get("/preferences").text


def test_sort_columns(tmp_path):
    db = DB(tmp_path / "t.db")
    db.upsert_listings([_listing(1, "Beta Engineer"), _listing(2, "alpha Engineer"),
                        _listing(3, "Gamma Engineer")])
    ids = {j.title: j.id for j in db.jobs()}
    pay = {"Beta Engineer": "Salary: $150,000 - $180,000",  # a year
           "alpha Engineer": "Pay: $40-$60 per hour"}      # 124,800 a year at most
    for title, job_id in ids.items():
        db.save_score(job_id, classify(_job(title=title, description=pay.get(title, "")),
                                       MATCH), "rules")

    def order(sort):
        return [j.title for j in db.jobs(sort=sort)]

    assert order("role") == ["alpha Engineer", "Beta Engineer", "Gamma Engineer"]  # any case
    assert order("-role") == ["Gamma Engineer", "Beta Engineer", "alpha Engineer"]
    assert order("salary") == ["alpha Engineer", "Beta Engineer", "Gamma Engineer"]  # no pay last
    assert order("-salary") == ["Beta Engineer", "alpha Engineer", "Gamma Engineer"]
    assert order("nonsense") == order("")  # unknown: best first
    # Stable: by company (all the same here: "C"), ties keep the earlier sort's order
    assert order("company,-role") == ["Gamma Engineer", "Beta Engineer", "alpha Engineer"]
    assert order("-company,role") == ["alpha Engineer", "Beta Engineer", "Gamma Engineer"]
    assert order("salary,nonsense,role") == order("salary")  # unknown keys skipped


def test_pickers_have_find_boxes():
    from gnfj.web import app as web

    page = _signed_in(web).get("/").text
    assert 'class="find" placeholder="Find a source"' in page
    assert 'class="find" placeholder="Find a company"' in page


def test_sortable_headers():
    from gnfj.web import app as web

    client = _signed_in(web)
    page = client.get("/").text
    assert '<button type="button" class="sort" data-sort="score">Score</button>' in page
    assert 'name="sort" value=""' in page and '" aria-sort="' not in page
    page = client.get("/", params={"sort": "-posted"}).text
    assert 'data-col="posted" data-width="10%" aria-sort="descending"' in page
    assert 'name="sort" value="-posted"' in page
    assert client.get("/jobs", params={"sort": "company"}).status_code == 200
    page = client.get("/", params={"sort": "company,-posted"}).text  # the latest is marked
    assert 'data-col="company" data-width="15%" aria-sort="ascending"' in page
    assert 'data-col="posted" data-width="10%" aria-sort' not in page


def test_clearance_jobs_left_out_unless_opted_in():
    from gnfj.web import app as web

    web.db.upsert_listings([_listing(1), _listing(2), _listing(3)])
    a, b, c = sorted(web.db.jobs(user=U), key=lambda j: j.id)
    need = classify(_job(description="Active TS/SCI clearance required."), MATCH)
    assert need.clearance and not classify(_job(), MATCH).clearance
    web.db.save_score(a.id, need, "rules", user=U)
    web.db.save_score(b.id, classify(_job(), MATCH), "rules", user=U)
    web.db._exec("UPDATE scores SET clearance = NULL WHERE job_id = ?", (b.id,))  # scored before
    # c is unscored
    client = _signed_in(web)

    def listed(**params):
        html = client.get("/jobs", params=params).text
        return sorted(int(i) for i in re.findall(r'data-job="(\d+)"', html))

    assert listed() == [b.id, c.id]
    assert listed(hidden_view="1") == [a.id]
    assert listed(status="only-hidden") == [a.id]  # the old filter, in a link
    prefs = client.get("/preferences").text
    assert 'name="include_clearance" value="1">' in prefs  # unchecked
    client.post("/preferences", data={"opt_in_listed": "1", "include_clearance": "1"})
    assert web.db.include_clearance(user=U) and listed() == [a.id, b.id, c.id]
    assert 'name="include_clearance" value="1" checked' in client.get("/preferences").text
    saved = client.post("/preferences", data={"opt_in_listed": "1"}).text  # unchecked
    assert "Saved." in saved and "Rescore" not in saved
    assert not web.db.include_clearance(user=U) and listed() == [b.id, c.id]


def test_pay_range_filter(tmp_path):
    from gnfj.classify import pay

    assert pay("Pay: $40-$60 per hour") == ("$40–$60/hr", 40, 60, "hr")
    assert pay("Salary: $150,000 - $180,000")[1:] == (150_000, 180_000, "")
    assert pay("no numbers here") is None

    db = DB(tmp_path / "t.db")
    db.upsert_listings([_listing(i) for i in range(1, 5)])
    a, b, c, d = sorted(db.jobs(), key=lambda j: j.id)
    db.save_score(a.id, classify(_job(description="Pay: $40-$60 per hour"), MATCH), "rules")
    db.save_score(b.id, classify(_job(description="Salary: $150,000 - $180,000"), MATCH), "rules")
    db.save_score(c.id, classify(_job(description="Salary: $90,000 - $100,000"), MATCH), "rules")
    # d has no pay: never in a range

    def ids(**kw):
        return sorted(j.id for j in db.jobs(**kw))

    assert ids(pay="hourly", pay_min=50) == [a.id]  # per hour; overlaps $40–$60
    assert ids(pay="hourly", pay_min=70) == []
    assert ids(pay_min=110_000) == [a.id, b.id]  # per year: $60/hr is $124,800
    assert ids(pay="not-hourly", pay_min=110_000) == [b.id]
    assert ids(pay="not-hourly", pay_max=95_000) == [c.id]


def test_rescore_reports_progress(tmp_path):
    from gnfj import scoring

    db = DB(tmp_path / "t.db")
    db.upsert_listings([_listing(1), _listing(2)])
    db.save_preferences({"locations": "Denver", "skills": "Kotlin"}, "a@x")
    db.save_preferences({"locations": "Lima", "skills": "React"}, "b@x")
    seen = []
    # facts once, then each user's fits: 2 jobs x (1 + 2 users), progress per batch
    assert scoring.rescore_all(db, progress=lambda done, total: seen.append((done, total))) == 4
    assert seen == [(6, 6)]
    assert scoring.rescore_all(db, ["a@x"]) == 2 and db.jobs(user="a@x")[0].score is not None


def test_search_ignores_case(tmp_path):
    db = DB(tmp_path / "t.db")
    db.upsert_listings([_listing(1, title="Backend Engineer")])
    assert len(db.jobs(q="backend")) == len(db.jobs(q="BACKEND")) == 1


def test_known_jobs_and_seen(tmp_path):
    db = DB(tmp_path / "t.db")
    db.upsert_listings([_listing(1), _listing(2)])
    db.conn.execute("UPDATE jobs SET fetched_at = '2000-01-01T00:00:00+00:00', "
                    "last_seen = '2000-01-01T00:00:00+00:00' WHERE external_id = '2'")
    k = db.known(["t", "other"])
    assert k["t"].ids == {"1"} and k["other"].ids == set()  # 2 is stale: fetch it again
    k["t"].has_id("1")
    db.queue_seen(k)  # a round's: through the worker's store, saved by the pipeline
    db.mark_seen(db.take_seen())
    seen = dict(db.conn.execute("SELECT external_id, last_seen FROM jobs"))
    assert seen["1"] > seen["2"] == "2000-01-01T00:00:00+00:00" and db.take_seen() == []


def test_linguistlist_parse():
    xml = """<rss><channel><item>
        <title>Jobs: Professor of Practice in Spanish, Language Program, Tulane University</title>
        <link>https://linguistlist.org/issues/37/3686/</link>
        <pubDate>2026-11-09T06:05:02.350609-05:00</pubDate>
        <description>Lead the &amp;lt;b&amp;gt;Spanish&amp;lt;/b&amp;gt; program.</description>
    </item></channel></rss>"""
    [li] = linguistlist.parse(xml)
    assert (li.external_id, li.company) == ("37/3686", "Tulane University")
    assert li.title == "Professor of Practice in Spanish, Language Program"
    assert li.description == "Lead the Spanish program."
    assert li.posted_at.date().isoformat() == "2026-11-09"


def test_techjobsforgood_parse():
    card = ('<div class="ui raised fluid card job-card"><a href="/jobs/37771/?ref=homepage">'
            '<span class="location" title="x">New York, NY / Washington, DC (Hybrid)</span>'
            '<a href="/jobs/37771/?ref=homepage">View</a>')
    other = '<div class="ui raised fluid card job-card"><a href="/jobs/2/">no location</a>'
    assert techjobsforgood.parse_cards(f"<html>{card}{other}") == {
        "37771": "New York, NY / Washington, DC (Hybrid)", "2": ""}
    ld = {"@type": "JobPosting", "title": "SRE", "datePosted": "2026-11-09",
          "hiringOrganization": {"name": "Council on Foreign Relations"},
          "employmentType": "FULL_TIME", "jobLocationType": "TELECOMMUTE",
          "baseSalary": {"currency": "USD", "value": {"minValue": 150000, "maxValue": 175000,
                                                      "unitText": "YEAR"}},
          "description": "<p>Keep CFR.org up.</p>"}
    page = f'<script type="application/ld+json">{json.dumps(ld)}</script>'
    li = techjobsforgood.parse("37771", "New York, NY (Hybrid)", page)
    assert (li.company, li.location, li.remote) == (
        "Council on Foreign Relations", "New York, NY (Hybrid)", None)
    assert li.description == ("Employment type: FULL_TIME\n"
                              "Salary: 150000-175000 USD per YEAR\n\nKeep CFR.org up.")
    assert techjobsforgood.parse("1", "", "<html></html>") is None


def test_techjobsforgood_hidden_jobs():
    banner = '<a href="/upgrade-to-premium/">Upgrade to see 1,876 additional jobs</a>'
    assert techjobsforgood.hidden_jobs(f"<html>{banner}</html>") == 1876
    assert techjobsforgood.hidden_jobs("<html></html>") == 0


def test_workable_parse():
    job = {"shortcode": "B5CE217424", "title": "IT Consultant", "remote": True,
           "published": "2026-10-29T00:00:00.000Z",
           "locations": [{"country": "Rwanda"}, {"city": "Nairobi", "country": "Kenya"},
                         {"country": "Hidden", "hidden": True}],
           "description": "<p>Implement.</p>", "requirements": "<p>OpenFn.</p>"}
    li = workable.parse("openfn", "OpenFn", job)
    assert (li.external_id, li.company, li.remote) == ("openfn:B5CE217424", "OpenFn", True)
    assert li.location == "Rwanda; Nairobi, Kenya"
    assert li.description == "Implement.\n\nOpenFn."
    assert li.url == "https://apply.workable.com/openfn/j/B5CE217424/"


def test_bamboohr_parse():
    job = {"id": "15", "jobOpeningName": "IT Security Engineer", "isRemote": None,
           "locationType": "0", "location": {"city": "London", "state": None}}
    detail = {"description": "<p>Secure &amp; patch.</p>", "datePosted": "2026-10-29",
              "jobOpeningShareUrl": "https://acme.bamboohr.com/careers/15"}
    li = bamboohr.parse("acme", "Acme", job, detail)
    assert (li.external_id, li.company, li.remote, li.location) == (
        "acme:15", "Acme", False, "London")
    assert li.description == "Secure & patch."
    assert li.posted_at == datetime(2026, 10, 29, tzinfo=UTC)
    assert bamboohr.parse("acme", "Acme", {**job, "locationType": "1"}, {}).remote is True


def test_reliefweb_parse():
    fields = {"id": 4238054, "title": "Communications Centre Operator",
              "body-html": "<p><strong>Duty station:</strong> Manila</p>",
              "country": [{"name": "Philippines"}], "city": [{"name": "Manila"}],
              "source": [{"name": "International Organization for Migration"}],
              "type": [{"name": "Job"}], "experience": [{"name": "0-2 years"}],
              "url_alias": "https://reliefweb.int/job/4238054/communications-centre-operator",
              "date": {"created": "2026-11-12T01:59:48+00:00",
                       "closing": "2026-11-26T00:00:00+00:00"}}
    li = reliefweb.parse(fields)
    assert (li.external_id, li.company, li.location) == (
        "4238054", "International Organization for Migration", "Manila; Philippines")
    assert li.description.startswith("Type: Job\nExperience: 0-2 years\nCloses: 2026-11-26\n\n")
    assert li.posted_at == datetime(2026, 11, 12, 1, 59, 48, tzinfo=UTC)


def test_reliefweb_needs_appname(monkeypatch):
    monkeypatch.delenv("RELIEFWEB_APPNAME", raising=False)
    with pytest.raises(UserError, match="RELIEFWEB_APPNAME"):
        next(reliefweb.fetch(None, {}))


def test_getonbrd_parse():
    job = {"id": "data-analyst-acme-san-jose", "links": {"public_url": "https://gob/j/1"},
           "attributes": {"title": "Data Analyst", "remote": False,
                          "countries": ["Costa Rica"], "category_name": "Data",
                          "min_salary": 2500, "max_salary": 3500, "published_at": 1794442211,
                          "functions_headline": "What you'll do", "functions": "<p>Analyze.</p>",
                          "benefits": "<ul><li>Remote Fridays</li></ul>",
                          "company": {"data": {"attributes": {"name": "Acme"}}}}}
    li = getonbrd.parse(job)
    assert (li.external_id, li.company, li.location, li.remote, li.url) == (
        "data-analyst-acme-san-jose", "Acme", "Costa Rica", False, "https://gob/j/1")
    assert li.description.startswith(
        "Category: Data\nSalary: 2500-3500 USD/month\n\nWhat you'll do\nAnalyze.")
    assert li.posted_at == parse_ts(1794442211)


def test_usajobs_parse():
    data = {"SearchResult": {"SearchResultItems": [{
        "MatchedObjectId": "812345600",
        "MatchedObjectDescriptor": {
            "PositionTitle": "Language Specialist (Russian)",
            "PositionURI": "https://www.usajobs.gov:443/job/812345600",
            "OrganizationName": "Federal Bureau of Investigation",
            "DepartmentName": "Department of Justice",
            "PositionLocationDisplay": "Washington, District of Columbia",
            "PositionRemuneration": [{"MinimumRange": "72553", "MaximumRange": "112240",
                                      "Description": "Per Year"}],
            "PublicationStartDate": "2026-11-02T00:00:00.0000",
            "ApplicationCloseDate": "2026-11-30T23:59:59.9970",
            "QualificationSummary": "Fluency in Russian.",
            "UserArea": {"Details": {"JobSummary": "Translate &amp; interpret.",
                                     "MajorDuties": ["Translates documents."],
                                     "HiringPath": ["fed-internal-search"],
                                     "HiringPathDisplay": ["Internal to an agency"],
                                     "SecurityClearance": "Top Secret",
                                     "RemoteIndicator": False}}}}]}}
    [li] = usajobs.parse(data)
    assert (li.external_id, li.remote) == ("812345600", False)
    assert li.company == "Federal Bureau of Investigation"
    assert li.posted_at == datetime(2026, 11, 2, tzinfo=UTC)
    assert "Who may apply: Internal to an agency (NOT open to the general" in li.description
    assert "Translate & interpret." in li.description


def test_hn_parse():
    thread = {"children": [
        {"id": 1, "text": "Acme | Staff Engineer | SF or REMOTE<p>We build things.",
         "created_at": "2026-11-01T00:00:00Z"},
        {"id": 2, "text": None},
    ]}
    [li] = hn.parse(thread)
    assert (li.company, li.title, li.location, li.remote) == (
        "Acme", "Staff Engineer", "SF or REMOTE", True)


@pytest.fixture(autouse=True)
def _no_database_url(monkeypatch):
    monkeypatch.delenv("GNFJ_APP_DATABASE_URL", raising=False)  # never the real database


@pytest.fixture(autouse=True)
def _web_db(_no_database_url, tmp_path, monkeypatch):
    from gnfj.web import app as web

    monkeypatch.setattr(web, "db", DB(tmp_path / "web.db"))  # never the real gnfj.db


U = "u@example.com"  # the signed-in user (_signed_in)


def _signed_in(web):
    """A client for the web app with a signed-in user (in whatever web.db is now)."""
    from fastapi.testclient import TestClient

    from gnfj import accounts

    web.db.save_user("u@example.com", accounts.hash_password("pw"))
    client = TestClient(web.app)
    client.cookies.set(accounts.SESSION_COOKIE, web.db.create_session("u@example.com"))
    return client


def test_responses_say_where_their_time_went():
    from gnfj.web import app as web

    timing = _signed_in(web).get("/jobs").headers["Server-Timing"]
    db, *parts, total = timing.split(", ")
    assert re.fullmatch(r'db;dur=\d+\.\d;desc="[1-9]\d* statements"', db), timing
    # the parts timed: signing in, the jobs, rendering
    assert [p.split(";")[0] for p in parts] == ["auth", "rows", "render"], timing
    assert all(re.fullmatch(r"\w+;dur=\d+\.\d", p) for p in parts), timing
    assert re.fullmatch(r"total;dur=\d+\.\d", total), timing


def test_slow_statements_are_logged_with_their_sql(tmp_path, monkeypatch, caplog):
    from gnfj import store as dbmod

    db = DB(tmp_path / "t.db")
    monkeypatch.setattr(dbmod, "SLOW_SQL_MS", 0)
    times = dbmod.SqlTimes()
    token = dbmod.sql_times.set(times)
    try:
        db._exec("SELECT  COUNT(*)\n  FROM jobs WHERE title = ?", ("secret",))
    finally:
        dbmod.sql_times.reset(token)
    assert times.count == 1 and times.ms >= 0
    assert "SELECT COUNT(*) FROM jobs WHERE title = ?" in caplog.text
    assert "secret" not in caplog.text  # the SQL, not its arguments


def test_built_scripts_served_by_content_name_compressed_and_kept(tmp_path, monkeypatch):
    from gnfj.web import app as web

    monkeypatch.setattr(web, "UI_DIST", tmp_path)
    (tmp_path / "filters-ABC123.js").write_text("let x = 1;")
    (tmp_path / "filters-ABC123.js.br").write_bytes(b"brotli")
    (tmp_path / "filters-ABC123.js.gz").write_bytes(gzip.compress(b"let x = 1; // gz"))
    (tmp_path / "manifest.json").write_text(
        '{"filters.js": "filters-ABC123.js", "htmx.js": "htmx-DEF456.js"}')
    client = _signed_in(web)
    page = client.get("/").text
    assert 'src="/ui/dist/filters-ABC123.js"' in page
    assert '<script src="/ui/dist/htmx-DEF456.js"></script>' in page  # from this site

    def get(name, accept):
        return client.get(f"/ui/dist/{name}", headers={"Accept-Encoding": accept})
    r = get("filters-ABC123.js", "gzip, deflate, br")
    assert r.headers["Content-Encoding"] == "br" and r.headers["Vary"] == "Accept-Encoding"
    assert r.headers["Cache-Control"] == "public, max-age=31536000, immutable"
    gz = get("filters-ABC123.js", "gzip")
    assert gz.headers["Content-Encoding"] == "gzip" and gz.text == "let x = 1; // gz"
    plain = get("filters-ABC123.js", "identity")
    assert "Content-Encoding" not in plain.headers and plain.text == "let x = 1;"
    assert plain.headers["Content-Type"].startswith("text/javascript")
    (tmp_path / "reload.js").write_text("// a development build's")  # not in the manifest
    assert get("reload.js", "br").headers["Cache-Control"] == "no-cache"
    for bad in ("nope.js", "manifest.json", "filters-ABC123.js.br", "..%2Fsecret.js"):
        assert get(bad, "br").status_code == 404, bad


def test_scripts_by_plain_name_without_a_manifest(tmp_path, monkeypatch):
    from gnfj.web import app as web

    monkeypatch.setattr(web, "UI_DIST", tmp_path)
    (tmp_path / "filters.js").write_text("let x = 1;")
    client = _signed_in(web)
    page = client.get("/").text
    assert 'src="/ui/dist/filters.js"' in page
    assert '<script src="/ui/dist/htmx.js"></script>' in page and "unpkg" not in page
    assert client.get("/ui/dist/filters.js").headers["Cache-Control"] == "no-cache"


def test_pages_gzipped():
    from gnfj.web import app as web

    web.db.upsert_listings([_listing(i) for i in range(1, 30)])
    client = _signed_in(web)
    page = client.get("/", headers={"Accept-Encoding": "gzip"})
    assert page.headers["Content-Encoding"] == "gzip" and "<table" in page.text
    plain = client.get("/", headers={"Accept-Encoding": "identity"})
    assert "Content-Encoding" not in plain.headers
    assert "Server-Timing" in page.headers


def _listing(i: int, title: str = "Backend Engineer") -> Listing:
    return Listing(source="t", external_id=str(i), company="C", title=title, url="u")


def test_upsert_counts_new_only(tmp_path):
    db = DB(tmp_path / "t.db")
    assert db.upsert_listings([_listing(1), _listing(2)]) == 2
    assert db.upsert_listings([_listing(1), _listing(3)]) == 1
    assert len(db.jobs()) == 3


def test_prune_deletes_jobs_not_listed_lately_except_my_jobs(tmp_path):
    db = DB(tmp_path / "t.db")
    db.upsert_listings([_listing(i) for i in (1, 2, 3)])
    score_unscored(db)  # facts for each: deleted with their job
    ids = {j.external_id: j.id for j in db.jobs()}
    db.set_flag(ids["1"], "unwanted", True, U)
    db.add_to_my_jobs(U, "t", "2")
    old = "2026-01-01T00:00:00+00:00"
    db._exec("UPDATE jobs SET last_seen = ? WHERE external_id IN ('1', '2')", (old,))
    assert db.prune_jobs("2026-02-01T00:00:00+00:00") == 1  # 2 is in My Jobs; 3 listed lately
    assert sorted(j.external_id for j in db.jobs(every=True)) == ["2", "3"]
    for table in ("scores", "job_statuses"):
        assert db._exec(f"SELECT COUNT(*) AS n FROM {table} WHERE job_id = ?",
                        (ids["1"],)).fetchone()["n"] == 0
    assert db.prune_jobs("2026-02-01T00:00:00+00:00") == 0


def test_prune_deletes_old_fetch_history(tmp_path, monkeypatch, capsys):
    from gnfj.fetching.sources import SourceRun
    from gnfj.store import _now

    db_file = tmp_path / "t.db"
    db = DB(db_file)
    for _ in range(2):
        db.add_stage_time("saving", 5, 1.0, "t")
        db.save_hits([("t", "1", "s", "us")])
        db.add_requests({"t": 3})
        now = _now()
        rid = db.start_fetch_round(now, None, "scheduled", now)
        db.finish_fetch_round(rid, now, "done", {"t": SourceRun(now, now, 4, None)})
        db.save_hits([("t", "2", "s", "us")])  # the second time: listed lately
    old = "2025-01-01T00:00:00+00:00"
    db._exec("UPDATE stage_times SET ended_at = ? WHERE rowid = 1", (old,))
    db._exec("UPDATE search_hits SET last_seen = ? WHERE external_id = '1'", (old,))
    db._exec("UPDATE fetch_rounds SET started_at = ? WHERE id = ?", (old, rid - 1))
    db._exec("UPDATE daily_requests SET day = '2025-01-01'")
    db._exec("INSERT INTO requests (source, month, count) VALUES ('t', '2025-01', 1)")
    db.conn.commit()  # for the command's own connection
    cfg = tmp_path / "c.toml"
    cfg.write_text(f'db_path = "{db_file}"\n')
    monkeypatch.setattr("sys.argv", ["gnfj", "-c", str(cfg), "prune"])
    main()
    out = capsys.readouterr().out
    assert "0 jobs not listed since" in out
    assert ("search_hits 1, stage_times 1, fetch_round_sources 1, fetch_rounds 1, "
            "daily_requests 1, requests 1") in out
    assert [r["id"] for r in db.fetch_round_history()] == [rid]
    assert len(db.stage_times()) == 1 and db.requests_this_month() == {"t": 6}
    assert db._exec("SELECT external_id FROM search_hits").fetchall()[0]["external_id"] == "2"


MATCH = MatchConfig(
    preferred_locations=["Boulder"],
    locations=["Denver", "Buckley", "Colorado", "London"],
    languages={"English": "fluent", "Spanish": "fluent", "Russian": "intermediate"},
    skills=["Kotlin", "Kafka", "Elasticsearch", "REST", "distributed systems"],
    home=["Colorado", "Denver", "Boulder"],
)


def _job(title="Senior Software Engineer", location="Denver, CO", description="", remote=None):
    return Job(source="t", external_id="1", company="Acme", title=title, url="u",
               description=description, location=location, remote=remote)


def test_colorado_locations_are_ok():
    for loc in ("Denver, CO, US", "Buckley AFB, CO", "Boulder, Colorado"):
        assert classify(_job(location=loc), MATCH).verdict != "bad location", loc
    assert "top choice" in classify(_job(location="Boulder, CO"), MATCH).pros[0]


def test_unlisted_city_is_bad_location():
    r = classify(_job(location="San Francisco, CA | New York City, NY"), MATCH)
    assert r.verdict == "bad location" and not r.location_ok
    assert r.cons[0].startswith("location: San Francisco")


def test_remote_eligibility():
    assert classify(_job(location="Remote (United States)"), MATCH).location_ok
    assert classify(_job(location="Remote", remote=True), MATCH).location_ok
    us_offices = "Remote-Friendly (Travel-Required) | San Francisco, CA | Seattle, WA"
    assert classify(_job(location=us_offices), MATCH).location_ok
    assert classify(_job(location="San Francisco HYBRID (3 days/wk) or REMOTE (US)"),
                    MATCH).location_ok
    r = classify(_job(location="Remote (Armenia, Belgium)", remote=True), MATCH)
    assert r.verdict == "bad location" and r.cons[0] == "remote only from Armenia, Belgium"
    r = classify(_job(location="India (REMOTE / ONSITE)"), MATCH)
    assert r.verdict == "bad location" and r.cons[0] == "remote only from India"


def test_no_places_given_location_does_not_count():
    r = classify(_job(location="San Francisco, CA"), MatchConfig(skills=["Kotlin"]))
    assert r.location_ok and r.verdict != "bad location"
    assert not any(c.startswith("location") for c in r.cons)


def test_unstated_location_is_not_bad():
    r = classify(_job(location="Multiple Locations"), MATCH)
    assert r.location_ok and r.verdict != "bad location"


def test_remote_us():
    for loc, want in [("Remote (United States)", True), ("Remote", True),
                      ("San Francisco HYBRID or REMOTE (US)", True),
                      ("REMOTE (US/Canada/India)", True), ("Remote (Germany)", False),
                      ("India (REMOTE / ONSITE)", False), ("Denver, CO", False)]:
        assert remote_us(_job(location=loc), work_mode(_job(location=loc))) is want, loc


def test_work_mode():
    assert work_mode(_job(location="Remote, US")) == "remote"
    assert work_mode(_job(location="NYC (Hybrid)")) == "hybrid"
    assert work_mode(_job(description="We expect staff in the office 25% of the time.")) == "hybrid"
    assert work_mode(_job(description="This role is on-site in Denver.")) == "onsite"
    assert work_mode(_job(remote=False)) == "onsite"
    assert work_mode(_job()) == "unknown"
    # The listing's own Location line beats the board's "Remote" (Himalayas)
    listed = "Location\n\nOn-site in Palo Alto, California, United States.\n"
    onsite = _job(location="Remote (United States)", remote=True, description=listed)
    assert work_mode(onsite) == "onsite" and not remote_us(onsite, "onsite")
    assert work_mode(_job(location="Remote (United States)", remote=True,
                          description="Location\n\nHybrid in New York, New York.")) == "hybrid"
    # Mid-sentence it's no Location line
    assert work_mode(_job(location="Remote, US", description="Not on-site in Denver.")) == "remote"
    assert work_mode(_job(location="San Francisco, Seattle, Chicago or Remote", description=(
        "Hybrid in-office locations include: San Francisco, Seattle. Remote work within the US"
        " is also possible."))) == "remote"


def test_role_kinds():
    def role(title):
        return next((p for p in classify(_job(title=title), MATCH).pros if p.startswith("role")),
                    None)

    assert role("Senior Policy Data Analyst") == "role: data / search / research"
    assert role("Intelligence Analyst") == "role: data / search / research"
    assert role("Human Resources Analyst") is None
    assert role("Community Engagement Manager, Data Centers") is None
    assert role("German Contract Linguist") == "role: language work"


def test_skills_case_rules():
    r = classify(_job(description="Kotlin and Kafka. Distributed Systems. The rest of it."), MATCH)
    assert "skills: Kotlin, Kafka, distributed systems" in r.pros


def test_language_requirements():
    r = classify(_job(title="Ukrainian Translation Reviewer"), MATCH)
    assert "requires Ukrainian; not one of yours" in r.cons
    r = classify(_job(title="Analyst", description="Must be fluent in Spanish."), MATCH)
    assert "uses your Spanish" in r.pros
    r = classify(_job(title="Analyst", description="Native Russian speaker preferred."), MATCH)
    assert "needs Russian; yours is intermediate" in r.cons
    r = classify(_job(description="Polish your skills; Turkish coffee provided."), MATCH)
    assert not any("requires" in c for c in r.cons)


def test_clearance_is_a_blocker_and_level_doesnt_count():
    r = classify(_job(description="Active TS/SCI clearance required."), MATCH)
    assert r.cons[0].startswith("requires clearance (TS/SCI")
    plain = classify(_job(title="Software Engineer"), MATCH).score
    assert classify(_job(title="Software Engineering Intern"), MATCH).score == plain
    assert classify(_job(title="Senior Software Engineer"), MATCH).score == plain
    ok = classify(_job(description="Security clearance: Not Required"), MATCH)
    assert not any("clearance" in c for c in ok.cons)
    for text in ("U.S. citizen with ability to obtain and maintain a U.S. Secret Security "
                 "Clearance. TS preferred.",
                 "Clearance Required: Ability to obtain and maintain a clearance.",
                 "Must hold a Secret Security Clearance"):
        assert any(c.startswith("requires clearance") for c in classify(_job(description=text),
                                                                         MATCH).cons), text
    for text in ("No clearance required.", "Clearance required: none", "Clearance Required: N/A"):
        assert not any("clearance" in c for c in classify(_job(description=text), MATCH).cons)


def test_remote_filter(tmp_path):
    db = DB(tmp_path / "t.db")
    db.upsert_listings([_listing(i) for i in range(1, 6)])
    a, b, c, d, e = sorted(db.jobs(), key=lambda j: j.id)
    db.save_score(a.id, classify(_job(location="Remote, US"), MATCH), "rules")
    db.save_score(b.id, classify(_job(location="Denver, CO"), MATCH), "rules")
    db.save_score(d.id, classify(_job(location="Remote (London)"), MATCH), "rules")
    db.save_score(e.id, classify(_job(location="Boulder, CO (Hybrid)"), MATCH), "rules")
    # c is unscored and not flagged remote; d is remote, London is on the list, but not US
    assert [j.id for j in db.jobs(remote="only")] == [a.id]
    # b (Denver) doesn't say how it works: Local, and Local or Remote, only with unspecified
    assert sorted(j.id for j in db.jobs(remote="home")) == [a.id, e.id]
    assert sorted(j.id for j in db.jobs(remote="home", unspecified=True)) == [a.id, b.id, e.id]
    assert sorted(j.id for j in db.jobs(remote="local")) == [e.id]
    assert sorted(j.id for j in db.jobs(remote="local", unspecified=True)) == [b.id, e.id]
    assert len(db.jobs()) == 5


def test_salary():
    from gnfj.classify import salary

    assert salary("Compensation: $177K – $285K • Offers Equity") == "$177K–$285K"
    assert salary("The range is $90,000 - $135,000 CAD per year.") == "CA$90K–CA$135K"
    assert salary("Pay: $40–$50/hour") == "$40–$50/hr"
    assert salary("Salary: 72553-112240 Per Year") == "$73K–$112K"
    assert salary("between $180,000 and $200,000. The actual") == "$180K–$200K"
    assert salary("We raised $781M; valuation $22B - multiples") == ""
    assert salary("contributes $100/month for expenses") == ""


def test_ago():
    from gnfj.text import ago

    now = datetime(2026, 11, 11, tzinfo=UTC)
    assert ago(datetime(2026, 11, 10, 0, 56, tzinfo=UTC), now) == "23h 4m ago"
    assert ago(datetime(2026, 11, 10, 23, 56, tzinfo=UTC), now) == "4m ago"
    assert ago(datetime(2026, 11, 11, 0, 5, tzinfo=UTC), now) == "0m ago"  # in the future
    assert ago(datetime(2026, 11, 8, tzinfo=UTC), now) == "3 days ago"
    assert ago(datetime(2026, 11, 3, tzinfo=UTC), now) == "1 week ago"
    assert ago(datetime(2026, 8, 1, tzinfo=UTC), now) == "3 months ago"
    assert ago(None) == ""


def test_source_filter(tmp_path):
    db = DB(tmp_path / "t.db")
    db.upsert_listings([Listing(source=s, external_id="1", company="c", title="t", url="u")
                        for s in ("ashby", "lever", "hn")])
    assert {j.source for j in db.jobs(source=["ashby", "hn"])} == {"ashby", "hn"}
    assert {j.source for j in db.jobs(source="lever")} == {"lever"}
    assert len(db.jobs(source=[])) == 3


def test_score_unscored_persists(tmp_path):
    db = DB(tmp_path / "t.db")
    db.upsert_listings([_listing(1), _listing(2, "Designer"), _listing(3)])
    db.save_preferences({"locations": "Denver", "skills": "Kotlin"}, "a@x")
    db.set_flag(db.jobs()[-1].id, "unwanted", True, "a@x")
    seen = []
    # every job, whatever its title, unwanted ones too: facts, then a@x's fits; progress
    assert score_unscored(db, progress=lambda job, r, done, total:
                          seen.append((done, total))) == 3
    assert seen == [(i, 6) for i in range(1, 7)]
    assert all(j.verdict for j in db.jobs(user="a@x", every=True))
    scored = next(j for j in db.jobs(user="a@x") if j.external_id == "1")
    assert scored.work_mode and scored.verdict and scored.pros
    assert db.jobs(user="b@x")[0].verdict is None  # no rules: facts, but no fit
    assert db.jobs(user="b@x")[0].work_mode
    assert score_unscored(db) == 0  # nothing left
    from gnfj.scoring import rescore_all
    assert rescore_all(db) == 3  # hidden ones too


def test_fetch_queues_for_the_pipeline(tmp_path, monkeypatch, capsys):
    db_file = tmp_path / "f.db"
    cfg = tmp_path / "c.toml"
    cfg.write_text(f'db_path = "{db_file}"\n[sources.hn]\n')
    DB(db_file).save_preferences({"locations": "Denver", "skills": "Python"})
    monkeypatch.setattr(sources, "fetch_all",
                        lambda *a, **kw: ([_listing(1), _listing(2, "Designer")], {}))
    monkeypatch.setattr("sys.argv", ["gnfj", "-c", str(cfg), "fetch"])
    main()
    out = re.sub(r"(?m)^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d ", "", capsys.readouterr().out)
    assert "2 listings, 2 queued for the worker" in out  # each line stamped (not a terminal)
    db = DB(db_file)
    assert db.queued() == 2 and db.count_jobs() == 0  # the pipeline saves them
    _drain(db)
    assert db.queued() == 0 and db.count_jobs() == 2


def test_cli_prints_message_not_traceback(tmp_path, monkeypatch):
    cfg = tmp_path / "c.toml"
    cfg.write_text(f'db_path = "{tmp_path / "t.db"}"\n')
    monkeypatch.setattr("sys.argv", ["gnfj", "-c", str(cfg), "score"])  # no preferences yet
    with pytest.raises(SystemExit) as exc:
        main()
    assert str(exc.value).startswith("gnfj: No scoring rules yet")


def test_find_ats_refs():
    html = """<a href="https://job-boards.greenhouse.io/acme/jobs/1">x</a>
      <script src="https://boards.greenhouse.io/embed/job_board/js?for=beta"></script>
      <a href="https://jobs.lever.co/gamma/abc">x</a> https://apply.workable.com/delta/j/X/
      https://eps.bamboohr.com/careers https://www.bamboohr.com
      https://rand.wd5.myworkdayjobs.com/en-US/External_Career_Site/job/foo"""
    assert find.ats_refs(html) == [
        ("greenhouse", "acme"), ("lever", "gamma"), ("workable", "delta"),
        ("bamboohr", "eps"), ("greenhouse", "beta"),
        ("workday", "https://rand.wd5.myworkdayjobs.com/External_Career_Site")]


def test_find_guesses():
    assert find.guesses("International Crisis Group") == [
        "internationalcrisisgroup", "international-crisis-group", "crisisgroup", "international",
        "icg", "internationalcrisisgroupinc", "internationalcrisisgrouphq"]
    assert find.guesses("Acme, Inc.")[:2] == ["acmeinc", "acme"]


CONFIG = """db_path = "gnfj.db"

[sources.greenhouse]
boards = ["anthropic", "stripe"]  # trailing comment

[sources.workday]
sites = [
  { url = "https://rand.wd5.myworkdayjobs.com/X", company = "RAND" },  # [brackets]
]

[sources.lever]
companies = []
"""


def test_find_add_entry_keeps_layout():
    out = find.add_entry(CONFIG, "greenhouse", "boards", "acme")
    assert 'boards = ["anthropic", "stripe", "acme"]  # trailing comment' in out
    out = find.add_entry(out, "workday", "sites", {"url": "https://a.wd1.myworkdayjobs.com/S",
                                                   "company": "A"})
    assert '  { url = "https://a.wd1.myworkdayjobs.com/S", company = "A" },\n]' in out
    out = find.add_entry(out, "lever", "companies", "beta")
    out = find.add_entry(out, "bamboohr", "slugs", {"slug": "eps", "company": "EPS"})
    src = tomllib.loads(out)["sources"]
    assert src["greenhouse"]["boards"] == ["anthropic", "stripe", "acme"]
    assert len(src["workday"]["sites"]) == 2
    assert src["lever"]["companies"] == ["beta"]
    assert src["bamboohr"]["slugs"] == [{"slug": "eps", "company": "EPS"}]
    assert "# [brackets]" in out and out.startswith('db_path = "gnfj.db"\n\n[sources.greenhouse]')


def test_find_add_to_config(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(CONFIG)
    board = find.Board("workable", "openfn", "OpenFn")
    find.add_to_config(path, board, "OpenFn")
    assert find.configured(tomllib.loads(path.read_text())["sources"], board)


class FakeClock:
    def __init__(self):
        self.t, self.slept = 0.0, []

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.slept.append(round(s, 2))
        self.t += s


def throttled(responses, **kw):
    clock = FakeClock()
    t = throttle.ThrottledTransport(sleep=clock.sleep, clock=clock, **kw)
    replies = iter(responses)
    t._inner = httpx.MockTransport(lambda req: next(replies))
    return httpx.Client(transport=t), clock


def test_throttle_spaces_requests_per_host():
    client, clock = throttled([httpx.Response(200)] * 4, default=1.0,
                              delays={"slow.test": 3.0})
    for url in ("http://a.test", "http://a.test", "http://slow.test", "http://slow.test"):
        client.get(url)
    assert clock.slept == [1.0, 3.0]  # first request to each host doesn't wait


def test_throttle_domain_covers_subdomains():
    client, clock = throttled([httpx.Response(200)] * 6, default=1.0,
                              delays={"wd.test": 0.25, "b.wd.test": 2.0})
    for url in ("http://a.wd.test", "http://a.wd.test", "http://c.wd.test",
                "http://c.wd.test", "http://b.wd.test", "http://b.wd.test"):
        client.get(url)
    assert clock.slept == [0.25, 0.25, 2.0]  # each subdomain spaced on its own


def test_throttle_retries_short_429_and_fails_fast_on_long():
    client, clock = throttled([httpx.Response(429, headers={"retry-after": "5"}),
                               httpx.Response(200)], default=0)
    assert client.get("http://a.test").status_code == 200
    assert clock.slept == [5.0]
    client, _ = throttled([httpx.Response(429, headers={"retry-after": "86351"})])
    with pytest.raises(throttle.RateLimited, match="blocked for 24h"):
        client.get("http://a.test")


def test_batches_save_as_they_come():
    now = [0.0]
    saved = []

    def save(batch):
        saved.append([li.external_id for li in batch])
        return len(batch)

    b = sources.Batches(save, size=3, seconds=10, clock=lambda: now[0])
    for i in range(4):  # 3: a full batch
        b.add(_listing(i))
    assert saved == [["0", "1", "2"]]
    now[0] = 11  # 10 seconds on: the next one goes at once
    b.add(_listing(4))
    assert saved[-1] == ["3", "4"]
    b.add(_listing(5))
    # finish: what's pending, and any listing not saved yet, never one twice
    assert b.finish([_listing(1), _listing(6)]) == 7
    assert saved[-1] == ["5", "6"]


def _drain(db, jobs=None):
    """The pipeline (gnfj worker's, or the dev web app's) until there's nothing left."""
    from gnfj.fetching import pipeline

    pipeline.Pipeline(db, jobs or db, say=lambda _: None).drain()


def test_fetched_jobs_go_through_the_pipeline_to_jobs(tmp_path, monkeypatch):
    """A round queues what it fetches (the worker's store), and nothing else; scoring,
    fitting (every regular user, not guests) and saving (the one writer to Jobs) follow."""
    from gnfj import config
    from gnfj.fetching import pipeline

    own, jobs = DB(tmp_path / "own.db"), DB(tmp_path / "jobs.db")
    jobs.save_user("me@x", "h")
    jobs.save_preferences({"locations": "Denver", "skills": "Python"}, "me@x")
    jobs.start_round_requests(["me@x"], 0)
    jobs.count_round(fetched=5, saved=5)  # an earlier round's, left open: reset
    own.queue_fetched([_listing(9)])  # queued before the round: counted in it
    jobs.add_guest("guest-a", "h", "Ada", 2_000_000_000)
    jobs.save_preferences({"locations": "Denver", "skills": "Go"}, "guest-a")

    def board(client, cfg):
        for i in range(3):
            yield _listing(i)

    monkeypatch.setitem(sources.REGISTRY, "board", board)
    monkeypatch.setattr(sources, "ThrottledTransport",
                        lambda *a: httpx.MockTransport(lambda req: httpx.Response(200)))
    done = pipeline.fetch_round(config.Config(sources={"board": {}}), own, jobs)
    assert (done.listings, done.queued) == (3, 3) and own.queued() == 4
    assert jobs.count_jobs() == 0 and jobs.score_requested("me@x")  # a request: Admin shows it
    assert jobs.round_progress("me@x")[:4] == (4, 0, 0, 0)  # fetched so far; none further yet
    assert jobs.round_progress("me@x").stage == "finishing"  # fetching done
    assert not jobs.score_requested("guest-a")  # guests aren't in a fetch
    assert jobs.round_progress("guest-a") is None
    p = pipeline.Pipeline(own, jobs, say=lambda _: None, clock=lambda: 0.0)  # stage by stage
    p.score()
    assert jobs.round_progress("me@x")[:4] == (4, 4, 0, 0)
    while p.fit():
        pass
    assert jobs.round_progress("me@x")[:4] == (4, 4, 4, 0)
    p.save(force=True)
    assert jobs.round_progress("me@x") == (4, 4, 4, 4, "finishing")
    _drain(own, jobs)
    assert own.queued() == 0 and jobs.count_jobs() == 4  # saved, off the queue
    assert all(j.work_mode and j.score is not None for j in jobs.jobs(user="me@x", every=True))
    assert all(j.score is None for j in jobs.jobs(user="guest-a", every=True))
    assert not jobs.score_requested("me@x")  # done
    # Known now (in Jobs): the next round skips them, and marks them still listed
    assert jobs.known(["t"])["t"].ids == {"0", "1", "2", "9"}
    # How long each stage took, in the worker's store: the 4 jobs scored, fitted for the
    # one regular user, and saved
    times = own.stage_times()
    assert {(t["stage"], t["source"]) for t in times} == {
        ("scoring", None), ("fitting", None), ("saving", "t")}
    for stage in ("scoring", "fitting", "saving"):
        assert sum(t["items"] for t in times if t["stage"] == stage) == 4
    assert all(t["seconds"] >= 0 and t["ended_at"] for t in times)


def test_fitting_counts_a_round_now_and_then_not_a_write_a_job(tmp_path):
    """The fitted count goes to the app's database every COUNT_EVERY seconds, or when
    fitting has nothing to do: not once a job, each a round trip."""
    from gnfj.fetching import pipeline

    db = DB(tmp_path / "t.db")
    db.save_user("me@x", "h")
    db.save_preferences({"locations": "Denver", "skills": "Python"}, "me@x")
    db.start_round_requests(["me@x"], 0)
    db.queue_fetched([_listing(i) for i in range(6)])
    now = [0.0]
    p = pipeline.Pipeline(db, db, say=lambda _: None, clock=lambda: now[0])
    writes = []
    db.count_round = lambda **k: writes.append(k)
    p.score()
    writes.clear()
    for _ in range(3):
        assert p.fit()
    assert writes == []  # busy, and not COUNT_EVERY yet
    now[0] = pipeline.COUNT_EVERY
    p.fit()
    assert writes == [{"fit": 4}]
    while p.fit():
        pass
    assert writes == [{"fit": 4}, {"fit": 2}]  # the rest, once idle


def test_marking_seen_by_url_uses_an_index(tmp_path):
    db = DB(tmp_path / "t.db")
    plan = " ".join(r[-1] for r in db._exec(
        "EXPLAIN QUERY PLAN UPDATE jobs SET last_seen = ? WHERE source = ? AND url = ? "
        "AND last_seen < ?", ("x", "workday", "u", "x")).fetchall())
    assert "jobs_url" in plan, plan


def test_fetch_all_saves_in_batches(monkeypatch):
    def slow(client, cfg):
        yield Listing("slow", "1", "Co", "Dev", "u")
        raise ValueError("late failure")  # what came before is saved anyway

    monkeypatch.setitem(sources.REGISTRY, "slow", slow)
    monkeypatch.setattr(sources, "ThrottledTransport",
                        lambda *a: httpx.MockTransport(lambda req: httpx.Response(200)))
    saved = []
    b = sources.Batches(lambda batch: saved.extend(batch) or len(batch), size=1)
    listings, errors = sources.fetch_all({"slow": {}}, batches=b)
    assert [li.external_id for li in saved] == ["1"]
    assert errors["slow"].startswith("ValueError: late failure (at test_core.py:")
    assert errors["slow"].endswith("; kept the 1 listings before it")
    assert [li.external_id for li in listings] == ["1"] and b.finish(listings) == 1


def test_status_line_reports_failures_in_full(capsys):
    from gnfj.cli import StatusLine

    line = StatusLine(2)
    line.finished("hn", 12, None)
    line.finished("eightfold", 3, "HTTPStatusError: 500 for https://x/api (at eightfold.py:44)")
    out, err = capsys.readouterr()
    assert "hn 12" in out
    assert "eightfold FAILED: HTTPStatusError: 500 for https://x/api (at eightfold.py:44)" in err


def test_fetch_all_progress(monkeypatch):
    from gnfj.fetching import progress

    def fake(client, cfg):
        progress.expect(2)
        client.get("http://a.test")
        client.get("http://a.test")
        yield Listing("fake", "1", "Co", "Dev", "http://a.test/1")

    def broken(client, cfg):
        raise ValueError("nope")
        yield

    class Rec(progress.Tracker):
        def __init__(self, total):
            super().__init__(total)
            self.events, self.texts = [], []

        def finished(self, source, count, error):
            self.events.append((source, count, error))

        def show(self):
            self.texts.append(self.running_text())

    monkeypatch.setitem(sources.REGISTRY, "fake", fake)
    monkeypatch.setitem(sources.REGISTRY, "broken", broken)
    monkeypatch.setattr(sources, "ThrottledTransport",
                        lambda *a: httpx.MockTransport(lambda req: httpx.Response(200)))
    rec = Rec(3)
    runs = {}
    listings, errors = sources.fetch_all({"fake": {}, "broken": {}, "nosuch": {}},
                                         progress=rec, runs=runs)
    assert {n: (r.jobs, r.error) for n, r in runs.items()} == {
        "fake": (1, None), "broken": (0, errors["broken"])}  # nosuch never ran
    assert all(r.started_at <= r.finished_at for r in runs.values())
    assert [li.external_id for li in listings] == ["1"]
    assert errors["nosuch"] == "unknown source"
    assert errors["broken"].startswith("ValueError: nope (at test_core.py:")  # where, in full
    assert sorted(rec.events) == [("broken", 0, errors["broken"]), ("fake", 1, None)]
    assert (rec.requests, rec.listings, rec.finished_count) == (2, 1, 2)
    assert any("fake 50%" in t for t in rec.texts)
    assert any(t == "fake 100%" for t in rec.texts)  # its 1 listing is all of them: no (1)
    assert progress.current.get() is None


def test_tracker_running_text():
    from gnfj.fetching.progress import Tracker

    t = Tracker(3)
    t.start("a")
    t.start("b")
    t.expect("a", 4)
    t.tick("a")
    assert t.running_text() == "a 25%, b"
    t.expect("a", 4)  # more found, e.g. a request per job once the list is read
    t.tick("a")
    assert t.running_text() == "a 25%, b"
    t.expect("a", -2)  # pages that won't be needed
    for _ in range(5):  # one retry past the expected 6
        t.tick("a")
    assert t.running_text() == "a 100%, b"
    t.note("b", "3 new, 1 catch-up")
    t.listed("b")
    t.listed("a")
    assert t.running_text() == "a 100% (1), b (1; 3 new, 1 catch-up)"
    t.done("b", 1, None)
    assert t.notes["b"] == "3 new, 1 catch-up"  # kept for the line saying it's done


def test_status_line(capsys):
    from gnfj.cli import CLEAR, StatusLine

    s = StatusLine(2)
    s.start("a")
    s.tick("a")
    s.done("a", 7, None)
    assert capsys.readouterr().out.split(CLEAR)[1:] == [
        "[0/2] 0 requests, 0 listings: a", "[0/2] 1 requests, 0 listings: a", "a 7\n", ""]


def test_web_fetch_progress():
    from gnfj.web import app as web

    p = web.FetchProgress(2)
    p.start("a")
    p.start("b")
    p.expect("b", 4)
    p.tick("b")
    for _ in range(5):
        p.listed("a")
    p.listed("b")  # counted as it comes, before b is done
    p.done("a", 5, None)
    assert web._status == {"busy": True, "message": "Fetching: 1 of 2 sources done, "
                           "1 requests, 6 listings so far. Running: b 25% (1)"}


def test_throttle_cancel_fails_pending_requests():
    t = throttle.ThrottledTransport(default=60)
    t._inner = httpx.MockTransport(lambda req: httpx.Response(200))
    client = httpx.Client(transport=t)
    client.get("http://a.test")
    threading.Timer(0.05, t.cancel).start()
    with pytest.raises(throttle.Cancelled):
        client.get("http://a.test")  # would wait 60s for its turn


def test_dev_reload_only_under_reload(monkeypatch):

    from gnfj import config
    from gnfj.web import app as web

    client = _signed_in(web)
    monkeypatch.delenv(config.LIVE_RELOAD_ENV, raising=False)
    assert client.get("/api/dev/reload").status_code == 404
    monkeypatch.setenv(config.LIVE_RELOAD_ENV, "1")
    assert client.get("/api/dev/reload").json()["token"].startswith(web.BOOT + ":")


def test_index_fills_filters_from_url(tmp_path, monkeypatch):

    from gnfj.web import app as web

    monkeypatch.setattr(web, "db", DB(tmp_path / "t.db"))
    web.db.upsert_listings([Listing("workday", "rand:R1", "RAND", "Analyst", "u"),
                            Listing("workday", "bah:R2", "BAH", "Analyst", "u"),
                            Listing("hn", "1", "Acme", "Engineer", "u")])
    page = _signed_in(web).get(
        "/", params={"q": "analyst", "source": ["workday:rand", "hn"], "age": "7",
                     "pay": "hourly", "pay_min": "50"}).text
    assert 'value="analyst"' in page
    assert 'value="workday:rand" checked' in page and 'value="workday:bah">' in page
    assert 'value="hn" checked' in page
    assert '<option value="7" selected>' in page
    assert 'value="hourly" checked' in page and 'value="50"' in page


def test_job_detail_page_or_panel(tmp_path, monkeypatch):

    from gnfj.web import app as web

    monkeypatch.setattr(web, "db", DB(tmp_path / "t.db"))
    web.db.upsert_listings([Listing("hn", "1", "Acme", "Engineer", "u")])
    client = _signed_in(web)
    page = client.get("/jobs/1").text
    panel = client.get("/jobs/1", headers={"HX-Request": "true"}).text
    assert "<html" in page and "<h2>Engineer</h2>" in page
    assert "<html" not in panel and "<h2>Engineer</h2>" in panel


def test_about_page():

    from gnfj.web import app as web

    page = _signed_in(web).get("/about").text
    tabs = [page.index(f'href="#{t}"') for t in ("gnfj", "ranking", "license")]
    assert tabs == sorted(tabs)
    assert "About your profile" not in page  # on Preferences now
    assert "Job search for sovereign folk" in page
    assert 'id="panel-license" class="license" hidden' in page and "MIT License" in page
    assert "How jobs are ranked" in page and 'href="/about" data-keep-filters aria-current' in page
    page = _signed_in(web).get("/about?q=x&pay=hourly").text  # filters from the jobs page
    assert 'href="/?q=x&amp;pay=hourly" data-keep-filters' in page


def test_parse_match():
    from gnfj.userprefs import parse_match

    m = parse_match({"locations": "# Front Range\nDenver\n\n Boulder ", "skills": "REST",
                     "languages": "Spanish: Fluent\n# notes\nGerman: intermediate"})
    assert m.locations == ["Denver", "Boulder"] and m.skills == ["REST"] and m.home == []
    assert m.languages == {"Spanish": "fluent", "German": "intermediate"}
    with pytest.raises(ValueError, match="Spanish: fluent"):
        parse_match({"languages": "Spanish"})


def test_preferences_page(tmp_path, monkeypatch):

    from gnfj.web import app as web

    monkeypatch.setattr(web, "db", DB(tmp_path / "t.db"))
    client = _signed_in(web)
    form = {"home": "# CO\nDenver", "skills": "Python\nKotlin", "languages": "Spanish: fluent"}
    assert "Saved" in client.post("/preferences", data=form).text
    mine = web.db.match(user=U)
    assert mine.skills == ["Python", "Kotlin"] and mine.home == ["Denver"]
    page = client.get("/preferences").text
    assert "# CO\nDenver</textarea>" in page
    assert page.index('href="#profile"') < page.index('href="#about-profile"')
    assert 'id="panel-about-profile" class="about" hidden' in page
    bad = client.post("/preferences", data={"languages": "Spanish"}).text
    assert "Spanish: fluent" in bad and web.db.match(user=U).skills == ["Python", "Kotlin"]


def test_admin_page_has_fetch_and_score():

    from gnfj.web import app as web

    client = _signed_in(web)
    admin = client.get("/admin").text
    assert 'hx-post="/fetch"' in admin and 'hx-post="/score"' in admin
    assert 'hx-post="/fetch"' not in client.get("/about").text  # not in the top bar
    assert "Copyright © 2026 Carlton Schuyler" in admin  # on About and Admin
    assert "Copyright" not in client.get("/sources").text


def test_sources_page(tmp_path, monkeypatch):

    from gnfj.web import app as web

    monkeypatch.setattr(web, "db", DB(tmp_path / "t.db"))
    monkeypatch.setattr(web.cfg, "sources", {"workday": {}, "lever": {}})
    web.db.upsert_listings([Listing("workday", "rand:R1", "RAND", "T", "u"),
                            Listing("workday", "bah:R2", "Booz Allen", "T", "u"),
                            Listing("elempleo", "9", "Acme", "T", "u")])
    page = _signed_in(web).get("/sources").text
    assert "2 boards" in page and "Booz Allen, RAND" in page
    assert "elempleo" in page and "imported" in page and "no jobs yet" in page  # lever
    assert "https://www.linkedin.com/jobs/" in page
    assert "linkedin" not in _signed_in(web).get("/about").text  # no menu in the top bar
    assert "Monthly limits" not in page


def test_sources_page_shows_monthly_limits(tmp_path, monkeypatch):
    from gnfj.web import app as web

    monkeypatch.setattr(web, "db", DB(tmp_path / "t.db"))
    monkeypatch.setattr(web.cfg, "sources", {"adzuna": {"monthly_requests": 5000}, "hn": {}})
    web.db.add_requests({"adzuna": 1234, "hn": 9})
    page = _signed_in(web).get("/sources").text
    assert "adzuna: 1,234 of 5,000 this month" in page and "hn: 9" not in page


def test_howto_import_and_script():

    from gnfj.web import app as web

    client = _signed_in(web)
    assert 'href="/userscripts/gnfj-import.user.js"' in client.get("/howto/import").text
    from fastapi.testclient import TestClient

    script = TestClient(web.app).get("/userscripts/gnfj-import.user.js")  # signed out: public
    assert script.status_code == 200 and script.text.startswith("// ==UserScript==")
    assert 'const DEFAULT_GNFJ = "http://testserver";' in script.text  # this server


def test_job_list_pages():
    from gnfj.web import app as web

    web.db.upsert_listings([_listing(i) for i in range(150)])
    client = _signed_in(web)

    def rows(page=""):
        html = client.get("/jobs", params={"page": page}).text
        return html.count('hx-target="#drawer-body"'), html

    n, html = rows()
    assert n == 100 and "1–100 of 150" in html and 'data-page="0" disabled' in html
    n, html = rows("2")
    assert n == 50 and "101–150 of 150" in html and 'data-page="3" disabled' in html
    assert rows("9")[0] == 50  # past the end: the last page
    assert 'name="page" value=""' in client.get("/").text
    assert 'name="page" value="2"' in client.get("/?page=2").text


def test_not_interested_from_the_list():
    from gnfj.web import app as web

    web.db.upsert_listings([_listing(1), _listing(2)])
    one, two = sorted(web.db.jobs(user=U), key=lambda j: j.id)
    client = _signed_in(web)
    rows = client.get("/jobs").text
    assert f'hx-post="/jobs/{one.id}/flag" hx-vals=\'{{"flag": "unwanted", "on": "1"}}\'' in rows
    assert '"flag": "ignored"' not in rows  # one button, not two
    client.post(f"/jobs/{one.id}/flag", data={"flag": "unwanted", "on": "1"})  # what it sends
    assert [j.id for j in web.db.jobs(user=U)] == [two.id]
    assert [j.id for j in web.db.jobs(user=U, include=["other", "unwanted"])] == [one.id, two.id]
    panel = client.get(f"/jobs/{one.id}").text
    assert 'aria-pressed="true"' in panel and "Not interested</button>" in panel  # turns it off
    client.post(f"/jobs/{one.id}/flag", data={"flag": "unwanted", "on": ""})
    assert len(web.db.jobs(user=U)) == 2


def test_the_list_shows_the_kinds_of_job_included():
    from gnfj.web import app as web

    web.db.upsert_listings([_listing(i) for i in range(1, 6)])
    new, applied, unwanted, saved, saved_unwanted = sorted(web.db.jobs(user=U),
                                                           key=lambda j: j.id)
    web.db.set_flag(applied.id, "applied", True, U)
    web.db.set_flag(unwanted.id, "unwanted", True, U)
    web.db.set_flag(saved.id, "saved", True, U)
    web.db.set_flag(saved_unwanted.id, "saved", True, U)
    web.db.set_flag(saved_unwanted.id, "unwanted", True, U)
    client = _signed_in(web)

    def listed(**params):
        html = client.get("/jobs", params=params).text
        return sorted(int(i) for i in re.findall(r'data-job="(\d+)"', html))

    # Other and saved jobs by default; a job shows if any of its kinds is included
    assert listed() == [new.id, saved.id, saved_unwanted.id]
    assert listed(include="other") == [new.id]
    assert listed(include="saved") == [saved.id, saved_unwanted.id]
    assert listed(include="applied") == [applied.id]
    assert listed(include="unwanted") == [unwanted.id, saved_unwanted.id]
    assert listed(include=["other", "applied"]) == [new.id, applied.id]
    assert listed(include="bogus") == [new.id, saved.id, saved_unwanted.id]  # the default
    # The filters before include, in links and saved defaults, as the kinds they meant
    assert listed(show="applied") == [new.id, applied.id, saved.id, saved_unwanted.id]
    assert listed(show="ignored") == listed(show="unwanted")  # merged into it: old links
    assert listed(saved="1") == [saved.id, saved_unwanted.id]
    assert listed(hide_saved="1", show="applied") == [new.id, applied.id]
    assert listed(status="applied") == listed(show="applied")
    page = client.get("/?status=applied").text
    assert 'name="include" value="applied" checked' in page and 'name="status"' not in page
    page = client.get("/?saved=1").text
    assert ('name="include" value="saved" checked' in page
            and 'name="include" value="other" checked' not in page)
    assert "<summary>Other jobs, Saved</summary>" in client.get("/").text
    # The Status column: the flags set
    assert ">saved, not interested</td>" in client.get(
        "/jobs", params={"include": "unwanted", "cols": ["score", "status"]}).text


def test_flags_from_the_old_status(tmp_path):
    path = tmp_path / "t.db"
    db = DB(path)
    db.upsert_listings([_listing(i) for i in range(1, 5)])
    ids = sorted(j.id for j in db.jobs())
    # A database from before the flags: a status each
    for c in ("saved", "applied", "unwanted", "ignored"):
        db.conn.execute(f"ALTER TABLE job_statuses DROP COLUMN {c}")
    for i, status in zip(ids, ("new", "saved", "applied", "hidden"), strict=True):
        db.conn.execute("INSERT INTO job_statuses (email, job_id, status) VALUES (?, ?, ?)",
                        (U, i, status))
    db.conn.execute("DELETE FROM sync_state WHERE name = 'flags_in_my_jobs'")  # from before
    db.conn.commit()
    db = DB(path)
    assert [db.job(i, U).flags for i in ids] == [[], ["saved"], ["applied"],
                                                 ["unwanted"]]  # sent: not saved too
    db.set_flag(ids[0], "unwanted", True, U)
    assert DB(path).job(ids[0], U).flags == ["unwanted"]  # set from the status only once


def test_ignored_becomes_unwanted(tmp_path):
    """Ignored, retired: ignored jobs are unwanted (not interested) once the database opens,
    and unwanted turned off stays off."""
    path = tmp_path / "t.db"
    db = DB(path)
    db.upsert_listings([_listing(1), _listing(2)])
    one, two = sorted(j.id for j in db.jobs())
    db.conn.execute("INSERT INTO job_statuses (email, job_id, status, ignored) "
                    "VALUES (?, ?, 'new', 1)", (U, one))
    db.set_flag(two, "saved", True, U)
    db.conn.commit()
    db = DB(path)
    assert [db.job(one, U).flags, db.job(two, U).flags] == [["unwanted"], ["saved"]]
    db.set_flag(one, "unwanted", False, U)
    assert DB(path).job(one, U).flags == []


def test_save_from_the_list():
    from gnfj.web import app as web

    web.db.upsert_listings([_listing(1)])
    job = web.db.jobs(user=U)[0]
    client = _signed_in(web)
    assert 'aria-label="Save this job"' in client.get("/jobs").text
    # what the icon sends; the response replaces it
    saved = client.post(f"/jobs/{job.id}/flag",
                        data={"flag": "saved", "on": "1", "view": "save"}).text
    assert web.db.job(job.id, user=U).saved
    assert client.get("/jobs", params={"include": "saved"}).text.count("data-job=") == 1
    assert "data-job=" not in client.get("/jobs", params={"include": "other"}).text
    assert 'aria-label="Unsave this job"' in saved and '"flag": "saved", "on": ""' in saved
    assert "job-flags" not in saved  # the toggle alone, not the job panel's flags
    client.post(f"/jobs/{job.id}/flag",  # its posting goes with it (files: asked)
                data={"flag": "saved", "on": "", "view": "save", "files": "true"})
    assert web.db.job(job.id, user=U).flags == []
    web.db.set_flag(job.id, "applied", True, user=U)
    rows = client.get("/jobs", params={"include": "applied"}).text
    assert 'title="Application sent"' in rows  # applied: still its toggle, a paper airplane
    assert f'id="save-row-{job.id}"' in rows  # its slot, for updates


def test_save_from_the_panel():
    from gnfj.web import app as web

    web.db.upsert_listings([_listing(1)])
    job = web.db.jobs(user=U)[0]
    client = _signed_in(web)
    panel = client.get(f"/jobs/{job.id}", headers={"hx-request": "true"}).text
    assert f'<div class="job-top"><span id="save-panel-{job.id}"' in panel
    assert 'aria-label="Save this job"' in panel
    assert f'<span class="job-id muted small">Job {job.id}</span>' in panel
    assert "job-id" not in client.get(f"/jobs/{job.id}").text  # the job's own page: no
    # From the panel with the job's row shown: both toggles, and the panel's flags
    sent = client.post(f"/jobs/{job.id}/flag", data={
        "flag": "saved", "on": "1", "view": "save", "where": "panel", "other": "true"}).text
    assert web.db.job(job.id, user=U).saved
    assert sent.count('class="save saved"') == 2  # both toggles (the stages' ✓ besides)
    assert f'<span id="save-row-{job.id}" class="save-slot" hx-swap-oob="true">' in sent
    assert '<div id="status" hx-swap-oob="true">' in sent and "job-flags" in sent
    # From a row with no panel showing the job: that toggle alone
    sent = client.post(f"/jobs/{job.id}/flag", data={
        "flag": "saved", "on": "", "view": "save", "where": "row", "other": "false",
        "files": "true"}).text
    assert "hx-swap-oob" not in sent and sent.count("Save this job") == 2  # title and label
    # A flag changed in the panel: its toggle follows
    client.post(f"/jobs/{job.id}/flag", data={"flag": "saved", "on": "1"})
    after = client.post(f"/jobs/{job.id}/flag", data={"flag": "applied", "on": "1"}).text
    assert f'<span id="save-panel-{job.id}" class="save-slot" hx-swap-oob="true">' in after
    assert "Unsave this job" in after and web.db.job(job.id, U).flags == ["applied"]


def test_feedback():
    from gnfj.web import app as web

    client = _signed_in(web)
    page = client.get("/").text
    assert 'hx-post="/feedback"' in page and 'name="page" value="/"' in page
    assert 'href="/feedback"' in page  # the account menu's Feedback
    sent = client.post("/feedback", data={"message": " Filters are great\n", "page": "/?q=x"}).text
    assert "Sent. Thanks!" in sent and "<textarea" in sent  # a fresh box
    empty = client.post("/feedback", data={"message": "  ", "page": "/"}).text
    assert "Type a message first." in empty
    client.post("/feedback", data={"message": "100% broken_ here", "page": "/admin"})
    [newest, first] = web.db.feedback()
    assert newest["message"] == "100% broken_ here" and first["message"] == "Filters are great"
    assert first["page"] == "/?q=x" and first["email"] == newest["email"] != ""
    listed = client.get("/feedback").text
    assert "Filters are great" in listed and "100% broken_ here" in listed
    found = client.get("/feedback", params={"q": "FILTERS"}).text
    assert "Filters are great" in found and "broken" not in found
    assert [f["message"] for f in web.db.feedback("0% b")] == ["100% broken_ here"]  # literal %
    assert web.db.feedback("x_h") == []  # literal _
    assert "Nothing matches." in client.get("/feedback", params={"q": "nope"}).text


def test_key_terms():
    from gnfj.classify import key_terms

    text = ("Senior Kotlin engineer in Boulder, remote OK. Kafka and rest APIs; REST too. "
            "Spanish speakers welcome; Spanish a plus. TS/SCI clearance. Polish your <code>.")
    got = [(text[s:e], kind) for s, e, kind in key_terms(text, MATCH)]
    assert got == [("Kotlin", "skill"), ("Boulder", "place"), ("remote", "work mode"),
                   ("Kafka", "skill"), ("REST", "skill"), ("Spanish", "language"),
                   ("Spanish", "language"), ("TS/SCI", "clearance")]
    # "rest", "Polish": ordinary words here


def test_key_terms_overlapping_terms_as_each_on_its_own():
    """One pattern for all of a kind's terms marks what a pattern for each term did: the
    longest at a start, and a term inside another of its kind when another kind's term
    covers that one's start."""
    from dataclasses import replace

    from gnfj.classify import key_terms

    m = replace(MATCH, skills=["distributed systems", "systems", "Systems Design", "Go",
                               "design reviews"],
                locations=["New York", "York"])
    text = ("Distributed systems; Systems Design reviews. Go, go. New York, York. "
            "Gone to New York City.")
    got = [(text[s:e], kind) for s, e, kind in key_terms(text, m)]
    assert got == [("Distributed systems", "skill"), ("Systems Design", "skill"),
                   ("Go", "skill"), ("New York", "place"), ("York", "place"),
                   ("New York", "place")], got
    # a skill starting inside a place, after a skill the place covers
    m = replace(MATCH, skills=["york design", "design reviews"], locations=["New York"])
    text = "New York design reviews"
    got = [(text[s:e], kind) for s, e, kind in key_terms(text, m)]
    assert got == [("New York", "place"), ("design reviews", "skill")], got


def test_job_panel_highlights_key_terms():
    from gnfj.web import app as web

    web.db.save_preferences({**web.db.preferences(), "skills": "Kotlin", "locations": "Denver"},
            user=U)
    listing = _listing(1)
    listing.description = "Kotlin <b> in Denver & more"
    web.db.upsert_listings([listing])
    job = web.db.jobs(user=U)[0]
    panel = _signed_in(web).get(f"/jobs/{job.id}", headers={"hx-request": "true"}).text
    assert ('<mark class="kt-skill" title="skill">Kotlin</mark> &lt;b&gt; in '
            '<mark class="kt-place" title="place">Denver</mark> &amp; more') in panel
    assert 'class="copy-desc"' in panel
    assert 'class="copy-desc"' not in _signed_in(web).get(f"/jobs/{job.id}").text  # own page


def test_resumes():
    from gnfj.web import app as web

    client = _signed_in(web)
    assert 'href="/resumes"' in client.get("/").text  # the account menu's Resumes
    assert "No resumes yet." in client.get("/resumes").text
    pdf = b"%PDF-1.4 first"
    sent = client.post("/resumes", data={"title": " For Life360 "},
                       files={"file": ("cv one.pdf", pdf, "application/pdf")})
    assert sent.status_code == 200 and sent.url.path == "/resumes"  # after the redirect
    client.post("/resumes", files={"file": ("plain.docx", b"docx", "application/x-docx")})
    [newest, first] = web.db.resumes("u@example.com")
    assert (first["title"], first["filename"], newest["title"]) == ("For Life360", "cv one.pdf", "")
    page = client.get("/resumes").text
    assert ">For Life360</a>" in page and ">plain.docx</a>" in page and "uploaded " in page
    got = client.get(f"/resumes/{first['id']}")
    assert got.content == pdf and got.headers["content-type"] == "application/pdf"
    assert got.headers["content-disposition"] == "inline; filename*=UTF-8''cv%20one.pdf"
    # Replace: a new file, same title, new time
    client.post(f"/resumes/{first['id']}/replace",
                files={"file": ("cv two.pdf", b"%PDF-1.4 second", "application/pdf")})
    assert client.get(f"/resumes/{first['id']}").content == b"%PDF-1.4 second"
    again = next(r for r in web.db.resumes("u@example.com") if r["id"] == first["id"])
    assert again["title"] == "For Life360" and again["filename"] == "cv two.pdf"
    assert again["uploaded_at"] >= first["uploaded_at"]
    # Only the user's own
    assert web.db.resumes("other@example.com") == []
    assert web.db.resume_file("other@example.com", first["id"]) is None
    # Refused: wrong kind, too big, none
    bad = client.post("/resumes", files={"file": ("x.exe", b"MZ", "application/octet-stream")})
    assert bad.status_code == 400 and "x.exe isn&#39;t a resume file" in bad.text
    big = client.post("/resumes", files={"file": ("big.pdf", b"x" * (web.RESUME_MAX_BYTES + 1))})
    assert big.status_code == 400 and "over 10 MB" in big.text
    assert len(web.db.resumes("u@example.com")) == 2
    client.post(f"/resumes/{newest['id']}/delete")
    assert [r["id"] for r in web.db.resumes("u@example.com")] == [first["id"]]
    assert client.post(f"/resumes/{newest['id']}/delete").status_code == 404


def _app_folder(tmp_path, name="Acme", files=None):
    folder = tmp_path / name
    folder.mkdir()
    for fname, text in (files or {f"{name} Job Posting": "posting\n",
                                   f"Cover Letter {name}.md": "Hello,\n"}).items():
        (folder / fname).write_text(text)
    return folder


def _cli_save(folder, cfg, came_from=None, user=None):
    import argparse

    from gnfj import cli

    cli._save_application(argparse.Namespace(folder=folder, user=user, came_from=came_from), cfg)


def _acme_job(web, i=7, company="Acme"):
    listing = _listing(i)
    listing.company, listing.url = company, f"https://example.com/jobs/{i}"
    web.db.upsert_listings([listing])
    return next(j for j in web.db.jobs(every=True) if j.external_id == str(i))


def test_save_and_send_an_application(tmp_path, capsys):
    from gnfj import config
    from gnfj.web import app as web

    folder = _app_folder(tmp_path, "Life360", {"Life360 Job Posting": "Senior Engineer\n",
                                                "Cover Letter Life360.md": "Hello,\n"})
    (folder / "Resume Life360.pdf").write_bytes(b"%PDF-1.4 r")
    (folder / ".DS_Store").write_bytes(b"x")  # hidden: left out
    cfg = config.Config(db_path=tmp_path / "web.db")

    with pytest.raises(UserError, match="add a user first"):
        _cli_save(folder, cfg)
    client = _signed_in(web)  # the only user
    _cli_save(folder, cfg)
    assert "saved Life360 version 1 for u@example.com (3 files)" in capsys.readouterr().out
    (folder / "Cover Letter Life360.md").write_text("Hello again,\n")
    _cli_save(folder, cfg)
    assert "saved Life360 version 2" in capsys.readouterr().out

    [app] = web.db.applications("u@example.com")
    v2, v1 = app["versions"]
    assert (v2["number"], v1["number"]) == (2, 1)
    assert v2["files"] == ["Cover Letter Life360.md", "Life360 Job Posting", "Resume Life360.pdf"]
    assert app["sent_at"] is None and web.db.applications("other@example.com") == []

    def file(v, name):
        return client.get(f"/applications/versions/{v['id']}/files/{name}")

    assert file(v2, "Cover%20Letter%20Life360.md").text == "Hello again,\n"
    assert file(v1, "Cover%20Letter%20Life360.md").text == "Hello,\n"  # kept
    assert file(v2, "Cover%20Letter%20Life360.md").headers["content-type"] \
        == "text/plain; charset=utf-8"
    pdf = file(v2, "Resume%20Life360.pdf")
    assert pdf.content == b"%PDF-1.4 r" and pdf.headers["content-type"] == "application/pdf"
    page = client.get("/applications").text
    assert "<strong>Life360</strong>" in page and "Version 2" in page and "Earlier versions" in page
    assert f'action="/applications/{app["id"]}/sent"' in page

    client.post(f"/applications/{app['id']}/sent")  # Application sent
    [app] = web.db.applications("u@example.com")
    assert app["sent_at"] is not None
    page = client.get("/applications").text
    assert "Application sent " in page and f'/applications/{app["id"]}/sent"' not in page
    assert f'/applications/{app["id"]}/unsent"' in page
    _cli_save(folder, cfg)  # sent: a version after sending; the one sent stays
    versions = web.db.applications("u@example.com")[0]["versions"]
    assert [(v["number"], v["sent"]) for v in versions] == [
        (3, "after sending"), (2, "as sent"), (1, "")]
    assert "Version 3 (after sending)" in client.get("/applications").text
    assert client.post("/applications/999/sent").status_code == 404

    web.db.save_user("v@example.com", "x")
    with pytest.raises(UserError, match="--user"):
        _cli_save(folder, cfg)


def test_application_provenance(tmp_path, capsys):
    from gnfj import config
    from gnfj.web import app as web

    folder = _app_folder(tmp_path)
    cfg = config.Config(db_path=tmp_path / "web.db")
    client = _signed_in(web)
    job = _acme_job(web)

    def save(came_from=None):
        _cli_save(folder, cfg, came_from)
        return capsys.readouterr().out, web.db.applications("u@example.com")[0]

    out, app = save(str(job.id))  # by id
    assert "from job t:7" in out and (app["job_id"], app["url"]) == (job.id, None)
    assert web.db.job(job.id, U).saved  # saving its application saved the job
    page = client.get("/applications").text  # under Saved, without saying so again
    assert f'<a href="/jobs/{job.id}">Backend Engineer</a>' in page and "(saved)" not in page
    out, app = save()  # left out: kept
    assert app["job_id"] == job.id
    out, app = save("https://example.com/jobs/7")  # a URL of a job here: that job
    assert app["job_id"] == job.id
    out, app = save("https://elsewhere.example/123")  # external
    assert app["job_id"] is None and app["url"] == "https://elsewhere.example/123"
    assert 'href="https://elsewhere.example/123"' in client.get("/applications").text
    with pytest.raises(UserError, match="no job 999"):
        save("999")


def test_save_application_in_the_app():
    from gnfj.web import app as web

    client = _signed_in(web)
    job = _acme_job(web)
    panel = client.get(f"/jobs/{job.id}", headers={"hx-request": "true"}).text
    assert "Save to My Jobs" not in panel  # the save icon does it
    assert f'hx-target="#save-panel-{job.id}"' in panel
    page = client.get("/applications").text
    assert "<h2>My Jobs</h2>" in page and 'href="/applications"' in page  # and the nav bar's

    def send(name, came_from, files):
        return client.post("/applications", data={"name": name, "came_from": came_from},
                           files=[("files", f) for f in files])

    letter = ("Cover Letter Acme.md", b"Hello Acme,\n", "application/octet-stream")
    posting = ("Acme Job Posting", b"posting\n", "application/octet-stream")
    sent = send("", str(job.id), [letter, posting])  # no name: the job's Company - Role
    assert sent.status_code == 200 and sent.url.path == "/applications"  # after the redirect
    [app] = web.db.applications("u@example.com")
    assert (app["name"], app["job_id"]) == ("Acme - Backend Engineer", job.id)
    assert app["versions"][0]["files"] == ["Acme Job Posting", "Cover Letter Acme.md"]
    send("Acme - Backend Engineer", "", [("Resume.pdf", b"%PDF-1.4", "application/pdf")])
    [app] = web.db.applications("u@example.com")
    assert [v["files"] for v in app["versions"]] == [
        ["Resume.pdf"], ["Acme Job Posting", "Cover Letter Acme.md"]]
    assert app["job_id"] == job.id  # where from kept

    bad = send("", "", [letter])
    assert bad.status_code == 400 and "Give the application a name" in bad.text
    bad = send("Acme", "", [])
    assert bad.status_code == 400 and "Choose its folder or files first." in bad.text
    bad = send("Acme", "999", [letter])
    assert bad.status_code == 400 and "no job 999" in bad.text and 'value="999"' in bad.text
    web.db.mark_sent("u@example.com", app["id"])
    after = send(app["name"], "", [letter])  # sent: saved as a version after sending
    assert after.status_code == 200
    assert web.db.applications("u@example.com")[0]["versions"][0]["sent"] == "after sending"


def test_upload_a_folder_in_the_app():
    from gnfj.web import app as web

    client = _signed_in(web)
    job = _acme_job(web)
    provenance = json.dumps({"job_source": "t", "job_external_id": "7"}).encode()
    folder = [("Acme Co/Acme Job Posting", b"posting\n"), ("Acme Co/.DS_Store", b"x"),
              ("Acme Co/gnfj.json", provenance)]
    client.post("/applications", files=[("files", f) for f in folder])
    [app] = web.db.applications("u@example.com")
    # Named after the folder; where from: its start file; its files but the hidden ones
    assert (app["name"], app["job_id"]) == ("Acme Co", job.id)
    assert app["versions"][0]["files"] == ["Acme Job Posting"]
    two = [("A/x.md", b"1"), ("A/sub/x.md", b"2")]
    bad = client.post("/applications", files=[("files", f) for f in two])
    assert bad.status_code == 400 and "Two files are named x.md" in bad.text


def test_my_jobs_any_order(tmp_path, monkeypatch, capsys):
    """Saving the job, uploading its folder and the command line, in any order, all land in
    the job's one entry."""
    import argparse
    import itertools

    from gnfj import cli, config
    from gnfj.web import app as web

    cfg = config.Config(db_path=tmp_path / "web.db")
    client = _signed_in(web)
    monkeypatch.chdir(tmp_path)
    for n, order in enumerate(itertools.permutations(["save", "upload", "cli"])):
        job = _acme_job(web, 100 + n, company=f"Co{n}")

        def step(what, job=job, n=n):
            if what == "save":
                client.post(f"/jobs/{job.id}/flag", data={"flag": "saved", "on": "1"})
            elif what == "upload":
                client.post("/applications", data={"came_from": str(job.id)},
                            files=[("files", ("Posting", b"p", "text/plain"))])
            else:
                folder = tmp_path / f"Co{n} - {job.title}"  # Company - Role
                if not folder.exists():
                    cli._start_application(argparse.Namespace(job=job.id, name=None), cfg)
                _cli_save(folder, cfg)

        for what in order:
            step(what)
        entries = [a for a in web.db.applications("u@example.com") if a["job_id"] == job.id]
        assert len(entries) == 1, order
        [e] = entries
        # saving first puts the posting there too: a version of its own
        versions = 3 if order[0] == "save" else 2
        assert e["name"] == f"Co{n} - {job.title}" and len(e["versions"]) == versions, order
        assert web.db.job(job.id, user=U).saved, order


def test_unsave_and_my_jobs():
    from gnfj.web import app as web

    client = _signed_in(web)
    job = _acme_job(web)

    def toggle(status):
        return client.post(f"/jobs/{job.id}/flag", data={
            "flag": "saved", "on": "1" if status == "saved" else "", "view": "save",
            "where": "row"}).text

    assert '<span class="save-flash" role="status">Saved</span>' in toggle("saved")
    [e] = web.db.applications("u@example.com")  # saving puts the posting there
    assert (e["name"], e["job_id"]) == ("Acme - Backend Engineer", job.id)
    assert e["versions"][0]["files"] == ["Acme - Backend Engineer Job Posting.txt"]
    assert f'data-sent-action="/applications/{e["id"]}/sent"' in client.get(
        "/applications").text
    # Its only files its posting as saving put it there: no asking, out of My Jobs
    r = client.post(f"/jobs/{job.id}/flag", data={
        "flag": "saved", "on": "", "view": "save", "where": "row"})
    assert "HX-Trigger" not in r.headers and web.db.applications(U) == []
    assert web.db.job(job.id, user=U).flags == []
    toggle("saved")
    [e] = web.db.applications(U)
    # The posting again, as a later version (it was changed, then put back): no asking
    posting = e["versions"][0]["files"][0]
    first = web.db.application_file(U, e["versions"][0]["id"], posting)["data"]
    web.db.update_application(U, e["id"], [(posting, "text/plain", b"changed")])
    web.db.update_application(U, e["id"], [(posting, "text/plain", first)])
    assert len(web.db.applications(U)[0]["versions"]) == 3
    r = client.post(f"/jobs/{job.id}/flag", data={
        "flag": "saved", "on": "", "view": "save", "where": "row"})
    assert "HX-Trigger" not in r.headers and web.db.applications(U) == []
    toggle("saved")
    [e] = web.db.applications(U)
    web.db.update_application(U, e["id"], [("Resume.pdf", "application/pdf", b"%PDF")])
    # Unsaving would delete its files: it asks first, nothing changed
    r = client.post(f"/jobs/{job.id}/flag", data={
        "flag": "saved", "on": "", "view": "save", "where": "row"})
    asked = json.loads(r.headers["HX-Trigger"])["unsave-has-files"]
    assert asked == {"slot": f"save-row-{job.id}", "entry": f"/applications#entry-{e['id']}"}
    assert 'aria-label="Unsave this job"' in r.text and "save-flash" not in r.text
    assert web.db.job(job.id, user=U).saved and len(web.db.applications(U)) == 1
    # Told to go ahead: out of My Jobs, files and all
    r = client.post(f"/jobs/{job.id}/flag", data={
        "flag": "saved", "on": "", "view": "save", "where": "row", "files": "true"})
    assert "HX-Trigger" not in r.headers and "save-flash" not in r.text
    assert web.db.applications("u@example.com") == []
    assert web.db.job(job.id, user=U).flags == []
    # No files (a guest's, or made before saving put the posting there): no asking
    web.db.add_to_my_jobs(U, job.source, job.external_id)
    web.db.set_flag(job.id, "saved", True, U)
    assert "HX-Trigger" not in client.post(f"/jobs/{job.id}/flag", data={
        "flag": "saved", "on": "", "view": "save"}).headers
    assert web.db.applications("u@example.com") == []


def test_my_jobs_upload():
    """Upload adds files (chosen or a folder's) to an entry's current ones as its next
    version; one of the same name replaces it (the page asks first: myjobs.ts)."""
    from gnfj.web import app as web

    client = _signed_in(web)
    job, other = _acme_job(web, 1), _acme_job(web, 2, company="Other")
    web.db.add_to_my_jobs(U, job.source, job.external_id)  # an entry with no files yet
    [e] = web.db.applications("u@example.com")
    page = client.get("/applications").text
    assert f'data-upload="/applications/{e["id"]}/update"' in page
    assert ">Add/Update files</button>" in page
    box = page[page.index('class="upload"'):page.index('class="upload-msg')]
    assert "webkitdirectory" not in box  # no folder picker: a browser prompt comes with it
    assert 'data-files="[]"' in page and 'src="/ui/dist/myjobs' in page

    def upload(files, **kw):
        return client.post(f"/applications/{e['id']}/update",
                           files=[("files", f) for f in files], **kw)

    def latest():
        [entry] = web.db.applications("u@example.com")
        v = entry["versions"][0]
        return {f: web.db.application_file("u@example.com", v["id"], f)["data"]
                for f in v["files"]}

    upload([("Acme/Cover Letter.md", b"one"), ("Acme/.DS_Store", b"x")])  # a folder
    assert latest() == {"Cover Letter.md": b"one"}
    page = client.get("/applications").text
    assert 'data-files="[&#34;Cover Letter.md&#34;]"' in page
    v1 = web.db.applications("u@example.com")[0]["versions"][0]["id"]
    assert f'data-version="{v1}"' in page  # the page compares same-named files with its
    upload([("Resume.pdf", b"pdf")])  # a file: added to the current ones
    assert latest() == {"Cover Letter.md": b"one", "Resume.pdf": b"pdf"}
    provenance = json.dumps({"job_source": "t", "job_external_id": "1"}).encode()
    upload([("Acme/Cover Letter.md", b"two"), ("Acme/gnfj.json", provenance)])  # replaces it
    assert latest() == {"Cover Letter.md": b"two", "Resume.pdf": b"pdf"}
    assert len(web.db.applications("u@example.com")[0]["versions"]) == 3  # earlier ones stay
    upload([("Acme/Cover Letter.md", b"two")])  # the same again: no new version
    assert len(web.db.applications("u@example.com")[0]["versions"]) == 3
    upload([("Cover Letter.md", b"two"), ("Resume.pdf", b"pdf2")])  # only the changed one
    assert latest() == {"Cover Letter.md": b"two", "Resume.pdf": b"pdf2"}
    assert len(web.db.applications("u@example.com")[0]["versions"]) == 4

    # Its files go with the entry's job, whatever job the folder's gnfj.json names
    wrong = json.dumps({"job_source": "t", "job_external_id": str(other.external_id)}).encode()
    assert upload([("Other/x.md", b"x"), ("Other/gnfj.json", wrong)]).status_code == 200
    [entry] = web.db.applications("u@example.com")
    assert "x.md" in entry["versions"][0]["files"] and entry["job_id"] == job.id
    assert upload([]).status_code == 400
    assert client.post("/applications/999/update",
                       files=[("files", ("x.md", b"x", "text/markdown"))]).status_code == 404
    web.db.mark_sent("u@example.com", e["id"])  # sent: later files still go in
    assert f'/applications/{e["id"]}/update' in client.get("/applications").text
    assert upload([("Acme/y.md", b"y")]).status_code == 200
    latest = web.db.applications("u@example.com")[0]["versions"][0]
    assert latest["sent"] == "after sending" and "y.md" in latest["files"]
    web.db.unmark_sent("u@example.com", e["id"])  # undone: no version is the sent one
    assert {v["sent"] for v in web.db.applications("u@example.com")[0]["versions"]} == {""}


def test_job_panel_links_to_its_my_jobs_entry():
    from gnfj.web import app as web

    client = _signed_in(web)
    job = _acme_job(web)

    def panel():
        return client.get(f"/jobs/{job.id}", headers={"hx-request": "true"}).text

    link = f'<a class="in-my-jobs small" href="/jobs/{job.id}/my-jobs">In My Jobs</a>'
    assert link not in panel() and "Save to My Jobs" not in panel()
    saved = client.post(f"/jobs/{job.id}/flag", data={"flag": "saved", "on": "1", "view": "save",
                                                         "where": "panel"}).text
    assert link in saved  # beside the icon, at once
    [e] = web.db.applications("u@example.com")
    assert link in panel() and link in client.get(f"/jobs/{job.id}").text  # its page too
    to = client.get(f"/jobs/{job.id}/my-jobs", follow_redirects=False)
    assert to.headers["location"] == f"/applications#entry-{e['id']}"


def test_sent_applications_are_one_line_each_till_opened():
    from gnfj.web import app as web

    client = _signed_in(web)
    job = _acme_job(web)
    client.post(f"/jobs/{job.id}/flag", data={"flag": "saved", "on": "1"})
    [e] = web.db.applications(U)
    files = [("files", (n, b"x", "text/markdown")) for n in ("a.md", "b.md")]
    assert client.post(f"/applications/{e['id']}/update", files=files).status_code == 200
    web.db.mark_sent(U, e["id"], "2026-11-21T12:00:00+00:00")
    web.db.add_note(U, e["id"], "called")
    page = client.get("/applications").text
    sent = page[page.index('id="panel-sent"'):]
    summary = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", sent[sent.index("<summary>"):
                                                              sent.index("</summary>")]))
    today = datetime.now(UTC).strftime("%b %-d, %Y")  # the note's
    # 3 files: the 2 uploaded and the posting saving put there
    assert summary.strip() == (f"{e['name']} Application {job.title} · sent Nov 21, 2026 · "
                               f"Last update {today} · 3 Files · 1 Comment")
    assert f'<details class="entry-sent" id="entry-{e["id"]}">' in sent  # closed till opened


def test_my_jobs_notes():
    from gnfj.web import app as web

    client = _signed_in(web)
    job = _acme_job(web)
    client.post(f"/jobs/{job.id}/flag", data={"flag": "saved", "on": "1"})
    [e] = web.db.applications("u@example.com")
    page = client.get("/applications").text
    assert f'action="/applications/{e["id"]}/notes"' in page and "Add note" in page

    sent = client.post(f"/applications/{e['id']}/notes",
                       data={"text": " Recruiter: Sam\n call Tue "})
    assert sent.status_code == 200 and sent.url.path == "/applications"
    client.post(f"/applications/{e['id']}/notes", data={"text": "Applied <today>"})
    [e] = web.db.applications("u@example.com")
    assert [n["text"] for n in e["notes"]] == ["Applied <today>", "Recruiter: Sam\n call Tue"]
    page = client.get("/applications").text
    assert "Applied &lt;today&gt;" in page  # escaped
    bad = client.post(f"/applications/{e['id']}/notes", data={"text": "  "})
    assert bad.status_code == 400 and "Type the note first." in bad.text
    assert client.post("/applications/999/notes", data={"text": "x"}).status_code == 404

    # A note keeps the entry when the job's unsaved; sent entries still take notes
    out = client.post(f"/jobs/{job.id}/flag",
                      data={"flag": "saved", "on": "", "view": "save", "where": "row"}).text
    assert "with notes, or sent, so it stays there" in out and web.db.job(job.id,
            user=U).saved
    client.post(f"/applications/{e['id']}/update",
                files=[("files", ("A/x.md", b"x", "text/plain"))])
    web.db.mark_sent("u@example.com", e["id"])
    client.post(f"/applications/{e['id']}/notes", data={"text": "Sent"})
    assert len(web.db.applications("u@example.com")[0]["notes"]) == 3

    newest = web.db.applications("u@example.com")[0]["notes"][0]
    assert not web.db.delete_note("other@example.com", newest["id"])  # only the user's own
    client.post(f"/applications/notes/{newest['id']}/delete")
    assert len(web.db.applications("u@example.com")[0]["notes"]) == 2
    assert client.post(f"/applications/notes/{newest['id']}/delete").status_code == 404


def test_my_jobs_names():
    from gnfj.web import app as web

    client = _signed_in(web)
    a, b = _acme_job(web, 1), _acme_job(web, 2)  # two jobs at one company
    client.post(f"/jobs/{a.id}/flag", data={"flag": "saved", "on": "1"})
    client.post(f"/jobs/{b.id}/flag", data={"flag": "saved", "on": "1"})
    names = {e["job_id"]: e["name"] for e in web.db.applications("u@example.com")}
    acme = "Acme - Backend Engineer"
    assert names == {a.id: acme, b.id: f"{acme} (2)"}
    # A name that's another job's entry: refused, never merged
    bad = client.post("/applications", data={"name": acme, "came_from": str(b.id)},
                      files=[("files", ("x.md", b"x", "text/markdown"))])
    assert bad.status_code == 200  # b's own entry found by its job: saved there
    assert {e["name"]: len(e["versions"]) for e in web.db.applications("u@example.com")} == {
        acme: 1, f"{acme} (2)": 2}  # saving put each one's posting there
    nameless = _acme_job(web, 4, company="")  # no company: its title
    client.post(f"/jobs/{nameless.id}/flag", data={"flag": "saved", "on": "1"})
    assert any(e["name"] == "Backend Engineer" for e in web.db.applications("u@example.com"))
    c = _acme_job(web, 3, company="Other")
    bad = client.post("/applications", data={"name": acme, "came_from": str(c.id)},
                      files=[("files", ("x.md", b"x", "text/markdown"))])
    assert bad.status_code == 400 and "another job&#39;s application" in bad.text


def test_unversioned_files_become_version_1(tmp_path):
    db = DB(tmp_path / "old.db")
    with db._tx():  # as saved before versions
        db._exec("CREATE TABLE application_files (application_id INTEGER NOT NULL REFERENCES "
                 "applications(id) ON DELETE CASCADE, filename TEXT NOT NULL, content_type "
                 "TEXT NOT NULL, data BLOB NOT NULL, PRIMARY KEY (application_id, filename))")
        db._exec("INSERT INTO applications (email, name, saved_at) VALUES ('u', 'Old', "
                 "'2026-11-20T10:00:00+00:00')")
        app_id = db._exec("SELECT id FROM applications").fetchone()["id"]
        db._exec("INSERT INTO application_files VALUES (?, 'a.md', 'text/markdown', ?)",
                 (app_id, b"A"))
    db = DB(tmp_path / "old.db")  # opening it copies them
    [e] = db.applications("u")
    [v] = e["versions"]
    assert v["files"] == ["a.md"] and v["saved_at"].isoformat() == "2026-11-20T10:00:00+00:00"
    assert db.application_file("u", v["id"], "a.md")["data"] == b"A"
    with pytest.raises(sqlite3.OperationalError, match="no such table"):  # dropped
        db._exec("SELECT * FROM application_files")
    DB(tmp_path / "old.db")  # again: nothing to do
    assert len(DB(tmp_path / "old.db").applications("u")[0]["versions"]) == 1


def test_media_type():
    from gnfj.text import media_type

    assert media_type("Cover Letter.md", b"x") == "text/markdown"
    assert media_type("r.pdf", b"%PDF") == "application/pdf"
    assert media_type("Acme Job Posting", "café".encode()) == "text/plain"
    assert media_type("blob", b"\xff\xfe\x00") == "application/octet-stream"


def test_start_then_save_an_application(tmp_path, monkeypatch, capsys):
    import argparse

    from gnfj import cli, config
    from gnfj.web import app as web

    monkeypatch.chdir(tmp_path)
    cfg = config.Config(db_path=tmp_path / "web.db")
    _signed_in(web)
    listing = _listing(7)
    listing.company, listing.url = "Acme/Co", "https://example.com/jobs/7"
    listing.description = "  Build things.\n"
    web.db.upsert_listings([listing])
    job = web.db.jobs()[0]

    with pytest.raises(UserError, match="no job 999"):
        cli._start_application(argparse.Namespace(job=999, name=None), cfg)
    cli._start_application(argparse.Namespace(job=job.id, name=None), cfg)
    folder = tmp_path / "Acme-Co - Backend Engineer"  # Company - Role; no "/" in a name
    assert (folder / "Acme-Co - Backend Engineer Job Posting.txt").read_text() == (
        "Backend Engineer — Acme/Co\nhttps://example.com/jobs/7\n\nBuild things.\n")
    with pytest.raises(UserError, match="already exists"):
        cli._start_application(argparse.Namespace(job=job.id, name=None), cfg)

    (folder / "Cover Letter Acme.md").write_text("Hello,\n")
    assert (folder / "gnfj.json").is_file()
    _cli_save(folder, cfg)
    assert "from job t:7" in capsys.readouterr().out
    [app] = web.db.applications("u@example.com")
    assert app["job_id"] == job.id  # from the folder's provenance (not saved as a file)
    assert app["versions"][0]["files"] == ["Acme-Co - Backend Engineer Job Posting.txt",
                                           "Cover Letter Acme.md"]
    _cli_save(folder, cfg, "https://elsewhere.example/1")
    assert web.db.applications("u@example.com")[0]["url"] == "https://elsewhere.example/1"

    (folder / cli.PROVENANCE_FILE).write_text("{}")
    with pytest.raises(UserError, match="isn't as start-application writes it"):
        _cli_save(folder, cfg)
    cli._start_application(argparse.Namespace(job=job.id, name="Other"), cfg)
    assert (tmp_path / "Other" / "Other Job Posting.txt").is_file()


def test_save_application_uses_the_folders_own_spelling(tmp_path):
    from gnfj import cli

    (tmp_path / "Confiz").mkdir()
    typed = tmp_path / "COnfiz"
    if not typed.is_dir():
        pytest.skip("case-sensitive file system: a mistyped name isn't the folder")
    assert cli._name_on_disk(typed) == "Confiz"
    assert cli._name_on_disk(tmp_path / "Confiz") == "Confiz"


def test_flags_from_job_page():
    from gnfj.web import app as web

    web.db.upsert_listings([_listing(1)])
    job = web.db.jobs()[0]
    client = _signed_in(web)
    page = client.get(f"/jobs/{job.id}").text
    assert 'hx-vals=\'{"flag": "unwanted", "on": "1"}\'' in page
    assert "Not interested</button>" in page
    assert '"flag": "ignored"' not in page
    assert "data-asks-sent" in page  # Application sent, on: asks when
    after = client.post(f"/jobs/{job.id}/flag", data={"flag": "unwanted", "on": "1"}).text
    assert 'hx-vals=\'{"flag": "unwanted", "on": ""}\'' in after
    assert web.db.job(job.id, U).flags == ["unwanted"]


def test_location_cut_at_100():
    from gnfj.web import app as web

    place = "Remote (" + ", ".join(["Somewhere Far Away"] * 10) + ")"
    web.db.upsert_listings([Listing("t", "1", "C", "Dev", "u", location=place)])
    rows = _signed_in(web).get("/jobs").text
    assert f'title="{place}"' in rows and place[:99] + "…<" in rows  # 100 with the …


def test_company_filter():
    from gnfj.web import app as web

    web.db.upsert_listings([
        Listing("hn", "1", "Acme", "Dev", "u"), Listing("hn", "2", "Acme", "Dev", "u"),
        Listing("hn", "3", "Beta", "Dev", "u"), Listing("lever", "4", "Gamma", "Dev", "u")])
    client = _signed_in(web)
    assert len(web.db.jobs(company=["Acme", "Gamma"])) == 3
    listed = client.get("/companies", params={"source": "hn"}).text
    assert "Acme (2)" in listed and "Gamma" not in listed
    # picking companies doesn't narrow the list; a picked one stays listed even when hidden
    listed = client.get("/companies", params={"source": "hn", "company": ["Acme", "Gamma"]}).text
    assert 'value="Beta">' in listed and 'value="Gamma" checked' in listed
    page = client.get("/", params={"company": "Beta"}).text
    assert 'value="Beta" checked' in page and page.count('hx-target="#drawer-body"') == 1
    assert "Acme (2)" in client.get("/companies").text
    rows = client.get("/jobs", params={"company": "Gamma"}).text
    assert 'title="Only Gamma (1 job)"' in rows  # the company's jobs
    assert 'title="Hide lever (1 job):' in rows
    rows = client.get("/jobs").text
    assert 'title="Only hn (3 jobs)"' in rows and 'title="Only Acme (2 jobs)"' in rows


def test_hide_company():
    from gnfj.web import app as web

    web.db.upsert_listings([Listing("hn", "1", "Acme", "Dev", "u"),
                            Listing("hn", "2", "Beta", "Dev", "u")])
    web.db.save_preferences({"hidden_companies": "# noisy\nGamma"}, user=U)
    client = _signed_in(web)
    assert client.post("/companies/hide", data={"company": "Acme"}).status_code == 204
    client.post("/companies/hide", data={"company": "Acme"})  # once is enough
    assert web.db.preferences(user=U)["hidden_companies"] == "# noisy\nGamma\nAcme"
    rows = client.get("/jobs").text
    assert rows.count('hx-target="#drawer-body"') == 1 and "Beta" in rows
    assert "Acme" not in client.get("/companies").text
    prefs = client.get("/preferences").text
    assert "# noisy\nGamma\nAcme</textarea>" in prefs and 'href="#hidden-companies"' in prefs
    # each tab saves only its own fields
    client.post("/preferences", data={"skills": "Python"})
    assert web.db.hidden_companies(user=U) == ["Gamma", "Acme"]
    assert web.db.match(user=U).skills == ["Python"]
    only = client.get("/jobs", params={"hidden_view": "1"}).text
    assert only.count('hx-target="#drawer-body"') == 1 and "Acme" in only  # its company is hidden
    web.db.set_flag(web.db.jobs(company=["Beta"])[0].id, "unwanted", True, user=U)
    assert client.get("/jobs", params={"hidden_view": "1"}).text.count(
        'hx-target="#drawer-body"') == 1  # not a job not interested in: Show has those
    assert "Acme (1)" in client.get("/companies", params={"hidden_view": "1"}).text
    client.post("/preferences", data={"hidden_companies": ""})
    assert web.db.hidden_companies(user=U) == [] and web.db.match(user=U).skills == ["Python"]


def test_my_sources():
    from gnfj.web import app as web

    web.db.upsert_listings([Listing("hn", "1", "Acme", "Dev", "u"),
                            Listing("lever", "2", "Beta", "Dev", "u")])
    client = _signed_in(web)
    assert client.post("/sources/hide", data={"source": "hn"}).status_code == 204
    assert web.db.hidden_sources(user=U) == ["hn"]
    rows = client.get("/jobs").text
    assert rows.count('hx-target="#drawer-body"') == 1 and "Beta" in rows
    assert 'data-source="lever"' in rows  # the Source cell's Only this / Hide
    assert 'value="hn"' not in client.get("/").text  # nor in the sources picker
    assert "Acme" in client.get("/jobs", params={"hidden_view": "1"}).text
    prefs = client.get("/preferences").text
    assert 'value="hn"> hn' in prefs and 'value="lever" checked' in prefs
    # My Sources' Save: the listed ones left unchecked are hidden
    client.post("/preferences", data={"my_sources_listed": ["hn", "lever"], "my_source": ["hn"]})
    assert web.db.hidden_sources(user=U) == ["lever"]


def test_my_sources_boards():
    from gnfj.web import app as web

    web.db.upsert_listings([Listing("workday", "rand:1", "RAND", "Dev", "u"),
                            Listing("workday", "bah:2", "BAH", "Dev", "u")])
    client = _signed_in(web)
    listed = ["workday", "workday:rand", "workday:bah"]
    client.post("/preferences", data={"my_sources_listed": listed, "my_source": ["workday:rand"]})
    assert web.db.hidden_sources(user=U) == ["workday:bah"]  # some boards: just the unchecked ones
    rows = client.get("/jobs").text
    assert "RAND" in rows and "BAH" not in rows
    assert 'value="workday:bah"' not in client.get("/").text  # not in the sources picker
    prefs = client.get("/preferences").text
    assert 'value="workday:rand" checked' in prefs and 'value="workday:bah">' in prefs
    client.post("/preferences", data={"my_sources_listed": listed})
    assert web.db.hidden_sources(user=U) == ["workday"]  # none checked: the whole source


def test_column_picker():
    from gnfj.web import app as web

    web.db.upsert_listings([_listing(1)])
    client = _signed_in(web)
    page = client.get("/").text
    assert '<th data-col="source" data-width="7%" hidden>' in page  # hidden by default
    assert '<col data-col="source"' not in page and '<col data-col="role"' in page
    assert 'name="cols" form="filters" data-local value="status">' in page  # unchecked
    rows = client.get("/jobs").text
    assert 'data-col="status" hidden' in rows and 'data-col="role">' in rows
    rows = client.get("/jobs", params={"cols": ["role", "status"]}).text
    assert 'data-col="status" class' in rows and 'data-col="score" hidden' in rows
    assert 'colspan="2"' in rows  # the pager spans the shown columns


def test_admin_buttons_disabled_while_busy(monkeypatch):
    from gnfj.web import app as web

    client = _signed_in(web)
    monkeypatch.setitem(web._status, "busy", False)  # the status is shared across tests
    assert 'class="job-start" hx-post="/fetch" hx-target="#banner">' in client.get("/admin").text
    monkeypatch.setitem(web._status, "busy", True)
    monkeypatch.setitem(web._status, "message", "Fetching…")
    admin = client.get("/admin").text
    assert 'hx-post="/fetch" hx-target="#banner" disabled' in admin
    assert 'hx-post="/score" hx-target="#banner" disabled' in admin
    assert "data-busy" in client.get("/status").text


def test_version_on_about():
    from gnfj import version
    from gnfj.web import app as web

    # as the app read it when it started: in a checkout, the release it's at
    assert f"Version {version.running()}</span>" in _signed_in(web).get("/about").text


def test_sign_in(monkeypatch):
    from fastapi.testclient import TestClient

    from gnfj import accounts
    from gnfj.web import app as web

    web.db.save_user("me@example.com", accounts.hash_password("secret"))
    client = TestClient(web.app, follow_redirects=False)
    assert client.get("/").headers["location"] == "/login"  # signed out
    assert client.post("/api/listings", json=[]).status_code == 401
    assert client.get("/jobs", headers={"HX-Request": "true"}).headers["HX-Redirect"] == "/login"
    assert client.get("/api/dev/reload").status_code == 404  # public (dev mode only)
    wrong = client.post("/login", data={"email": "me@example.com", "password": "no"})
    assert wrong.status_code == 401
    r = client.post("/login", data={"email": " Me@Example.com ", "password": "secret"})
    assert r.status_code == 303 and "httponly" in r.headers["set-cookie"].lower()
    page = client.get("/").text
    assert "me@example.com" in page and 'action="/logout"' in page  # the account menu
    assert client.get("/login").headers["location"] == "/"
    client.post("/logout")
    assert client.get("/").headers["location"] == "/login"


def test_adduser_and_snooze_news_hash(tmp_path, monkeypatch):
    from gnfj import accounts

    db_file = tmp_path / "u.db"
    cfg = tmp_path / "c.toml"
    cfg.write_text(f'db_path = "{db_file}"\n')
    monkeypatch.setattr("getpass.getpass", lambda prompt: "secret")
    monkeypatch.setattr("sys.argv", ["gnfj", "-c", str(cfg), "adduser", "Me@Example.com"])
    main()
    assert DB(db_file).authenticate("me@example.com", "secret")
    assert not DB(db_file).authenticate("me@example.com", "wrong")
    # Snooze News's hash format: scrypt$<salt hex>$<digest hex>, n=2**14, r=8, p=1
    import hashlib
    salt = bytes(16)
    stored = f"scrypt${salt.hex()}${hashlib.scrypt(b'pw', salt=salt, n=2**14, r=8, p=1).hex()}"
    assert accounts.check_password("pw", stored)


def test_import_listings_endpoint(tmp_path, monkeypatch):

    from gnfj.web import app as web

    monkeypatch.setattr(web, "db", DB(tmp_path / "t.db"))
    client = _signed_in(web)
    job = {"source": "elempleo", "external_id": "880379", "title": "Ejecutivo",
           "url": "https://www.elempleo.com/cr/ofertas-trabajo/x/880379",
           "location": "San José, Costa Rica", "posted_at": "2026-11-11T00:00:00.000Z"}
    assert client.post("/api/listings", json=[job]).json() == {"received": 1, "new": 1, "saved": 0}
    assert client.post("/api/listings", json=[job]).json() == {"received": 1, "new": 0, "saved": 0}
    assert web.db.jobs(source="elempleo", user=U)[0].location == "San José, Costa Rica"
    bookmark = {"source": "linkedin", "external_id": "4012345678", "title": "Analyst at Acme",
                "url": "https://www.linkedin.com/jobs/view/4012345678/", "status": "saved"}
    assert client.post("/api/listings", json=[bookmark]).json() == {
        "received": 1, "new": 1, "saved": 1}
    assert web.db.jobs(source="linkedin", user=U)[0].saved
    assert client.post("/api/listings", json=[{**bookmark, "tags": ["x"]}]).status_code == 422
    # Other web pages can only send "simple" (non-JSON) requests without a CORS preflight
    r = client.post("/api/listings", content=json.dumps([job]),
                    headers={"content-type": "text/plain"})
    assert r.status_code in (415, 422)


def test_unreachable_postgres_is_a_user_error():
    # Nothing listens on port 1; the message names the server but not the password.
    with pytest.raises(UserError, match=r"can't connect to the database at 127\.0\.0\.1:1 ") as e:
        DB("postgresql://gnfj:secret@127.0.0.1:1/gnfj")
    assert "secret" not in str(e.value)



def _adzuna(monkeypatch, pages: list[int], cfg: dict, known: set[str] = frozenset(),
            saved: dict | None = None):
    """Adzuna's search over `pages` (how many jobs each page holds, ids numbering on, each
    posted on day id % 28 + 1 of Nov): the pages each search asked for, and the ids
    fetched. `saved` is the cursors, updated in place."""
    from gnfj.fetching.cursors import current as current_cursors
    from gnfj.fetching.known import Known
    from gnfj.fetching.known import current as current_known
    from gnfj.fetching.sources import adzuna

    monkeypatch.setenv("ADZUNA_APP_ID", "id")
    monkeypatch.setenv("ADZUNA_APP_KEY", "key")
    asked = []

    def handler(r):
        page = int(r.url.path.rsplit("/", 1)[1])
        asked.append((r.url.params["title_only"], page, r.url.params["sort_by"],
                      r.url.params["results_per_page"]))
        first = sum(pages[:page - 1])
        n = pages[page - 1] if page <= len(pages) else 0
        return httpx.Response(200, json={"count": sum(pages), "results": [
            {"id": i, "title": "Dev", "redirect_url": f"https://a.test/{i}",
             "created": f"2026-11-{i % 28 + 1:02}T00:00:00Z"}
            for i in range(first, first + n)]})

    token = current_known.set(Known(ids=set(known)))
    token2 = current_cursors.set(saved if saved is not None else {})
    try:
        got = list(adzuna.fetch(httpx.Client(transport=httpx.MockTransport(handler)), cfg))
    finally:
        current_known.reset(token)
        current_cursors.reset(token2)
    return asked, [li.external_id for li in got]


def test_adzuna_pages_until_a_short_page(monkeypatch):
    asked, ids = _adzuna(monkeypatch, [50, 50, 7], {"searches": [{"title_only": "a"}]})
    assert asked == [("a", p, "date", "50") for p in (1, 2, 3)] and len(ids) == 107


A = '{"title_only": "a"}'  # the search's key in the cursors


def test_adzuna_digs_past_known_jobs_without_a_cursor(monkeypatch):
    known = {str(i) for i in range(0, 100)}  # pages 1 and 2, read before cursors existed
    saved: dict = {}
    asked, _ = _adzuna(monkeypatch, [50, 50, 50, 9], {"searches": [{"title_only": "a"}]},
                       known, saved)
    assert [p for _, p, *_ in asked] == [1, 2, 3, 4]
    assert saved[A]["cursor"] == {"end": True}


def test_adzuna_resumes_where_the_last_fetch_stopped(monkeypatch):
    # 50 new jobs on page 1, then known ones: the old page 5 is now about page 6
    known = {str(i) for i in range(50, 400)}
    saved = {A: {"cursor": {"page": 5}}}
    asked, _ = _adzuna(monkeypatch, [50] * 7 + [3], {"searches": [{"title_only": "a"}]},
                       known, saved)
    assert [p for _, p, *_ in asked] == [1, 2, 6, 7, 8]  # page 6 re-read, in case
    assert saved[A]["cursor"] == {"end": True}


def test_adzuna_stops_at_known_jobs_once_it_has_read_to_the_end(monkeypatch):
    saved = {A: {"cursor": {"end": True}}}
    asked, _ = _adzuna(monkeypatch, [50] * 5, {"searches": [{"title_only": "a"}]},
                       {str(i) for i in range(250)}, saved)
    assert [p for _, p, *_ in asked] == [1] and saved[A]["cursor"] == {"end": True}
    asked, _ = _adzuna(monkeypatch, [50] * 5,
                       {"full": True, "max_pages": 4, "searches": [{"title_only": "a"}]},
                       {str(i) for i in range(250)}, saved)
    assert [p for _, p, *_ in asked] == [1, 2, 3, 4]  # full: to max_pages


def test_adzuna_notes_new_and_catch_up(monkeypatch):
    from gnfj.fetching import progress

    notes = []

    class Notes:
        def expect(self, source, n): pass
        def note(self, source, text): notes.append(text)

    token = progress.current.set((Notes(), "adzuna"))
    try:  # page 1 new; page 2 known (the top's end); then pages 6 and 7 below the last stop
        _adzuna(monkeypatch, [50] * 6 + [3], {"searches": [{"title_only": "a"}]},
                {str(i) for i in range(50, 400)}, {A: {"cursor": {"page": 5}}})
    finally:
        progress.current.reset(token)
    assert notes[-1] == "50 new, 103 catch-up"


def test_adzuna_cut_short_keeps_its_place(monkeypatch):
    saved: dict = {}
    _adzuna(monkeypatch, [50] * 9, {"max_requests": 3, "searches": [{"title_only": "a"}]},
            saved=saved)
    assert saved[A]["cursor"] == {"page": 3}


def test_adzuna_stats(monkeypatch):
    saved: dict = {}
    cfg = {"searches": [{"title_only": "a"}]}
    _adzuna(monkeypatch, [50, 20], cfg, {str(i) for i in range(10)}, saved)
    stats = saved[A]["stats"]
    assert (stats["pages"], stats["jobs"], stats["new"]) == (2, 70, 60)
    last = stats["last"]
    assert last["pages"] == [1, 2] and last["results"] == [50, 20] and last["matching"] == 70
    assert (last["oldest"], last["newest"]) == ("2026-11-01T00:00:00Z", "2026-11-28T00:00:00Z")
    _adzuna(monkeypatch, [50, 20], cfg, {str(i) for i in range(70)}, saved)  # all known
    stats = saved[A]["stats"]
    assert (stats["pages"], stats["jobs"], stats["new"]) == (3, 120, 60)  # totals go on
    assert stats["last"]["pages"] == [1] and stats["last"]["new"] == 0
    today = datetime.now(UTC).date().isoformat()
    assert stats["days"] == {today: [3, 120, 60]}  # requests, results, new


def test_adzuna_max_days_old(monkeypatch):
    from gnfj.fetching.sources import adzuna

    monkeypatch.setenv("ADZUNA_APP_ID", "id")
    monkeypatch.setenv("ADZUNA_APP_KEY", "key")
    asked = []
    client = httpx.Client(transport=httpx.MockTransport(
        lambda r: asked.append(r.url.params.get("max_days_old")) or
        httpx.Response(200, json={"results": []})))
    list(adzuna.fetch(client, {"max_days_old": 30, "searches": [{"title_only": "a"}]}))
    list(adzuna.fetch(client, {"searches": [{"title_only": "a"}]}))
    assert asked == ["30", None]


def test_adzuna_stops_at_max_pages(monkeypatch):
    asked, _ = _adzuna(monkeypatch, [50] * 9,
                       {"max_pages": 2, "searches": [{"title_only": "a"}, {"title_only": "b"}]})
    assert asked == [(t, p, "date", "50") for p in (1, 2) for t in "ab"]  # taking turns


def test_fetch_counts_requests_per_source(monkeypatch):
    def probe(client, cfg):
        for _ in range(cfg["n"]):
            client.get("https://p.test/")
        if cfg.get("fail"):
            raise RuntimeError("boom")
        return []

    monkeypatch.setitem(sources.REGISTRY, "p1", probe)
    monkeypatch.setitem(sources.REGISTRY, "p2", probe)
    monkeypatch.setattr(sources, "ThrottledTransport",
                        lambda *a: httpx.MockTransport(lambda req: httpx.Response(200)))
    requests = sources.Requests(lambda counts: None)
    sources.fetch_all({"p1": {"n": 3}, "p2": {"n": 2, "fail": True}}, requests=requests)
    assert requests.counts == {"p1": 3, "p2": 2}  # a failed source's requests count too


def test_requests_save_only_whats_new_with_each_batch():
    saved = []
    requests = sources.Requests(saved.append)
    batches = sources.Batches(lambda batch: 0, size=2, on_flush=requests.save)
    requests.add("a")
    requests.add("a")
    batches.add(Listing("a", "1", "C", "T", "u"))
    batches.add(Listing("a", "2", "C", "T", "u"))  # a batch: saves the requests so far
    requests.add("a")
    requests.add("b")
    batches.finish()
    requests.save()  # nothing new since finish
    assert saved == [{"a": 2}, {"a": 1, "b": 1}]


def test_requests_add_up_by_month(tmp_path):
    db = DB(tmp_path / "r.db")
    db.add_requests({"adzuna": 3, "hn": 0})
    db.add_requests({"adzuna": 4, "remotive": 1})
    assert db.requests_this_month() == {"adzuna": 7, "remotive": 1}
    db._exec("UPDATE requests SET month = '2020-01'")
    assert db.requests_this_month() == {}


def test_due_allows_weekly_requests_over_a_rolling_week():
    cfg = {"weekly_requests": 100}
    srcs = {"adzuna": cfg, "hn": {}}
    now = datetime(2026, 11, 24, 20, tzinfo=UTC)  # a Tuesday
    run, waiting = sources.due(srcs, {}, now)
    assert run == {"adzuna": {"weekly_requests": 100, "max_requests": 100}, "hn": {}}
    by_day = {"adzuna": {"2026-11-17": 50, "2026-11-18": 30, "2026-11-24": 15}}
    run, waiting = sources.due(srcs, by_day, now)  # the 17th is out of the window
    assert run["adzuna"]["max_requests"] == 55 and not waiting
    by_day["adzuna"]["2026-11-20"] = 55  # 100 used: wait until the 18th's 30 roll off
    run, waiting = sources.due(srcs, by_day, now)
    assert "adzuna" not in run
    w = waiting["adzuna"]
    assert (w.used, w.limit, w.until) == (100, 100, datetime(2026, 11, 25, tzinfo=UTC))
    assert sources.waiting_text("adzuna", w) == (
        "Skipping adzuna: 100 of its 100 requests in the last 7 days used; "
        "next fetch allowed Wed Nov 25, 00:00 UTC")
    run, _ = sources.due({"adzuna": {**cfg, "max_requests": 10}}, {}, now)
    assert run["adzuna"]["max_requests"] == 10  # a smaller cap of its own stays


def test_requests_by_day(tmp_path):
    db = DB(tmp_path / "d.db")
    db.add_requests({"adzuna": 3})
    db.add_requests({"adzuna": 4})
    today = datetime.now(UTC).date().isoformat()
    assert db.requests_by_day(today) == {"adzuna": {today: 7}}
    assert db.requests_by_day("9999-01-01") == {}


def test_adzuna_searches_take_turns_until_each_is_done(monkeypatch):
    # "a" ends at a short page 2; "b" reads on to max_pages
    from gnfj.fetching.sources import adzuna

    monkeypatch.setenv("ADZUNA_APP_ID", "id")
    monkeypatch.setenv("ADZUNA_APP_KEY", "key")
    asked = []

    def handler(r):
        t, page = r.url.params["title_only"], int(r.url.path.rsplit("/", 1)[1])
        asked.append((t, page))
        n = 7 if (t, page) == ("a", 2) else 50
        return httpx.Response(200, json={"results": [
            {"id": f"{t}{page}-{i}", "title": "Dev", "redirect_url": "u"} for i in range(n)]})

    list(adzuna.fetch(httpx.Client(transport=httpx.MockTransport(handler)),
                      {"max_pages": 3, "searches": [{"title_only": "a"}, {"title_only": "b"}]}))
    assert asked == [("a", 1), ("b", 1), ("a", 2), ("b", 2), ("b", 3)]


def test_adzuna_stops_at_max_requests(monkeypatch):
    asked, _ = _adzuna(monkeypatch, [50] * 9, {"max_requests": 3, "max_pages": 2,
                                               "searches": [{"title_only": "a"},
                                                            {"title_only": "b"}]})
    assert [(t, p) for t, p, *_ in asked] == [("a", 1), ("b", 1), ("a", 2)]


def test_fetch_skips_a_source_over_its_weekly_requests(tmp_path, monkeypatch, capsys):
    monkeypatch.setitem(sources.REGISTRY, "probe", lambda client, cfg: [])
    monkeypatch.setattr(sources, "ThrottledTransport",
                        lambda *a: httpx.MockTransport(lambda req: httpx.Response(200)))
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'db_path = "{tmp_path / "t.db"}"\n[sources.probe]\nweekly_requests = 5\n')
    DB(tmp_path / "t.db").add_requests({"probe": 5})
    monkeypatch.delenv("GNFJ_APP_DATABASE_URL", raising=False)
    monkeypatch.setattr("sys.argv", ["gnfj", "-c", str(cfg), "fetch"])
    main()
    out = capsys.readouterr().out
    assert "Skipping probe: 5 of its 5 requests in the last 7 days used; next fetch allowed" in out
    assert "0 listings" in out


def test_cursors_round_trip(tmp_path):
    db = DB(tmp_path / "c.db")
    assert db.cursors(["adzuna"]) == {"adzuna": {}}
    db.save_cursors({"adzuna": {A: {"cursor": {"page": 3}}}})
    db.save_cursors({"adzuna": {A: {"cursor": {"end": True}}}})
    assert db.cursors(["adzuna", "hn"]) == {"adzuna": {A: {"cursor": {"end": True}}}, "hn": {}}


def test_adzuna_page(tmp_path, monkeypatch):
    from gnfj.web import app as web

    monkeypatch.setattr(web, "db", DB(tmp_path / "t.db"))
    searches = [{"title_only": "backend", "what_exclude": "trainer"}, {"title_only": "x"}]
    monkeypatch.setattr(web.cfg, "sources", {"adzuna": {
        "searches": searches, "monthly_requests": 5000, "weekly_requests": 1250}})
    web.db.add_requests({"adzuna": 12})
    web.db.save_cursors({"adzuna": {json.dumps(searches[0], sort_keys=True): {
        "cursor": {"page": 4},
        "stats": {"pages": 9, "jobs": 450, "new": 300, "oldest": "2026-10-30T01:00:00Z",
                  "days": {datetime.now(UTC).date().isoformat(): [4, 130, 20],
                           "2020-01-01": [5, 250, 0]},  # outside both periods
                  "newest": "2026-11-24T09:00:00Z",
                  "last": {"at": "2026-11-24T20:00:00+00:00", "pages": [1, 2, 3, 7, 8],
                           "results": [50, 50, 50, 50, 12],
                           "jobs": 250, "new": 120, "matching": 2910,
                           "oldest": "2026-11-20T00:00:00Z", "newest": "2026-11-24T09:00:00Z"}}}}})
    page = _signed_in(web).get("/sources/adzuna").text
    assert "title has “backend”, leaving out “trainer”" in page and "2,910 matching" in page
    assert "1–3, 7–8" in page and "2026-10-30 to 2026-11-24" in page
    assert "resumes after page 4" in page and "not fetched yet" in page
    assert "42.4" in page and "min 12" in page and 'title="50, 50, 50, 50, 12"' in page
    assert ">50.0<" in page  # all fetches: 450 jobs in 9 requests
    assert page.count(">32.5<") == 2  # last 7 and 30 days: 130 jobs in 4 requests
    assert "12 this month of 5,000" in page and "12 in the last 7 days of 1,250" in page
    assert 'href="/sources/adzuna"' in _signed_in(web).get("/sources").text


def test_fetch_saves_cursors_with_each_batch(tmp_path, monkeypatch, capsys):
    from gnfj.fetching.cursors import cursors

    db_file = tmp_path / "t.db"
    seen_mid_fetch = []

    def probe(client, cfg):
        cursors()["s"] = {"cursor": {"page": 1}}
        for i in range(1001):  # a batch's worth: saved, cursors with it
            yield Listing("probe", str(i), "C", "T", "u")
        seen_mid_fetch.append(DB(db_file).cursors(["probe"])["probe"])
        cursors()["s"] = {"cursor": {"page": 2}}

    monkeypatch.setitem(sources.REGISTRY, "probe", probe)
    monkeypatch.setattr(sources, "ThrottledTransport",
                        lambda *a: httpx.MockTransport(lambda req: httpx.Response(200)))
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'db_path = "{db_file}"\n[sources.probe]\n')
    monkeypatch.delenv("GNFJ_APP_DATABASE_URL", raising=False)
    monkeypatch.setattr("sys.argv", ["gnfj", "-c", str(cfg), "fetch"])
    main()
    assert seen_mid_fetch == [{"s": {"cursor": {"page": 1}}}]
    assert DB(db_file).cursors(["probe"])["probe"] == {"s": {"cursor": {"page": 2}}}  # at the end


def test_adzuna_runs_each_search_in_each_country(monkeypatch):
    from gnfj.fetching.sources import adzuna

    monkeypatch.setenv("ADZUNA_APP_ID", "id")
    monkeypatch.setenv("ADZUNA_APP_KEY", "key")
    asked = []
    client = httpx.Client(transport=httpx.MockTransport(
        lambda r: asked.append((r.url.path.split("/")[4], r.url.params["title_only"])) or
        httpx.Response(200, json={"results": []})))
    saved: dict = {}
    from gnfj.fetching.cursors import current as current_cursors
    token = current_cursors.set(saved)
    try:
        list(adzuna.fetch(client, {"countries": ["us", "mx"],
                                   "searches": [{"title_only": "a"}, {"title_only": "b"}]}))
    finally:
        current_cursors.reset(token)
    assert asked == [("us", "a"), ("us", "b"), ("mx", "a"), ("mx", "b")]
    assert set(saved) == {A, '{"title_only": "b"}',  # us keys as before
                          '{"country": "mx", "title_only": "a"}',
                          '{"country": "mx", "title_only": "b"}'}
    list(adzuna.fetch(client, {"searches": [{"title_only": "a"}]}))  # no countries: us
    assert asked[-1] == ("us", "a")
    assert adzuna.searches({"countries": ["us", "mx"], "searches": [
        {"title_only": "a"}, {"title_only": "ingeniero", "countries": ["mx"]}]}) == [
        ("us", {"title_only": "a"}), ("mx", {"title_only": "a"}),
        ("mx", {"title_only": "ingeniero"})]  # its own countries


def test_adzuna_records_which_search_found_which_job(monkeypatch):
    from gnfj.fetching import hits as hits_mod
    from gnfj.fetching.sources import adzuna

    monkeypatch.setenv("ADZUNA_APP_ID", "id")
    monkeypatch.setenv("ADZUNA_APP_KEY", "key")
    jobs = {"a": ["1", "2"], "b": ["2", "3"]}  # job 2 found by both
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(
        200, json={"results": [{"id": i, "title": "T", "redirect_url": "u"}
                               for i in jobs[r.url.params["title_only"]]]})))
    h = hits_mod.Hits()
    token = hits_mod.current.set((h, "adzuna"))
    try:
        list(adzuna.fetch(client, {"countries": ["us", "mx"],
                                   "searches": [{"title_only": "a"}, {"title_only": "b"}]}))
    finally:
        hits_mod.current.reset(token)
    got = h.drain()
    assert ("adzuna", "2", A, "us") in got and ("adzuna", "2", '{"title_only": "b"}', "us") in got
    assert ("adzuna", "1", '{"country": "mx", "title_only": "a"}', "mx") in got
    assert len(got) == 8 and h.drain() == []  # 2 searches x 2 countries x 2 jobs; drained


def test_search_hits_count(tmp_path):
    fetch_store = DB(tmp_path / "s.db")
    fetch_store.save_hits([("adzuna", "2", A, "us"), ("adzuna", "2", "b", "us")])
    fetch_store.save_hits([("adzuna", "2", A, "us")])  # found again
    rows = {(r["external_id"], r["search"]): r["hits"]
            for r in fetch_store._exec("SELECT * FROM search_hits")}
    assert rows == {("2", A): 2, ("2", "b"): 1}


def test_resume_pages_with_catch_up():
    from gnfj.fetching.paging import Resume

    def run(saved, pages, per_fetch=None, full=False, aligned=False):
        """pages: (new, ended) per page read, in order. Returns offsets read, cursor."""
        r, read = Resume(saved, 10, per_fetch, full, aligned), []
        for new, ended in pages:
            read.append(r.offset)
            if not r.step(new, ended):
                break
        return read, r.cursor

    # No cursor: on past the known ones to the end
    assert run(None, [(10, False), (0, False), (0, False), (3, True)]) == (
        [0, 10, 20, 30], {"end": True})
    # Read to the end before: stop at the first known page
    assert run({"end": True}, [(10, False), (0, False), (0, False)]) == ([0, 10], {"end": True})
    # Stopped at 50 before; 20 new since: on from 50 + 20, a page back in case
    assert run({"offset": 50}, [(10, False), (10, False), (0, False), (0, False), (0, True)]) \
        == ([0, 10, 20, 60, 70], {"end": True})
    # Cut short by per_fetch: keeps its place
    assert run(None, [(10, False)] * 5, per_fetch=3) == ([0, 10, 20], {"offset": 30})
    # full: from the start regardless of what's known
    assert run({"end": True}, [(0, False), (0, False), (0, True)], full=True)[0] == [0, 10, 20]
    # aligned (page numbers): the jump rounds down to a page
    r = Resume({"offset": 55}, 10, aligned=True)
    r.step(7, False)
    r.step(0, False)
    assert (r.offset, r.page) == (50, 6)  # 55 + 7 - 10 = 52, down to 50


def test_himalayas_newest_first_with_catch_up(monkeypatch):
    from gnfj.fetching.cursors import current as current_cursors
    from gnfj.fetching.known import Known
    from gnfj.fetching.known import current as current_known

    monkeypatch.setattr(himalayas.time, "sleep", lambda s: None)
    asked = []

    def handler(req):
        page, sort = int(req.url.params["page"]), req.url.params["sort"]
        asked.append((page, sort))
        jobs = [] if page > 4 else [{"guid": f"g{page}-{i}", "title": "T"} for i in range(20)]
        return httpx.Response(200, json={"jobs": jobs, "totalCount": 0})  # count ignored

    saved: dict = {}
    known = Known(ids={f"g{p}-{i}" for p in (2, 3) for i in range(20)})
    tk, tc = current_known.set(known), current_cursors.set(saved)
    try:
        got = list(himalayas.fetch(httpx.Client(transport=httpx.MockTransport(handler)),
                                   {"max_pages": 10, "searches": [{"q": "x"}]}))
    finally:
        current_known.reset(tk)
        current_cursors.reset(tc)
    assert asked == [(p, "recent") for p in (1, 2, 3, 4, 5)]  # to the first empty page
    assert len(got) == 80 and list(saved.values()) == [{"end": True}]


def test_workday_searches_read_every_match_and_lists_resume():
    from gnfj.fetching.cursors import current as current_cursors

    asked = []

    def handler(req):
        if req.method == "POST":
            body = json.loads(req.read())
            asked.append((body["searchText"], body["offset"]))
            n = 45 if body["searchText"] else 100
            first = body["offset"]
            return httpx.Response(200, json={
                "total": n if first == 0 else 0,
                "jobPostings": [{"externalPath": f"/job/{body['searchText']}{i}"}
                                for i in range(first, min(first + 20, n))]})
        return httpx.Response(200, json={"jobPostingInfo": {
            "id": "1", "title": "T", "externalUrl": "https://a.wd1.myworkdayjobs.com/S/j"}})

    saved: dict = {}
    token = current_cursors.set(saved)
    try:
        list(workday.fetch(httpx.Client(transport=httpx.MockTransport(handler)), {
            "max_jobs": 40, "sites": [{"url": "https://a.wd1.myworkdayjobs.com/S",
                                       "searches": ["", "x"]}]}))
    finally:
        current_cursors.reset(token)
    assert [o for t, o in asked if t == ""] == [0, 20]  # max_jobs 40 a fetch, then stops
    assert [o for t, o in asked if t == "x"] == [0, 20, 40]  # every match, by relevance
    assert list(saved.values()) == [{"offset": 40}]  # the full list resumes there


def test_each_user_has_their_own_fit_status_and_preferences(tmp_path):
    db = DB(tmp_path / "u.db")
    db.upsert_listings([Listing("t", "1", "C", "Senior Kotlin Engineer", "u",
                                description="Hybrid, 2 days a week. Kotlin, Kafka. "
                                            "$150,000-$180,000",
                                location="Denver, CO")])
    db.save_preferences({"locations": "Denver", "home": "Denver", "skills": "Kotlin\nKafka"},
                        "me@x")
    db.save_preferences({"locations": "Lima", "skills": "React"}, "them@x")
    assert score_unscored(db) == 2  # one fit each
    mine, theirs = db.jobs(user="me@x")[0], db.jobs(user="them@x")[0]
    assert mine.score > theirs.score and "skills: Kotlin, Kafka" in mine.pros
    assert (mine.work_mode, mine.salary, mine.level) == (theirs.work_mode, theirs.salary,
                                                         theirs.level)  # shared facts
    assert mine.work_mode == "hybrid"
    assert db.count_jobs(user="me@x", remote="local") == 1  # home: my places, not theirs
    assert db.count_jobs(user="them@x", remote="local") == 0
    db.set_flag(mine.id, "unwanted", True, "me@x")
    assert db.jobs(user="me@x") == [] and len(db.jobs(user="them@x")) == 1
    assert db.job(mine.id, "them@x").flags == []
    db.hide_company("C", "them@x")
    db.set_default_filters("remote=only", "them@x")
    assert db.hidden_companies("them@x") == ["C"] and db.hidden_companies("me@x") == []
    assert (db.default_filters("them@x"), db.default_filters("me@x")) == ("remote=only", "")
    assert db.users_with_rules() == ["me@x", "them@x"]


def test_assign_shared(tmp_path):
    db = DB(tmp_path / "a.db")
    db.upsert_listings([_listing(1), _listing(2)])
    a, b = sorted(db.jobs(), key=lambda j: j.id)
    # as it was before per-user: the shared tables
    db._exec("INSERT INTO preferences (name, value) VALUES ('skills', 'Kotlin')")
    db._exec("UPDATE jobs SET status = 'saved' WHERE id = ?", (a.id,))
    db.save_scores([(a.id, classify(_job(), MATCH)), (b.id, classify(_job(), MATCH))], "rules")
    assert db.assign_shared("me@x") == {"preferences": 1, "statuses": 1, "fits": 2}
    assert db.preferences("me@x")["skills"] == "Kotlin"
    assert db.job(a.id, "me@x").saved and db.job(a.id, "me@x").score is not None
    assert db.job(a.id, "other@x").flags == [] and db.job(a.id, "other@x").score is None
    with pytest.raises(UserError, match="already has"):
        db.assign_shared("me@x")


def test_job_list_shows_the_signed_in_users_fit(tmp_path, monkeypatch):
    from gnfj.web import app as web

    monkeypatch.setattr(web, "db", DB(tmp_path / "w.db"))
    web.db.upsert_listings([_listing(1, "Senior Kotlin Engineer")])
    web.db.save_preferences({"locations": "Denver", "skills": "Kotlin"}, "other@x")
    score_unscored(web.db)  # facts, and other@x's fit; none for the signed-in user
    page = _signed_in(web).get("/jobs").text
    assert "Senior Kotlin Engineer" in page and "skills: Kotlin" not in page
    web.db.save_preferences({"locations": "Denver", "skills": "Kotlin"}, U)
    score_unscored(web.db)
    job = web.db.jobs(user=U)[0]
    assert "skills: Kotlin" in _signed_in(web).get(f"/jobs/{job.id}").text


def test_review_sample_spreads_over_sources_and_strata(tmp_path):
    from gnfj import review

    db = DB(tmp_path / "r.db")
    db.upsert_listings([Listing("big", str(i), "C", f"Engineer {i}", "u") for i in range(50)]
                       + [Listing("small", str(i), "C", "Engineer", "u") for i in range(3)]
                       + [Listing("greenhouse", f"{b}:{i}", "C", "Engineer", "u")
                          for b in ("acme", "zeta") for i in range(10)])
    db.save_hits([("big", str(i), f"search{i % 2}", "us") for i in range(50)])
    picked = review.pick(db, "me@x", 12, seed=1)
    by: dict = {}
    for _, stratum in picked:
        by.setdefault(stratum.split(" | ")[0], []).append(stratum)
    assert {k: len(v) for k, v in by.items()} == {"big": 5, "greenhouse": 4, "small": 3}
    assert len({s.split(" | ")[1] for s in by["big"]}) == 2  # both searches
    assert len({s.split(" | ")[1] for s in by["greenhouse"]}) == 2  # both boards
    assert review.pick(db, "me@x", 12, seed=1) == picked  # the same seed, the same sample


def test_review_samples_record_their_rules_and_carry_on(tmp_path):
    from gnfj import review
    from gnfj.classify import RULES_VERSION

    db = DB(tmp_path / "v.db")
    db.upsert_listings([_listing(1, "Kotlin Engineer"), _listing(2)])
    db.save_preferences({"locations": "Denver", "skills": "Python"}, "me@x")
    first = review.draw(db, "me@x", 5, seed=3)
    s1 = db.active_sample("me@x")
    assert (s1["id"], s1["code_version"], s1["size"], s1["seed"]) == (first, RULES_VERSION, 5, 3)
    assert json.loads(s1["profile"])["skills"] == "Python"
    jobs = db.sample_jobs(first)
    assert len(jobs) == 2 and all(j["verdict"] for j in jobs)  # scored by its rules
    a = jobs[0]["job_id"]
    db.save_review(first, a, "weak", True, ["skills"], "")
    db.set_default_filters("remote=only", "me@x")  # not the Profile: same sample
    assert review.current(db, "me@x")["id"] == first
    db.save_preferences({**db.preferences("me@x"), "skills": "Kotlin"}, "me@x")
    s2 = review.current(db, "me@x")  # the rules changed: carried on with the same jobs
    assert s2["id"] != first and s2["continues"] == first and s2["seed"] == 3
    assert [j["job_id"] for j in db.sample_jobs(s2["id"])] == [j["job_id"] for j in jobs]
    assert any("skills: Kotlin" in j["pros"] for j in db.sample_jobs(s2["id"]))
    assert db.reviews(s2["id"]) == {} and db.reviews(first)[a]["should_be"] == "weak"
    done = db._exec("SELECT done_why FROM samples WHERE id = ?", (first,)).fetchone()
    assert done["done_why"] == "rules changed"
    third = review.draw(db, "me@x", 1)  # a new draw replaces it, kept
    assert db.active_sample("me@x")["id"] == third and len(db.sample_jobs(third)) == 1
    assert db._exec("SELECT done_why FROM samples WHERE id = ?",
                    (s2["id"],)).fetchone()["done_why"] == "replaced"
    assert review.progress(db, db.active_sample("me@x")) == (0, 1)


def test_sample_command_asks_before_replacing(tmp_path, monkeypatch, capsys):
    db_file = tmp_path / "s.db"
    cfg = tmp_path / "c.toml"
    cfg.write_text(f'db_path = "{db_file}"\n')
    db = DB(db_file)
    db.save_user("me@x", "h")
    db.upsert_listings([_listing(1), _listing(2)])
    monkeypatch.delenv("GNFJ_APP_DATABASE_URL", raising=False)
    monkeypatch.setattr("sys.argv", ["gnfj", "-c", str(cfg), "sample", "--size", "2"])
    main()
    assert "sample 1, 2 jobs" in capsys.readouterr().out
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    main()
    out = capsys.readouterr().out
    assert "0 of 2 reviewed." in out and "kept it" in out
    assert DB(db_file).active_sample("me@x")["id"] == 1
    monkeypatch.setattr("builtins.input", lambda prompt: "y")
    main()
    assert "sample 2" in capsys.readouterr().out


def test_review_tab(tmp_path, monkeypatch):
    from gnfj import review
    from gnfj.web import app as web

    monkeypatch.setattr(web, "db", DB(tmp_path / "w.db"))
    web.db.upsert_listings([_listing(1), _listing(2)])
    web.db.save_preferences({"locations": "Denver", "skills": "Kotlin"}, U)
    client = _signed_in(web)
    score_unscored(web.db)
    sample = review.draw(web.db, U, 2)
    assert client.get("/review").status_code == 404 and ">Review</a>" not in client.get("/").text
    web.db.set_feature(U, "review", True)
    page = client.get("/review").text
    assert ">Review</a>" in page and "Pending <span" in page and page.count("data-job=") == 2
    assert 'hx-disinherit="*"' in page  # else the job links swap the panel's body away
    assert 'data-sort="score"' in page and 'src="/ui/dist/review' in page
    sorted_page = client.get("/review", params={"sort": "-score"}).text
    assert ('aria-sort="descending"><button type="button" class="sort" data-sort="score"'
            in sorted_page)
    assert "/review/list?sort=-score" in sorted_page  # its reload keeps the order
    a, b = (j["job_id"] for j in web.db.sample_jobs(sample))
    panel = client.get(f"/jobs/{a}", headers={"hx-request": "1"}).text
    assert panel.index("— ") < panel.index('hx-post="/review/') < panel.index("<strong>Pros")
    r = client.post(f"/review/{a}", data={"should_be": "maybe", "bad_location": "on",
                                          "reasons": ["level", "nonsense"], "note": "too senior"})
    assert "Saved." in r.text and r.headers["HX-Trigger"] == "reviewed"
    got = web.db.reviews(sample)[a]
    assert (got["should_be"], got["bad_location"], got["reasons"], got["note"]) == (
        "maybe", 1, ["level"], "too senior")
    listed = client.get("/review/list").text
    assert listed.index("Reviewed") < listed.index('<span class="maybe">maybe</span> · '
                                                   '<span class="bad-location">bad location')
    assert listed.count('class="reviewed"') == 1 and listed.count('class="pending"') == 1
    assert "✓ reviewed" in client.get(f"/jobs/{a}", headers={"hx-request": "1"}).text
    assert "○ not reviewed yet" in client.get(f"/jobs/{b}", headers={"hx-request": "1"}).text
    r = client.post(f"/review/{b}", data={"note": "hm"})  # nothing picked: said, not saved
    assert "Pick what the verdict should be" in r.text and 'hx-post="/review/' in r.text
    assert b not in web.db.reviews(sample)
    assert "Its verdict is right" in r.text
    client.post(f"/review/{b}", data={"agree": "1", "should_be": "strong", "note": "fine"})
    verdict = web.db.job(b, U).verdict
    got = web.db.reviews(sample)[b]
    assert (got["should_be"], got["bad_location"], got["note"]) == (
        "" if verdict == "bad location" else verdict, int(verdict == "bad location"), "fine")
    r = client.post(f"/review/{b}", data={"dismiss": "1", "note": "can't tell"})
    assert "dismissed" in r.text and r.headers["HX-Trigger"] == "reviewed"
    assert web.db.reviews(sample)[b]["dismissed"] == 1
    listed = client.get("/review/list").text
    assert f'data-job="{b}"' not in listed and "1 dismissed" in listed
    current = web.db.job(b, U).level or "unspecified"
    other = "super-senior" if current != "super-senior" else "junior"
    assert f'<option value="{current}" selected>' in client.get(
        f"/jobs/{b}", headers={"hx-request": "1"}).text  # starts at its level
    client.post(f"/review/{b}", data={"should_be": "no", "level": other})  # reviewed after all
    got = web.db.reviews(sample)[b]
    assert (got["dismissed"], got["level"], got["reasons"]) == (0, other, ["level"])
    assert f'data-job="{b}"' in client.get("/review/list").text
    client.post("/preferences", data={"skills": "Rust"})  # a Profile change: carried on
    page = client.get("/review").text
    assert f"carrying on sample {sample}" in page
    assert "Reviewed <span class=\"muted small\">0" in page


def test_review_list_sorts_stably():
    from types import SimpleNamespace

    from gnfj.web.app import _sorted_rows

    rows = [{"job": SimpleNamespace(id=i, score=s, verdict=v)} for i, s, v in [
        (1, 40, "weak"), (2, 80, "strong"), (3, None, None), (4, 40, "bad location"),
        (5, 60, "maybe")]]
    ids = lambda sort: [r["job"].id for r in _sorted_rows(rows, sort)]  # noqa: E731
    assert ids("-score") == [2, 5, 1, 4, 3]  # ties keep their order; no score last
    assert ids("score") == [1, 4, 5, 2, 3]
    assert ids("-verdict") == [2, 5, 1, 4, 3]  # strong, maybe, weak, bad location
    assert ids("score,-verdict") == [1, 4, 5, 2, 3]  # by score; verdict breaks the 40s' tie
    assert ids("verdict,-score") == [4, 1, 5, 2, 3]
    assert ids("bogus") == [1, 2, 3, 4, 5]


def test_score_colour_is_its_band_whatever_the_verdict(tmp_path, monkeypatch):
    from gnfj.classify import band
    from gnfj.web import app as web

    assert [band(s) for s in (100, 75, 74, 55, 54, 35, 34, 0)] == [
        "strong", "strong", "maybe", "maybe", "weak", "weak", "no", "no"]
    monkeypatch.setattr(web, "db", DB(tmp_path / "c.db"))
    web.db.upsert_listings([_listing(1, "Senior Kotlin Engineer")])
    job = web.db.jobs()[0]
    scored = classify(_job(title="Senior Kotlin Engineer", location="Lima, Peru"), MATCH)
    assert scored.verdict == "bad location" and band(scored.score) != "no"
    web.db.save_score(job.id, scored, "rules", user=U)
    panel = _signed_in(web).get(f"/jobs/{job.id}", headers={"hx-request": "1"}).text
    assert (f'<strong class="{band(scored.score)}">{scored.score}</strong> · '
            '<strong class="bad-location">bad location</strong>') in panel


def test_review_this_from_the_job_list(tmp_path, monkeypatch):
    from gnfj import review
    from gnfj.web import app as web

    monkeypatch.setattr(web, "db", DB(tmp_path / "h.db"))
    web.db.upsert_listings([_listing(1), _listing(2)])
    web.db.save_preferences({"locations": "Denver", "skills": "Kotlin"}, U)
    client = _signed_in(web)
    score_unscored(web.db)
    a, b = sorted(j.id for j in web.db.jobs(user=U))
    panel = lambda i: client.get(f"/jobs/{i}", headers={"hx-request": "1"}).text  # noqa: E731
    assert "Review This" not in panel(a)  # the feature off: no button
    web.db.set_feature(U, "review", True)
    assert "Review This" in panel(a) and 'hx-post="/review/' not in panel(a).replace(
        f'hx-post="/review/{a}/add"', "")
    r = client.post(f"/review/{a}/add")  # no sample yet: one is started, with it
    assert 'id="review"' in r.text and f'hx-post="/review/{a}"' in r.text
    assert r.headers["HX-Trigger"] == "sampled"
    sample = web.db.active_sample(U)
    [added] = web.db.sample_jobs(sample["id"])
    assert added["job_id"] == a and added["stratum"].startswith(review.BY_HAND)
    assert added["verdict"]  # scored by the sample's rules
    assert "Review This" not in panel(a) and "Review This" in panel(b)
    assert f'hx-post="/review/{a}"' in panel(a)  # in the sample: its review box, here too
    client.post(f"/review/{b}/add")  # into the same sample
    assert [j["job_id"] for j in web.db.sample_jobs(sample["id"])] == [a, b]
    assert f'data-job="{b}"' in client.get("/review").text


def test_progress_line_off_a_terminal(capsys):
    from gnfj import cli

    show = cli.progress_line("scoring")
    for done in range(0, 201):
        show(done, 200)
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "scoring 0/200 (0%)" and lines[-1] == "scoring 200/200 (100%)"
    assert len(lines) == 11  # the start, then every 10%


def _counts_agree(db):
    """DB.counts gives what count_jobs, companies and counts_by_source give, under picked
    companies and sources (whole sources and boards) and other filters."""
    for picked in ({}, {"company": ["Acme"]}, {"source": ["hn"]},
                   {"company": ["Beta"], "source": ["workday:a_b"], "q": "dev"},
                   {"source": ["workday", "hn"], "hidden_company": ["Beta"]}):
        got = db.counts(**picked)
        assert got.total == db.count_jobs(**picked), picked
        assert got.companies == dict(db.companies(**{**picked, "company": []})), picked
        assert got.sources == db.counts_by_source(**{**picked, "source": []}), picked


def test_counts_in_one_query(tmp_path):
    db = DB(tmp_path / "t.db")
    db.upsert_listings([Listing("workday", "a_b:1", "Acme", "Backend Dev", "u"),
                        Listing("workday", "axb:2", "Beta", "Dev", "u"),
                        Listing("hn", "3", "Acme", "Analyst", "u"),
                        Listing("hn", "4", "Beta", "Dev", "u")])
    _counts_agree(db)


def test_icons_without_signing_in():
    from fastapi.testclient import TestClient

    from gnfj.web import app as web

    client = TestClient(web.app, follow_redirects=False)  # signed out: the sign-in page's too
    page = client.get("/login").text
    for href in ('href="/favicon.ico?v=', 'href="/ui/static/favicon-32.png?v=',
                 'rel="apple-touch-icon" href="/ui/static/apple-touch-icon.png?v='):
        assert href in page
    ico = client.get("/favicon.ico")
    assert ico.status_code == 200 and ico.headers["content-type"] == "image/x-icon"
    for name in ("favicon-32.png", "apple-touch-icon.png"):
        r = client.get(f"/ui/static/{name}")
        assert r.status_code == 200 and r.content.startswith(b"\x89PNG")


def test_application_sent_is_one_flag(tmp_path):
    """The job's flag applied (application sent) and its My Jobs entry sent (with
    the date) are one: setting either sets the other, and undoing either undoes both."""
    from gnfj.web import app as web

    client = _signed_in(web)
    web.db.upsert_listings([_listing(1)])
    job = web.db.jobs(user=U)[0]
    web.db.set_flag(job.id, "applied", True, user=U)  # from the job: into My Jobs, sent now
    [e] = web.db.applications(U)
    assert e["sent_at"] and web.db.sent_at(U, "t", "1") == e["sent_at"]
    panel = client.post(f"/jobs/{job.id}/flag",
                        data={"flag": "applied", "on": "1", "view": "stages"}).text
    assert 'aria-pressed="true"\n    title="Not sent after all">✓ Application sent' in panel
    assert f'{e["sent_at"]:%b %-d, %Y}' in panel and "Change date" in panel
    assert ">application sent</td>" in client.get(  # sent: not saved too
        "/jobs", params={"cols": "status", "include": "applied"}).text
    web.db.set_flag(job.id, "applied", False, user=U)  # off: un-sent, saved (in My Jobs)
    assert web.db.applications(U)[0]["sent_at"] is None
    assert web.db.job(job.id, U).flags == ["saved"]

    # From My Jobs: sent on a given day, and its job says so; Undo takes both back
    assert web.db.mark_sent(U, e["id"], "2026-11-21T12:00:00+00:00")
    assert web.db.job(job.id, U).flags == ["applied"]
    assert "Application sent Nov 21, 2026" in client.get("/applications").text
    # My Jobs: sent ones under Application Sent, the rest under Saved
    web.db.upsert_listings([_listing(2)])
    web.db.add_to_my_jobs(U, "t", "2")
    page = client.get("/applications").text
    saved, sent = page.split('<div id="panel-sent" hidden>')
    assert '<a href="#saved">Saved</a><a href="#sent">Application Sent</a>' in page
    other = next(a["id"] for a in web.db.applications(U) if a["id"] != e["id"])
    assert f'id="entry-{other}"' in saved and f'id="entry-{e["id"]}"' not in saved
    assert f'id="entry-{e["id"]}"' in sent and f'id="entry-{other}"' not in sent
    pop = 'href="u" target="_blank" rel="noopener" class="pop" title="Original posting">↗</a>'
    assert pop in sent and pop not in saved  # sent: its original posting, after its job
    undo = client.post(f"/applications/{e['id']}/unsent", follow_redirects=False)
    assert undo.headers["location"] == f"/applications#entry-{e['id']}"  # shows its tab
    assert next(a for a in web.db.applications(U) if a["id"] == e["id"])["sent_at"] is None
    assert web.db.job(job.id, U).saved
    assert client.post("/applications/999/unsent").status_code == 404


def test_choosing_the_date_an_application_was_sent():
    """A dialog asks when (sentdialog.ts): its date comes with Application sent on My Jobs,
    with Change date, and with a job's Application sent."""
    from gnfj.web import app as web

    client = _signed_in(web)
    web.db.upsert_listings([_listing(1)])
    job = web.db.jobs(user=U)[0]
    web.db.add_to_my_jobs(U, "t", "1")
    [e] = web.db.applications(U)
    page = client.get("/applications").text
    assert f'data-sent-action="/applications/{e["id"]}/sent"' in page
    assert '<dialog id="sent-dialog"' in page and 'src="/ui/dist/sentdialog' in page

    future = (datetime.now(UTC).date() + timedelta(days=3)).isoformat()
    bad = client.post(f"/applications/{e['id']}/sent", data={"sent_on": future})
    assert bad.status_code == 400 and "can&#39;t be in the future" in bad.text
    assert web.db.applications(U)[0]["sent_at"] is None

    client.post(f"/applications/{e['id']}/sent", data={"sent_on": "2026-11-21"})
    sent = web.db.applications(U)[0]["sent_at"]
    assert sent.date().isoformat() == "2026-11-21" and web.db.job(job.id, U).applied
    assert f'data-sent-action="/applications/{e["id"]}/sent-date"' in client.get(
        "/applications").text  # Change date

    # Change date from the job's panel: back to the page it was on
    moved = client.post(f"/applications/{e['id']}/sent-date", data={"sent_on": "2026-11-20"},
                        headers={"referer": "http://testserver/?age=7"}, follow_redirects=False)
    assert moved.headers["location"] == "/?age=7"
    assert web.db.applications(U)[0]["sent_at"].date().isoformat() == "2026-11-20"
    panel = client.post(f"/jobs/{job.id}/flag",
                        data={"flag": "applied", "on": "1", "view": "stages"}).text
    assert "data-asks-sent" not in panel and "Nov 20, 2026" in panel
    assert f'data-sent-action="/applications/{e["id"]}/sent-date"' in panel

    # A job's Application sent: on the day the dialog says
    web.db.set_flag(job.id, "applied", False, user=U)
    client.post(f"/jobs/{job.id}/flag",
                data={"flag": "applied", "on": "1", "sent_on": "2026-11-19"})
    assert web.db.applications(U)[0]["sent_at"].date().isoformat() == "2026-11-19"


def test_saved_tab_order():
    """Saved: entries with files or notes first, by their latest upload or note; then the
    rest, last saved first."""
    from gnfj.web import app as web

    for i in range(1, 5):
        web.db.upsert_listings([_listing(i)])
        web.db.add_to_my_jobs(U, "t", str(i))
    ids = {a["job_external_id"]: a["id"] for a in web.db.applications(U)}
    web.db.update_application(U, ids["1"], [("a.md", "text/markdown", b"a")])
    web.db.add_note(U, ids["2"], "a note, after 1's upload")
    entries = web.db.applications(U)
    entries = [{**a, "versions": [{**v, "saved_at": datetime(2026, 11, 20, tzinfo=UTC)}
                                  for v in a["versions"]]} for a in entries]
    order = [a["job_external_id"] for a in web._saved_order(entries)]
    assert order[:2] == ["2", "1"]  # the note is later than the upload
    assert order[2:] == [a["job_external_id"] for a in entries if a["id"] not in
                         (ids["1"], ids["2"])]  # the rest as they came
    web.db.mark_sent(U, ids["3"])
    assert "3" not in [a["job_external_id"] for a in web._saved_order(web.db.applications(U))]


def test_saved_tab_sorts_by_date_saved_date_posted_or_score():
    from gnfj.models import Job
    from gnfj.web import app as web

    client = _signed_in(web)
    for i in range(1, 4):
        web.db.upsert_listings([_listing(i)])
        web.db.add_to_my_jobs(U, "t", str(i))
    entries = web.db.applications(U)  # last saved first: 3, 2, 1
    ids = {a["job_external_id"]: a["job_id"] for a in entries}
    day = lambda d: datetime(2026, 11, d, tzinfo=UTC)  # noqa: E731
    job = lambda i, **kw: Job("t", str(i), "C", "T", "u", id=ids[str(i)], **kw)  # noqa: E731
    jobs = {ids["1"]: job(1, score=40, posted_at=day(9)),
            ids["2"]: job(2, score=90),  # no date
            ids["3"]: job(3, posted_at=day(1))}  # no score
    order = lambda sort: [a["job_external_id"] for a in web._saved_order(entries, sort, jobs)]  # noqa: E731
    assert order("saved") == ["3", "2", "1"]
    assert order("posted") == ["1", "3", "2"]  # newest first, none last
    assert order("score") == ["2", "1", "3"]  # highest first, none last
    page = client.get("/applications", params={"sort": "score"}).text
    assert '<strong aria-current="true">Score</strong>' in page
    assert '<a href="/applications?sort=posted#saved">Date posted</a>' in page
    assert '<a href="/applications#saved">Last worked on</a>' in page  # the default
    assert '<strong aria-current="true">Last worked on</strong>' in client.get(
        "/applications", params={"sort": "bogus"}).text


def test_my_jobs_entries_without_files_or_notes_are_one_line():
    from gnfj.web import app as web

    client = _signed_in(web)
    for i in (1, 2):
        web.db.upsert_listings([_listing(i)])
        web.db.add_to_my_jobs(U, "t", str(i))
    ids = {a["job_external_id"]: a["id"] for a in web.db.applications(U)}
    web.db.add_note(U, ids["1"], "a note")
    page = client.get("/applications").text
    assert f'<div class="resume-item" id="entry-{ids["1"]}">' in page  # a note: in full
    assert f'<details class="entry-compact" id="entry-{ids["2"]}">' in page  # nothing: one line
    name = next(a["name"] for a in web.db.applications(U) if a["id"] == ids["2"])
    assert f'aria-label="Edit {name}"' in page  # its Edit icon, opening the full entry
    compact = page[page.index(f'id="entry-{ids["2"]}"'):]
    assert compact.index('class="resume-item"') < compact.index("</details>")


def test_my_jobs_entries_show_their_job_in_brief():
    from gnfj import scoring
    from gnfj.web import app as web

    client = _signed_in(web)
    web.db.save_preferences({"locations": "Denver", "skills": "Kotlin\nKafka"}, U)
    web.db.upsert_listings([Listing("t", "1", "Acme", "Backend Engineer", "u",
                                    location="Denver, CO",
                                    description="Kotlin and Kafka in Denver. Hybrid.")])
    scoring.rescore_all(web.db, [U])
    web.db.add_to_my_jobs(U, "t", "1")
    job = web.db.jobs(user=U)[0]
    page = client.get("/applications").text
    at = page.index('class="job-brief')
    brief = page[at:page.index("</summary>", at)]  # a compact entry's (no files or notes)
    assert f">{job.score}</strong>" in brief and "Acme" in brief and "Denver, CO" in brief
    assert "Highlighted: Kotlin, Kafka, Denver" in brief  # as the job list's tooltip
    assert f"<div class=\"muted\">{job.summary}</div>" in brief
    # a compact entry's: in its one line, shown before it's opened
    compact = page[page.index('<details class="entry-compact"'):]
    assert compact.index('class="job-brief') < compact.index("</summary>")


def test_delete_a_my_jobs_entry():
    from gnfj.web import app as web

    client = _signed_in(web)
    for i in (1, 2):
        web.db.upsert_listings([_listing(i)])
    job = {j.external_id: j for j in web.db.jobs(user=U)}
    web.db.add_to_my_jobs(U, "t", "1")  # no files
    web.db.set_flag(job["1"].id, "saved", True, U)
    web.db.add_to_my_jobs(U, "t", "2")
    ids = {a["job_external_id"]: a["id"] for a in web.db.applications(U)}
    web.db.add_note(U, ids["2"], "kept")
    page = client.get("/applications").text
    assert f'data-delete="/applications/{ids["1"]}/delete"' in page  # one line: Delete
    assert f'data-delete="/applications/{ids["2"]}/delete"' not in page  # a note: none
    assert client.post(f"/applications/{ids['1']}/delete").status_code == 200
    assert [a["id"] for a in web.db.applications(U)] == [ids["2"]]
    assert web.db.job(job["1"].id, U).flags == []  # unsaved
    refused = client.post(f"/applications/{ids['2']}/delete")
    assert refused.status_code == 400 and "it stays" in refused.text
    assert client.post("/applications/999/delete").status_code == 404


def test_save_an_application_behind_a_plus_button():
    from gnfj.web import app as web

    client = _signed_in(web)
    page = client.get("/applications").text
    assert '<details class="add-application">' in page  # closed: just the + button
    assert 'aria-label="Save an application">+</summary>' in page
    bad = client.post("/applications", data={"name": "Acme"})  # no files: an error in it
    assert bad.status_code == 400 and '<details class="add-application" open>' in bad.text


def test_avoided_terms_cost_points():
    from dataclasses import replace

    m = replace(MATCH, skills=[*MATCH.skills, "Azure"], avoid=[".NET", "Azure", "ETL", "QA"])
    plain = classify(_job(description="Kotlin and Kafka."), m)
    titled = classify(_job(title="Senior .NET Developer", description="Kotlin and Kafka."), m)
    assert plain.score - titled.score == 20 and titled.cons[0] == "title has .NET (you avoid)"
    texted = classify(_job(description="Requirements\nKotlin and Kafka. Azure, ETL and QA."), m)
    assert plain.score - texted.score == 15  # 3 x 5, at most 15
    assert "requires Azure, ETL, QA (you avoid)" in texted.cons
    assert "Azure" not in " ".join(texted.pros)  # avoided: not one of your skills
    assert not any("(you avoid)" in c for c in classify(_job(description="dotnet qa"), m).cons)


def test_technology_you_dont_list_costs_points():
    from dataclasses import replace

    base = classify(_job(description="Kotlin and Kafka."), MATCH)
    more = classify(_job(description="You have:\nKotlin, Kafka, MongoDB, PySpark and Snowflake."),
                    MATCH)
    assert base.score - more.score == 9  # 3 technologies, 3 each
    assert "not among your skills: MongoDB, Spark, Snowflake" in more.cons
    # Yours under another of its names ("Postgres" for PostgreSQL): not counted
    m = replace(MATCH, skills=[*MATCH.skills, "Postgres"])
    assert not any("PostgreSQL" in c for c in classify(_job(description="PostgreSQL"), m).cons)
    many = " ".join(["MongoDB", "Snowflake", "Redshift", "Flink", "Airflow", "Hadoop", "Neo4j",
                     "Pulumi", "Jenkins", "Splunk"])
    assert base.score - classify(_job(description="Requirements\nKotlin and Kafka. " + many),
                                 MATCH).score == 24


def test_only_what_a_job_requires_costs_points():
    """Avoided terms and technologies not among your skills cost points under a requirements
    heading (or in the title); elsewhere, or offered with an alternative, they're only noted."""
    from dataclasses import replace

    m = replace(MATCH, skills=[*MATCH.skills, "React", "Postgres"], avoid=["MongoDB"])
    posting = (
        "About Us\nWe use MongoDB for analytics.\n\n"
        "What we are looking for\n"
        "Deep experience in a typed Node backend (NestJS or similar) on Postgres, and enough "
        "React/Next.js to ship the frontend.\nKotlin and Kafka.\n\n"
        "Bonus points\nReact Native, Terraform.\n\n"
        "Our Stack\nNext.js, React, NestJS, ArgoCD.\n"
    )
    job = classify(_job(description=posting), m)
    base = classify(_job(description="Requirements\nKotlin and Kafka. Postgres, React."), m)
    assert job.score == base.score
    assert not any(c.startswith(("not among", "requires")) for c in job.cons)
    assert job.cons[-1] == ("also mentions: MongoDB (you avoid), Next.js, React Native, "
                            "NestJS, Terraform…")
    # Named plainly under a requirements heading: costs points
    needed = classify(_job(description="Minimum qualifications:\n- NestJS\n- MongoDB"), m)
    assert "requires MongoDB (you avoid)" in needed.cons
    assert "not among your skills: NestJS" in needed.cons
    # In the title: required
    titled = classify(_job(title="Senior NestJS Engineer", description="Kotlin."), m)
    assert "not among your skills: NestJS" in titled.cons
    # No headings: only mentions
    assert not any(c.startswith("not among") for c in classify(
        _job(description="We use NestJS and ArgoCD."), m).cons)


def test_a_language_needed_above_your_level_costs_points():
    plain = classify(_job(description="Kotlin."), MATCH)
    russian = classify(_job(description="Kotlin. Fluent Russian required."), MATCH)
    assert plain.score - russian.score == 15
    assert "needs Russian; yours is intermediate" in russian.cons


def test_sales_and_support_engineers_arent_software_engineering():
    for title in ("Regional Sales Engineer, Germany", "Pre-Sales Engineer", "Support Engineer"):
        assert "role: software engineering" not in classify(_job(title=title), MATCH).pros
    assert "role: software engineering" in classify(_job(title="Solutions Engineer"), MATCH).pros


def test_avoid_on_the_preferences_page():
    from gnfj.web import app as web

    client = _signed_in(web)
    assert 'name="avoid"' in client.get("/preferences").text
    client.post("/preferences", data={"avoid": ".NET\n# not these\nAndroid"})
    assert web.db.match(U).avoid == [".NET", "Android"]


def test_rescore_only_recent_jobs(tmp_path, monkeypatch):
    import argparse

    from gnfj import cli, config, scoring

    db = DB(tmp_path / "t.db")
    now = datetime.now(UTC)
    db.upsert_listings([Listing("t", "new", "C", "T", "u", posted_at=now - timedelta(days=2)),
                        Listing("t", "old", "C", "T", "u", posted_at=now - timedelta(days=20))])
    db.save_preferences({"locations": "Denver", "skills": "Kotlin"}, "a@x")
    assert scoring.rescore_all(db, days=7) == 1  # the one posted 2 days ago
    assert scoring.rescore_all(db) == 2
    with pytest.raises(UserError, match="--days goes with --rescore"):
        cli._run(argparse.Namespace(cmd="score", days=7, rescore=False, user=None, limit=None),
                 config.Config(db_path=tmp_path / "t.db"))


def test_title_tooltip_lists_highlighted_terms():
    from gnfj.web import app as web

    client = _signed_in(web)
    web.db.save_preferences({"locations": "Denver", "skills": "Kotlin\nKafka"}, U)
    web.db.upsert_listings([Listing("t", "1", "Acme", "Backend Engineer", "u",
                                    description="Kotlin and Kafka in Denver. More Kotlin. kafka.")])
    page = client.get("/jobs").text
    job_id = web.db.jobs(user=U)[0].id
    # the full title, and where to ask for the rest when it's hovered
    assert (f'title="Backend Engineer" data-highlighted="/jobs/{job_id}/highlighted"'
            in page)
    assert client.get(f"/jobs/{job_id}/highlighted").text == "Kotlin, Kafka, Denver"  # each once
    assert client.get("/jobs/999999/highlighted").status_code == 404


def test_preferences_separate_scoring_from_the_job_list():
    from gnfj.web import app as web

    client = _signed_in(web)
    page = client.get("/preferences").text
    scoring, job_list = page.split('<span class="tab-group">Job list</span>')
    assert '<a href="#profile">Profile</a>' in scoring and '<a href="#home">Home</a>' in job_list
    profile = page[page.index('id="panel-profile"'):page.index('id="panel-home"')]
    assert 'name="skills"' in profile and 'name="home"' not in profile  # Home: the list's
    assert "they never change a score" in page
    saved = client.post("/preferences", data={"home": "Denver"}).text
    assert "Scores change" not in saved  # the job list's: no rescoring to wait for


def test_location_filter_kinds(tmp_path):
    """Location: any of Local (home places, on site or hybrid), Remote (open to the US) and
    Relocate (places you'd move to); none is All."""
    db = DB(tmp_path / "t.db")
    rules = {"locations": "Denver", "home": "Denver", "relocate": "Chicago", "skills": "Kotlin"}
    db.save_preferences(rules, "me@x")
    db.upsert_listings([_listing(i) for i in range(1, 5)])
    jobs = sorted(db.jobs(every=True), key=lambda j: j.id)
    for job, where in zip(jobs, ("Denver, CO", "Chicago, IL", "Remote, US", "Paris"),
                          strict=True):
        db.save_score(job.id, classify(_job(location=where, description="On site."),
                                       db.match("me@x")), "rules", user="me@x")
    ids = {j.id: n for n, j in zip("DCRP", jobs, strict=True)}

    def got(*kinds):
        return "".join(sorted(ids[j.id] for j in db.jobs(user="me@x", location=list(kinds),
                                                         every=True)))
    assert got("local") == "D" and got("relocate") == "C" and got("remote") == "R"
    assert got("local", "relocate") == "CD" and got() == "CDPR"
    assert db.jobs(user="me@x", every=True, location=["relocate"])[0].verdict != "bad location"


def test_location_checkboxes_saved_as_defaults():
    from gnfj.web import app as web

    client = _signed_in(web)
    web.db.save_preferences({**web.db.preferences(U), "relocate": "Lisbon"}, U)  # else off
    client.post("/preferences/default-filters", data={"loc": ["remote", "relocate"]})
    assert web.db.default_filters(user=U) == "loc=remote&loc=relocate"
    page = client.get("/").text
    assert 'name="loc" value="relocate" checked' in page and 'loc-all" checked' not in page
    assert "<th>Location</th><td>Remote, Relocate</td>" in client.get("/preferences").text


def test_workday_skips_a_posting_without_its_path():
    import httpx

    page = {"total": 2, "jobPostings": [{"title": "No path"}, {"externalPath": "/job/x/1"}]}

    def handler(req):
        if req.method == "POST":
            return httpx.Response(200, json=page)
        return httpx.Response(200, json={"jobPostingInfo": {
            "id": "abc", "jobReqId": "R1", "title": "Researcher", "location": "Remote, US",
            "jobDescription": "x", "externalUrl": "https://rand/job/1"}})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    cfg = {"sites": [{"url": "https://rand.wd5.myworkdayjobs.com/en-US/External",
                      "company": "RAND"}]}
    assert [li.external_id for li in workday.fetch(client, cfg)] == ["rand:R1"]


def test_throttle_tries_a_briefly_down_server_again():
    client, clock = throttled([httpx.Response(503), httpx.Response(502), httpx.Response(200)],
                              default=0)
    assert client.get("http://a.test").status_code == 200
    assert clock.slept == [5.0, 10.0]  # a longer pause each time
    client, _ = throttled([httpx.Response(503)] * 3, default=0)
    assert client.get("http://a.test").status_code == 503  # then its error is the caller's


def test_errors_hide_credentials_in_urls():
    req = httpx.Request("GET", "https://api.adzuna.com/v1/api/jobs/ca/search/4?app_id=61bb"
                        "&app_key=ad52&results_per_page=50&what=senior")
    e = httpx.HTTPStatusError("Server error '503' for url '" + str(req.url) + "'",
                              request=req, response=httpx.Response(503))
    text = sources.describe_error(e, 7)
    assert "61bb" not in text and "ad52" not in text
    assert "app_id=…&app_key=…&results_per_page=50&what=senior" in text
    assert text.endswith("kept the 7 listings before it")


# Personas and guests

def test_persona_role_steers_title_points():
    title = "Engineering Manager"
    manager = classify(_job(title), MatchConfig(locations=["Denver"], role="manager"))
    translator = classify(_job(title), MatchConfig(locations=["Denver"], role="translator"))
    assert "role: engineering management" in manager.pros
    assert manager.score > translator.score
    assert "role type not on your list" in translator.cons
    # A translator isn't docked for technologies; a programmer is
    text = "Requirements\nKubernetes and Terraform."
    assert not any("not among your skills" in c for c in classify(
        _job("Translator", description=text), MatchConfig(role="translator")).cons)
    assert any("not among your skills" in c for c in classify(
        _job("Developer", description=text), MatchConfig(role="programmer")).cons)


def test_persona_career_level_points():
    def score(title, career):
        return classify(_job(title), MatchConfig(locations=["Denver"], role="programmer",
                                                 career=career))
    base = classify(_job("Software Engineer"), MatchConfig(locations=["Denver"],
                                                           role="programmer")).score
    assert score("Senior Software Engineer", "senior").score == base + 10
    assert score("Staff Software Engineer", "senior").score == base  # one level off
    assert score("Senior Software Engineer", "intern").score == base - 20
    intern = score("Software Engineer Intern", "intern")
    assert intern.score == base + 10 + 10 and "title: internship" in intern.pros
    assert score("Software Engineer", "senior").score == base  # no level: no points


def test_no_persona_scores_as_before():
    m = MatchConfig(locations=["Denver"], skills=["Python"])
    job = _job("Translator", description="Python, freelance")
    assert classify(job, m) == classify(job, MatchConfig(locations=["Denver"], skills=["Python"],
                                                         role="", career=""))
    assert "contract / part-time" in classify(job, m).pros


GUEST_KEY = "test-secret"
VECTOR = ("eyJleHAiOjE3NjcyMjU2MDAsIm5vbmNlIjoiQUFBQUFBQUFBQUFBQUFBQUFBQUFBQSJ9"
          ".ILk6ePKVRHKiAs_XP_8vnyePDyGcDSfNnjRfIFK8CU0")  # the linking site's test vector


def _guest_token(exp, nonce="n1", key=GUEST_KEY):
    import base64
    import hashlib
    import hmac

    def b64(b):
        return base64.urlsafe_b64encode(b).rstrip(b"=").decode()
    payload = b64(json.dumps({"exp": exp, "nonce": nonce}).encode())
    return payload + "." + b64(hmac.new(key.encode(), payload.encode(), hashlib.sha256).digest())


def test_guest_link_signed_as_the_linking_site_does(monkeypatch, capsys):
    import time

    from gnfj.guests import link, sign, verify

    assert sign(GUEST_KEY, 1767225600, "AAAAAAAAAAAAAAAAAAAAAA") == VECTOR  # the linking site's
    monkeypatch.setenv("GNFJ_GUEST_KEY", GUEST_KEY)
    url = link("http://localhost:8002/", 5)
    assert url.startswith("http://localhost:8002/login/guest?t=")
    exp, nonce = verify(url.split("t=", 1)[1], GUEST_KEY, int(time.time()))
    assert 290 <= exp - time.time() <= 300 and len(nonce) >= 16
    main_args = ["gnfj", "guest-link", "--base", "http://x.example", "--minutes", "1"]
    monkeypatch.setattr("sys.argv", main_args)
    main()
    assert capsys.readouterr().out.startswith("http://x.example/login/guest?t=")
    monkeypatch.delenv("GNFJ_GUEST_KEY")
    with pytest.raises(UserError, match="GNFJ_GUEST_KEY"):
        link("http://localhost:8002")


def test_logs_stamp_each_line():
    import io

    from gnfj.cli import StampedLines

    out = io.StringIO()
    log = StampedLines(out)
    log.write("one\ntw")
    log.write("o\n")
    log.write("three\n\n")
    lines = out.getvalue().split("\n")
    stamp = r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d "
    assert [re.sub(stamp, "", line) for line in lines] == ["one", "two", "three", "", ""]
    assert all(re.match(stamp, line) for line in lines[:4])  # each, the empty one too


def test_relocate_off_without_places_to_relocate_to():
    from gnfj.web import app as web

    web.db.upsert_listings([_listing(1)])
    client = _signed_in(web)
    box = re.compile(r'<label([^>]*)><input type="checkbox" name="loc" value="relocate"([^>]*)>')
    label, attrs = box.search(client.get("/", params={"loc": "relocate"}).text).groups()
    assert 'class="disabled"' in label and "disabled" in attrs and "checked" not in attrs
    assert client.get("/jobs", params={"loc": "relocate"}).text.count("<tr data-job=") == 1
    web.db.save_preferences({**web.db.preferences(U), "relocate": "Lisbon"}, U)
    label, attrs = box.search(client.get("/", params={"loc": "relocate"}).text).groups()
    assert "disabled" not in label + attrs and "checked" in attrs


def _tiny_places(monkeypatch):
    """A few places for places.suggest: Boulder's area, two Auroras, a St. and a Fort, and
    Naples in Florida and in Italy."""
    from gnfj.personas import places
    from gnfj.personas.places import City

    def town(name, country, region, lat, lon, pop, ascii=None):
        return City(name, ascii or name, country, region, lat, lon, pop)
    towns = [town("Boulder", "US", "CO", 40.015, -105.27, 108000),
             town("Louisville", "US", "CO", 39.978, -105.132, 21000),
             town("Denver", "US", "CO", 39.739, -104.985, 715000),  # 24 miles
             town("Aurora", "US", "CO", 39.729, -104.832, 390000),
             town("Fort Collins", "US", "CO", 40.585, -105.084, 170000),  # 41
             town("Colorado Springs", "US", "CO", 38.834, -104.821, 480000),  # 80
             town("Aurora", "US", "IL", 41.761, -88.32, 180000),
             town("St. Charles", "US", "IL", 41.914, -88.309, 33000),
             town("Louisville", "US", "KY", 38.254, -85.759, 620000),
             town("Naples", "US", "FL", 26.142, -81.795, 19000),
             town("Naples", "IT", "04", 40.852, 14.268, 909000),
             town("Pozzuoli", "IT", "04", 40.846, 14.093, 80000),
             town("Zürich", "CH", "ZH", 47.367, 8.55, 415000, ascii="Zuerich"),
             town("Portland", "US", "OR", 45.523, -122.676, 650000),
             town("Beaverton", "US", "OR", 45.487, -122.804, 97000),  # Portland's: 7 miles
             town("Eugene", "US", "OR", 44.052, -123.087, 177000),
             town("Medford", "US", "OR", 42.327, -122.876, 85000),
             town("Oregon", "US", "OH", 41.644, -83.487, 20000),  # a town in Ohio
             town("Burlington", "US", "VT", 44.476, -73.212, 45000),
             town("Middlebury (village)", "US", "VT", 44.015, -73.167, 6000)]
    monkeypatch.setattr(places, "cities", lambda: towns)
    monkeypatch.setattr(places, "zips", lambda: {"80027": places.Zip("CO", 39.95, -105.15)})
    monkeypatch.setattr(places, "countries", lambda: {"US": "United States", "IT": "Italy",
                                                      "CH": "Switzerland"})
    monkeypatch.setattr(places, "regions", lambda: {("IT", "04"): "Campania",
                                                    ("CH", "ZH"): "Zurich"})
    for cached in ("_by_name", "_country_codes", "resolve", "region"):
        monkeypatch.setattr(places, cached, getattr(places, cached).__wrapped__)


def test_places_suggested_for_zips_and_cities(monkeypatch):
    from gnfj.personas.places import suggest

    _tiny_places(monkeypatch)
    near_80027 = ["Louisville, CO", "Boulder, CO", "Denver, CO", "Aurora, CO",  # nearest first,
                  "Fort Collins, CO", "Ft. Collins, CO", "Colorado"]  # with states; then it
    assert suggest("80027") == near_80027  # Colorado Springs: 80 miles, out
    assert suggest("80027-1234") == near_80027
    assert suggest("boulder, co")[:2] == ["Boulder, CO", "Louisville, CO"]
    assert suggest("Boulder Colorado") == suggest("Boulder")
    assert suggest("Aurora")[0] == "Aurora, CO" and "Denver, CO" not in suggest("Aurora, IL")
    il = suggest("Aurora IL")
    assert il[0] == "Aurora, IL" and "St. Charles, IL" in il and "Saint Charles, IL" in il
    assert il[-1] == "Illinois"
    assert suggest("Louisville")[0] == "Louisville, KY"
    assert "Boulder, CO" not in suggest("Louisville")
    # Anything else kept as typed; several, a line each or ;-separated; no repeats
    assert suggest("Costa Rica\n\n  Narnia ; 99999") == ["Costa Rica", "Narnia", "99999"]
    assert suggest("Colorado")[:3] == ["Colorado", "Denver, CO", "Colorado Springs, CO"]
    boulder = suggest("Boulder")
    assert suggest("Boulder\nDenver; Remote") == [  # Denver's all there already
        *boulder, *[n for n in suggest("Denver") if n not in boulder], "Remote"]
    both = suggest("Boulder\nAurora, IL")
    assert len(both) == len(set(both)) and both[-1] == "Illinois"
    # Elsewhere only with the country, its name or code; a US state first; accents aside
    assert suggest("Naples") == ["Naples, FL", "Florida"] == suggest("Naples FL")
    italy = ["Naples, Italy", "Pozzuoli, Italy", "Campania"]
    assert suggest("naples italy") == italy == suggest("Naples, IT")
    assert suggest("Zurich Switzerland") == ["Zürich, Switzerland", "Zurich, Switzerland",
                                             "Zuerich, Switzerland", "Zurich"]  # its region
    assert suggest("Naples Narnia") == ["Naples Narnia"]
    # A state's name alone, or several: each state, then its largest metro areas
    states = ["Oregon", "Portland, OR", "Eugene, OR", "Medford, OR",  # not Beaverton
              "Vermont", "Burlington, VT", "Middlebury (village), VT", "Middlebury, VT"]
    assert suggest("oregon vermont") == states == suggest("Oregon\nVermont")
    assert suggest("Oregon, Vermont") == states == suggest("oregon and vermont")
    assert suggest("Oregon OH")[0] == "Oregon, OH" and "Ohio" in suggest("Oregon OH")


def test_preferences_places_have_lookup(monkeypatch):
    from fastapi.testclient import TestClient

    from gnfj.web import app as web

    _tiny_places(monkeypatch)
    client = _signed_in(web)
    page = client.get("/preferences").text
    for name in ("home", "preferred_locations", "locations", "relocate"):
        box = page.index(f'<textarea name="{name}"')
        assert page.index('class="lookup-places"', box) < page.index("<textarea", box + 1), name
    assert page.count('class="places-field"') == 4 and page.count('id="places-help"') == 1
    assert client.post("/preferences/places", data={"location": "80027"}).json()[
        "places"][:2] == ["Louisville, CO", "Boulder, CO"]
    signed_out = TestClient(web.app, follow_redirects=False)
    assert signed_out.post("/preferences/places", data={"location": "80027"}).status_code == 303


def test_guest_form_lookup_needs_a_live_ticket(monkeypatch):
    import time

    from fastapi.testclient import TestClient

    from gnfj.web import app as web

    _tiny_places(monkeypatch)
    monkeypatch.setenv("GNFJ_GUEST_KEY", GUEST_KEY)
    monkeypatch.setenv("GNFJ_GUEST_RETURN_URL", "https://example.com/portfolio")
    client = TestClient(web.app, follow_redirects=False)
    link = client.get("/login/guest", params={"t": _guest_token(int(time.time()) + 60)})
    page = client.get(link.headers["location"]).text
    assert 'textarea name="location"' in page and "Lookup</button>" in page
    assert 'popovertarget="places-help"' in page and 'id="places-help"' in page
    assert 'textarea name="relocate"' in page and page.count('class="places-field"') == 2
    ticket = re.search(r'name="ticket" value="([^"]+)"', page)[1]
    assert client.post("/login/guest/places", data={"ticket": "nope", "location": "80027"}
                       ).status_code == 403
    r = client.post("/login/guest/places", data={"ticket": ticket, "location": "80027"})
    assert r.json()["places"][:2] == ["Louisville, CO", "Boulder, CO"]
    form = {"ticket": ticket, "name": "Ada", "role": "programmer", "career": "senior",
            "location": "Louisville\r\n\r\n Boulder \nColorado",  # the list, edited
            "relocate": " Naples \n\nCampania\n"}
    assert client.post("/login/guest", data=form).status_code == 200  # the ticket still good
    for _ in range(500):  # till the setup's done
        if client.get("/login/guest/setup", params={"ticket": ticket}).headers.get("HX-Redirect"):
            break
        time.sleep(0.01)
    (user,) = [u for u in web.db.user_names() if u.startswith("guest-")]
    prefs = web.db.preferences(user)
    assert prefs["locations"] == prefs["home"] == "Louisville\nBoulder\nColorado"
    assert prefs["relocate"] == "Naples\nCampania"  # so the Location filter has Relocate
    assert web.db.guest_logins()[0]["location"] == "Louisville\nBoulder\nColorado"


def test_sign_in_password_has_an_eye():
    from fastapi.testclient import TestClient

    from gnfj.web import app as web

    page = TestClient(web.app).get("/login").text  # signed out: public
    assert 'class="reveal" aria-label="Show password" aria-pressed="false" hidden' in page
    assert 'src="/ui/dist/login' in page and 'type="password" name="password"' in page


def test_places_matched_by_where_they_are():
    """By name, checked against where a location part is (its ZIP code, state or the city
    after it), and by distance; a name alone (no state) is an incomplete match."""
    def pros(loc, **lists):
        return classify(_job("Dev", location=loc), MatchConfig(**lists)).pros

    near_denver = {"locations": ["Glendale", "Louisville"], "home": ["Glendale"]}
    heights = "Richmond, Virginia, USA, 23223; Glendale Heights, Illinois, USA, 60139"
    r = classify(_job("Dev", location=heights), MatchConfig(**near_denver))
    assert r.verdict == "bad location" and not r.home  # Illinois's, not Denver's Glendale
    assert pros("Glendale, Denver", **near_denver)[:2] == [
        "location: Glendale, in “Glendale, Denver”", "On-Site: Glendale, in “Glendale, Denver”"]
    assert pros("Glendale", **near_denver)[:2] == [  # where? no state: incomplete
        "location: Glendale (no state given)", "On-Site: Glendale (no state given)"]
    assert pros("Broomfield, CO 80020", locations=["Louisville"])[0] == (  # not named: near
        "location: near Louisville (5 miles), in “Broomfield, CO 80020”")
    assert pros("Pueblo, CO", locations=["Denver", "Colorado"])[0] == (
        "location: Colorado, in “Pueblo, CO”")  # in a state the list names whole
    assert pros("Raleigh, NC | Austin, TX", relocate=["Raleigh"])[0] == (
        "location: Raleigh (relocate), in “Raleigh, NC”")
    # A top choice: +10, or +5 when the location doesn't say which Glendale
    top = MatchConfig(preferred_locations=["Glendale"], locations=["Colorado"])
    full = classify(_job("Dev", location="Glendale, CO"), top)
    half = classify(_job("Dev", location="Glendale"), top)
    assert full.score - half.score == 5
    assert half.pros[0] == "location: Glendale (top choice, no state given)"


def test_location_parts_resolved():
    from gnfj.personas.places import resolve

    def where(part):
        r = resolve(part)
        return r and (r.name, sorted(r.states), sorted(r.countries), r.exact, len(r.points))
    assert where("Glendale Heights, Illinois, USA, 60139") == (
        "Glendale Heights", ["IL"], ["US"], True, 1)  # by its ZIP code
    assert where("CO-Denver") == where("Denver, Colorado") == where("Denver CO") == (
        "Denver", ["CO"], ["US"], True, 1)
    assert where("Colorado")[1:4] == where("Colorado, US")[1:4] == (["CO"], ["US"], True)
    assert where("IL, Chicago")[:2] == ("Chicago", ["IL"])
    assert where("Superior, Boulder County")[:4] == ("Superior", ["CO"], ["US"], True)
    assert where("Englewood, Bergen County")[1] == ["NJ"]  # not Englewood, CO
    assert where("Garden Plain, Sedgwick County")[1] == ["CO", "KS"]  # either
    assert where("Glendale, Denver")[:4] == ("Glendale", ["CO"], ["US"], True)
    assert where("Montbello, Denver")[:4] == ("Denver", ["CO"], ["US"], True)  # in Denver
    assert where("Glendale")[3] is False  # several Glendales
    assert where("Monument, Central London")[3] is False  # "Central London": not Monument, CO
    assert where("Naples, Italy")[2:4] == (["IT"], True)
    assert where("Remote") is None


def test_place_matching_precision():
    """What the measure (tools/place_matches.py) found: places elsewhere not taken for yours,
    nor unknown foreign places for an entry that says its state."""
    def match(loc, **lists):
        r = classify(_job("Dev", location=loc), MatchConfig(**lists))
        return [p for p in r.pros if p.startswith("location")][:1]
    co = {"locations": ["Colorado", "Denver, CO", "Windsor, CO", "Greeley"]}
    assert match("Denver City, TX", **co) == []
    assert match("Garden Plain, Sedgwick County", **co) == []  # Kansas's or Colorado's
    assert match("La Junta, Otero County", **co) == [
        "location: Colorado, in “La Junta, Otero County”"]
    assert match("Windsor, Windsor & Maidenhead", **co) == []  # its state said: not this one
    assert match("Windsor", **co) == ["location: Windsor, CO (no state given)"]
    assert match("Montbello, Denver", **co) == ["location: Denver, CO, in “Montbello, Denver”"]
    assert match("Ontario, Canada", relocate=["Ontario"]) == [
        "location: Ontario (relocate), in “Ontario, Canada”"]  # the province, by its name


def test_frozen_at_renamed_sent_at_in_a_database_from_before(tmp_path):
    db = DB(tmp_path / "t.db")
    with db._tx():  # as it was
        db._exec("ALTER TABLE applications RENAME COLUMN sent_at TO frozen_at")
        db._exec("INSERT INTO applications (email, name, saved_at, frozen_at) VALUES "
                 "('u', 'Acme', '2026-11-19T00:00:00+00:00', '2026-11-20T00:00:00+00:00')")
    again = DB(tmp_path / "t.db")  # connecting renames it, keeping what's there
    assert "frozen_at" not in again._columns("applications")
    assert again.applications("u")[0]["sent_at"].date().isoformat() == "2026-11-20"
    assert "sent_at" in DB(tmp_path / "t.db")._columns("applications")  # and only once


def test_download_a_jobs_folder():
    import io
    import zipfile

    from gnfj.web import app as web

    client = _signed_in(web)
    listing = _listing(7)
    listing.company, listing.url, listing.location = "Acme/Co", "https://example.com/7", "Denver"
    listing.description = "  Build things.\n"
    web.db.upsert_listings([listing])
    job = web.db.jobs()[0]
    panel = client.get(f"/jobs/{job.id}", headers={"hx-request": "1"}).text
    assert f'href="/jobs/{job.id}/folder.zip" download' in panel
    assert "Download to Jobs Folder" in panel and "data-downloaded-on" not in panel
    posting = ("Backend Engineer — Acme/Co\nhttps://example.com/7\nDenver\n\nBuild things.\n")
    z = client.get(f"/jobs/{job.id}/folder.zip")  # the folder, as start-application writes it
    assert z.headers["content-type"] == "application/zip"
    name = "Acme-Co - Backend Engineer"  # Company - Role
    assert quote(f"{name}.zip") in z.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(z.content)) as f:
        assert sorted(f.namelist()) == [f"{name}/{name} Job Posting.txt", f"{name}/gnfj.json"]
        assert f.read(f"{name}/{name} Job Posting.txt").decode() == posting
        assert f.read(f"{name}/gnfj.json").decode() == (
            '{"job_source": "t", "job_external_id": "7"}\n')
    assert client.get("/jobs/999/folder.zip").status_code == 404
    # Logged (who, when); the stage shows it as done, with the day, for the dialog asking
    # before downloading again (folderdialog.ts)
    at = web.db.folder_downloaded_at(U, job.source, job.external_id)
    assert at and web.db.folder_downloaded_at("other@example.com", job.source,
                                              job.external_id) is None
    panel = client.get(f"/jobs/{job.id}", headers={"hx-request": "1"}).text
    assert 'class="stage folder-stage done"' in panel
    assert f'data-downloaded-on="{at.strftime("%b %-d, %Y")}"' in panel
    assert '<dialog id="folder-dialog"' in client.get(f"/jobs/{job.id}").text
    web.db.delete_user(U)  # with the user's other things
    assert web.db.folder_downloaded_at(U, job.source, job.external_id) is None


def test_a_jobs_stages():
    """Put posting in My Jobs, Download to Jobs Folder, Application sent: each its own button,
    in no order; the posting's done once the job's My Jobs entry has files (saving the job
    puts it there, and the panel's stages say so at once)."""
    from gnfj.web import app as web

    client = _signed_in(web)
    web.db.upsert_listings([_listing(7)])
    job = web.db.jobs()[0]
    panel = client.get(f"/jobs/{job.id}", headers={"hx-request": "1"}).text
    assert f'id="stages-{job.id}"' in panel and 'popovertarget="folder-help-' in panel
    assert "○ Put posting in My Jobs" in panel and "○ Application sent" in panel
    assert panel.index("Put posting in My Jobs") < panel.index("Download to Jobs Folder")
    assert "job-steps" not in panel  # no follow-up question
    r = client.post(f"/jobs/{job.id}/steps", data={"other": "true"}).text
    assert "Saved in My Jobs →</a>" in r and f'href="/jobs/{job.id}/my-jobs"' in r
    # Its ✓ unsaves, as the save toggle atop the panel does
    assert 'class="tick" title="Unsave this job"' in r and f'hx-target="#save-panel-{job.id}"' in r
    assert f'id="save-panel-{job.id}"' in r and f'id="save-row-{job.id}"' in r  # its toggles
    [e] = web.db.applications(U)
    assert e["versions"][0]["files"] == ["C - Backend Engineer Job Posting.txt"]  # no gnfj.json
    assert web.db.job(job.id, U).saved
    # Saving puts it there too, once: done
    web.db.upsert_listings([_listing(8)])
    other = next(j for j in web.db.jobs() if j.id != job.id)
    r = client.post(f"/jobs/{other.id}/flag", data={"flag": "saved", "on": "1", "view": "save",
                                                     "where": "panel"}).text
    assert f'id="stages-{other.id}" class="job-stages" hx-swap-oob="true"' in r
    assert "Saved in My Jobs →</a>" in r  # the panel's stages, at once
    assert "Saved in My Jobs →</a>" in client.get(f"/jobs/{other.id}").text
    r = client.post(f"/jobs/{other.id}/flag", data={"flag": "saved", "on": "", "view": "save",
                                                     "where": "row"}).text
    assert "stages-" not in r  # no panel shown: no stages
    client.post(f"/jobs/{other.id}/flag", data={"flag": "saved", "on": "1", "view": "save"})
    r = client.post(f"/jobs/{other.id}/flag", data={"flag": "saved", "on": "", "view": "save",
                                                     "where": "panel"}).text  # its ✓
    assert "○ Put posting in My Jobs" in r and not web.db.job(other.id, U).saved


def test_application_sent_is_in_my_jobs_not_saved():
    """Application sent puts the job in My Jobs, with its posting, from the job or from My
    Jobs, and it's no longer saved (one or the other); saving a sent job leaves it sent. A
    sent job's row shows a paper airplane instead of the bookmark."""
    from gnfj.web import app as web

    client = _signed_in(web)
    web.db.upsert_listings([_listing(1), _listing(2)])
    one, two = web.db.jobs(user=U)
    client.post(f"/jobs/{one.id}/flag", data={"flag": "applied", "on": "1", "view": "stages",
                                               "sent_on": "2026-12-01"})
    assert web.db.job(one.id, U).flags == ["applied"]
    web.db.set_flag(one.id, "saved", True, U)
    assert web.db.job(one.id, U).flags == ["applied"]
    assert web.db.posting_in_my_jobs(U, one.source, one.external_id)
    web.db.add_to_my_jobs(U, two.source, two.external_id)  # an entry, its job not saved
    entry = web.db.my_jobs_entry(U, two.source, two.external_id)
    web.db.set_flag(two.id, "saved", True, U)
    web.db.mark_sent(U, entry)
    assert web.db.job(two.id, U).flags == ["applied"]
    rows = client.get("/jobs", params={"include": "applied"}).text
    assert rows.count('class="sent-plane"') == 2 and 'title="Application sent"' in rows
    panel = client.get(f"/jobs/{one.id}", headers={"hx-request": "1"}).text
    assert "sent-plane" not in panel  # the panel keeps its bookmark


def test_saved_and_sent_move_to_my_jobs(tmp_path):
    """Saved and applied were job_statuses' columns; they're the job's My Jobs entry now.
    Once, when the database opens: jobs flagged either without an entry get one, sent if
    applied; later changes aren't undone by the old columns."""
    path = tmp_path / "t.db"
    db = DB(path)
    db.upsert_listings([_listing(1), _listing(2), _listing(3)])
    saved, sent, both = sorted(j.id for j in db.jobs())
    for job, s_, a in ((saved, 1, 0), (sent, 0, 1), (both, 1, 1)):  # as before: the columns
        db.conn.execute("INSERT INTO job_statuses (email, job_id, status, saved, applied) "
                        "VALUES (?, ?, 'new', ?, ?)", (U, job, s_, a))
    db.conn.execute("DELETE FROM sync_state WHERE name = 'flags_in_my_jobs'")
    db.conn.commit()
    db = DB(path)
    assert [db.job(j, U).flags for j in (saved, sent, both)] == [["saved"], ["applied"],
                                                                  ["applied"]]
    assert len(db.applications(U)) == 3
    db.set_flag(saved, "saved", False, U)
    assert DB(path).job(saved, U).flags == []  # once only

def test_a_guest_has_no_posting_stage(monkeypatch):
    from gnfj.web import app as web

    web.db.upsert_listings([_listing(1, "Spanish Translator")])
    guest, _ = _guest_client(web, monkeypatch)
    (email,) = [u for u in web.db.user_names() if u.startswith("guest-")]
    job = web.db.jobs(user=email, every=True)[0]
    panel = guest.get(f"/jobs/{job.id}", headers={"hx-request": "1"}).text
    assert "Download to Jobs Folder" in panel and "Put posting in My Jobs" not in panel
    assert guest.post(f"/jobs/{job.id}/steps").status_code == 403
    assert web.db.applications(email) == []


def test_guest_token_check():
    from gnfj.guests import verify

    now = 1767225600
    assert verify(VECTOR, GUEST_KEY, now) == (now, "AAAAAAAAAAAAAAAAAAAAAA")
    assert verify(VECTOR, GUEST_KEY, now + 10)  # clock skew
    assert verify(VECTOR, GUEST_KEY, now + 11) is None  # expired
    assert verify(VECTOR, "other", now) is None
    assert verify(VECTOR, "", now) is None  # guest access off
    for i in (0, 30, VECTOR.index(".") + 1, len(VECTOR) - 1):  # one character changed
        c = "A" if VECTOR[i] != "A" else "B"
        assert verify(VECTOR[:i] + c + VECTOR[i + 1:], GUEST_KEY, now) is None, i
    for bad in ("", ".", "abc", "a.b.c", VECTOR + "é", _guest_token("soon")):
        assert verify(bad, GUEST_KEY, now) is None, bad


def _guest_client(web, monkeypatch, nonce="n1"):
    """A client signed in as a new guest, through a guest link and its form."""
    import time

    from fastapi.testclient import TestClient

    monkeypatch.setenv("GNFJ_GUEST_KEY", GUEST_KEY)
    monkeypatch.setenv("GNFJ_GUEST_RETURN_URL", "https://example.com/portfolio")
    client = TestClient(web.app, follow_redirects=False)
    link = client.get("/login/guest", params={"t": _guest_token(int(time.time()) + 60, nonce)})
    assert link.status_code == 303  # used up; on to the form by its ticket
    for _ in range(2):  # which loads again (a refresh, Back) till the form is sent
        page = client.get(link.headers["location"])
        assert page.status_code == 200 and "deleted after 24 hours" in page.text
    ticket = re.search(r'name="ticket" value="([^"]+)"', page.text)[1]
    assert link.headers["location"] == f"/login/guest?ticket={ticket}"
    form = {"ticket": ticket, "name": "  Ada   Lovelace ", "role": "translator",
            "career": "senior", "location": "Denver", "language": ["Spanish", "Klingon"]}
    assert client.post("/login/guest", data={**form, "name": " "}).status_code == 400
    r = client.post("/login/guest", data=form)
    assert r.status_code == 200 and "Setting up your account" in r.text, r.text
    assert client.get(link.headers["location"]).status_code == 403  # the form's sent: done
    asks = f'hx-get="/login/guest/setup?ticket={ticket}" hx-trigger="load delay:1s"'
    assert asks in r.text  # the setup page asks how it's going
    for _ in range(500):  # till the setup's done (a thread)
        r = client.get("/login/guest/setup", params={"ticket": ticket})
        if r.headers.get("HX-Redirect"):
            break
        assert re.search(r"(Starting|Step \d of \d: [A-Z][a-z ]+)", r.text), r.text
        time.sleep(0.01)
    assert r.headers["HX-Redirect"] == "/" and "gnfj_session" in client.cookies
    gone = client.get("/login/guest/setup", params={"ticket": ticket})  # told once
    assert "didn't work" in gone.text and "hx-get" not in gone.text
    return client, ticket


def test_guest_setup_shows_its_steps():
    from gnfj.web.app import GuestSetup

    setup = GuestSetup()
    assert setup.shown()["text"] == "Starting" and setup.shown()["percent"] == 0
    setup.say(3, 3, "Scoring them for you", 150, 300)
    shown = setup.shown()
    assert (shown["step"], shown["of"], shown["done"], shown["total"]) == (3, 3, 150, 300)
    assert shown["percent"] == 83  # two steps done, half the third


def test_guest_sign_in(monkeypatch):
    from gnfj.web import app as web

    web.db.upsert_listings([_listing(1, "Spanish Translator")])
    client, ticket = _guest_client(web, monkeypatch)
    page = client.get("/").text
    assert "Ada Lovelace" in page and 'href="/admin' not in page
    (guest,) = [u for u in web.db.user_names() if u.startswith("guest-")]
    prefs = web.db.preferences(guest)
    assert prefs["persona_role"] == "translator" and prefs["languages"] == "Spanish: fluent"
    assert prefs["locations"] == "Denver"
    assert web.db.job(web.db.jobs(user=guest, every=True)[0].id, guest).score is not None
    # The ticket and the link work once
    again = client.post("/login/guest", data={"ticket": ticket, "name": "X", "role": "analyst",
                                              "career": "junior"})
    assert again.status_code == 403
    log = web.db.guest_logins()
    assert [(g["name"], g["role"], g["location"], g["email"]) for g in log] == [
        ("Ada Lovelace", "translator", "Denver", guest)]


def test_guest_link_used_or_bad(monkeypatch):
    import time

    from fastapi.testclient import TestClient

    from gnfj.web import app as web

    monkeypatch.setenv("GNFJ_GUEST_KEY", GUEST_KEY)
    monkeypatch.setenv("GNFJ_GUEST_RETURN_URL", "https://example.com/portfolio")
    client = TestClient(web.app)
    token = _guest_token(int(time.time()) + 60)
    assert client.get("/login/guest", params={"t": token}).status_code == 200
    used = client.get("/login/guest", params={"t": token})
    assert used.status_code == 403 and "https://example.com/portfolio" in used.text
    assert client.get("/login/guest", params={"t": "junk"}).status_code == 403
    monkeypatch.delenv("GNFJ_GUEST_RETURN_URL")  # either unset: off
    off = client.get("/login/guest", params={"t": _guest_token(int(time.time()) + 60, "n2")})
    assert off.status_code == 403 and "Go back" not in off.text
    monkeypatch.setenv("GNFJ_GUEST_RETURN_URL", "https://example.com/portfolio")
    monkeypatch.delenv("GNFJ_GUEST_KEY")
    off = client.get("/login/guest", params={"t": _guest_token(int(time.time()) + 60, "n3")})
    assert off.status_code == 403


def test_guests_kept_apart_and_limited(monkeypatch):
    from gnfj.web import app as web

    a, _ = _guest_client(web, monkeypatch, "n1")
    b, _ = _guest_client(web, monkeypatch, "n2")
    a.post("/preferences", data={"skills": "Klingon opera"})
    guests_ = [u for u in web.db.user_names() if u.startswith("guest-")]
    assert len(guests_) == 2
    assert sorted(web.db.preferences(u)["skills"] == "Klingon opera" for u in guests_) == [
        False, True]
    for path in ("/admin", "/resumes", "/review", "/sources",
                 "/sources/adzuna", "/feedback", "/howto/import"):
        assert a.get(path).status_code == 403, path
    for path in ("/fetch", "/score", "/resumes", "/applications", "/applications/1/update"):
        assert a.post(path).status_code == 403, path  # no files
    my_jobs = a.get("/applications")  # their saved jobs, notes and dates, without files
    assert my_jobs.status_code == 200 and 'action="/applications"' not in my_jobs.text
    assert 'href="/applications"' in a.get("/").text  # in their nav bar
    assert a.post("/api/listings", json=[]).status_code == 403
    assert a.post("/feedback", data={"message": "hi", "page": "/"}).status_code == 200
    assert a.get("/preferences").status_code == 200
    assert a.post("/preferences", data={"persona_role": "wizard"}).text.count(
        "Choose a role") == 1


def test_guests_save_jobs_into_my_jobs(monkeypatch):
    from gnfj.web import app as web

    web.db.upsert_listings([_listing(1, "Spanish Translator")])
    guest, _ = _guest_client(web, monkeypatch)
    (email,) = [u for u in web.db.user_names() if u.startswith("guest-")]
    job = web.db.jobs(user=email, every=True)[0]
    saved = guest.post(f"/jobs/{job.id}/flag", data={"flag": "saved", "on": "1", "view": "save",
                                                        "where": "panel"})
    assert saved.status_code == 200 and "In My Jobs" in saved.text
    [entry] = web.db.applications(email)
    # Download to Jobs Folder, as anyone's
    assert f'href="/jobs/{job.id}/folder.zip"' in guest.get(f"/jobs/{job.id}").text
    folder = guest.get(f"/jobs/{job.id}/folder.zip")
    assert folder.status_code == 200 and folder.headers["content-type"] == "application/zip"
    page = guest.get("/applications").text
    assert "Spanish Translator" in page and 'class="upload"' not in page  # no files
    note = guest.post(f"/applications/{entry['id']}/notes", data={"text": "call them"})
    assert note.status_code in (200, 303) and "call them" in guest.get("/applications").text
    # as anyone's: the job in brief, Sort by, and Application sent onto its own tab
    assert 'class="job-brief' in page and "Sort by" in page
    assert guest.get("/applications", params={"sort": "score"}).status_code == 200
    sent = guest.post(f"/applications/{entry['id']}/sent", data={"sent_on": ""})
    assert sent.status_code in (200, 303)
    page = guest.get("/applications").text
    sent_tab = page[page.index('id="panel-sent"'):]
    assert f'<details class="entry-sent" id="entry-{entry["id"]}">' in sent_tab


def test_guest_deleted_on_sign_out_and_expiry(monkeypatch):
    from gnfj import guests
    from gnfj.web import app as web

    web.db.upsert_listings([_listing(1)])
    a, _ = _guest_client(web, monkeypatch, "n1")
    b, _ = _guest_client(web, monkeypatch, "n2")
    first, second = (web.db.session_user(c.cookies["gnfj_session"]) for c in (a, b))
    assert web.db._exec("SELECT COUNT(*) AS n FROM fits WHERE email = ?",
                        (first,)).fetchone()["n"] == 1
    a.post("/logout")
    assert web.db.guest(first) is None and web.db.preferences(first)["skills"] == ""
    assert web.db._exec("SELECT COUNT(*) AS n FROM fits WHERE email = ?",
                        (first,)).fetchone()["n"] == 0
    assert web.db.guest(second)  # the other guest's untouched
    guests.sweep(web.db, now=web.db.guest(second)["expires_at"] + 1)
    assert web.db.user_names() == [] and b.get("/").status_code == 303
    assert len(web.db.guest_logins()) == 2  # the log is kept


def test_persona_on_preferences(monkeypatch):
    from gnfj.web import app as web

    client = _signed_in(web)
    assert 'name="persona_role"' in client.get("/preferences").text
    client.post("/preferences", data={"persona_role": "analyst", "persona_career": "senior"})
    m = web.db.match(U)
    assert (m.role, m.career) == ("analyst", "senior") and U in web.db.users_with_rules()


def test_summary_view(monkeypatch):
    from gnfj.web import app as web

    web.db.upsert_listings([_listing(1)])
    client = _signed_in(web)
    page = client.get("/").text
    assert 'data-view="auto"' in page  # summary on a small screen
    # The layout's selectors, as written (escaping them would make browsers drop the rules)
    assert ("table.jobs[data-view=auto] colgroup, table.jobs[data-view=auto] .col-grip "
            "{ display:none; }") in page
    # the headers, a line of columns to sort by, every one (Source too, hidden in the table)
    assert 'table.jobs[data-view=auto] thead th { display:block;' in page
    assert '<th data-col="source"' in page and 'data-sort="source"' in page
    assert 'table.jobs[data-view=auto] td[data-col="source"] { grid-area:source; }' in page
    page = client.get("/", params={"view": "summary"}).text
    assert 'data-view="summary"' in page
    assert 'value="summary" form="filters" data-local checked' in page  # its icon, picked
    assert 'data-view="table"' in client.get("/", params={"view": "table"}).text
    assert 'data-view="auto"' in client.get("/", params={"view": "bogus"}).text


def test_guest_in_production_scores_newest_then_the_rest_elsewhere(monkeypatch):
    from gnfj import guests
    from gnfj.web import app as web

    monkeypatch.setattr(guests, "FIRST_JOBS", 2)
    web.db.upsert_listings([_listing(i) for i in range(1, 6)])
    web.db.mark_production()  # production asks the fetching machine for the rest
    client, _ = _guest_client(web, monkeypatch)
    (guest,) = [u for u in web.db.user_names() if u.startswith("guest-")]
    assert web.db.score_requested(guest) and web.db.scoring_progress(guest) == (2, 5)
    page = client.get("/").text  # usable at once: the jobs scored so far, and a note
    assert 'id="scoring-note"' in page and page.count('<tr data-job=') == 2
    note = client.get("/scoring").text
    assert re.search(r"2 of 5\s+\(40%\)", note) and 'hx-trigger="every 10s"' in note
    assert 'hx-get="/scoring?seen=2"' in note
    # The list loads again when more are scored since the page last asked, not otherwise
    assert "HX-Trigger" not in client.get("/scoring", params={"seen": 2}).headers
    assert client.get("/scoring", params={"seen": 1}).headers["HX-Trigger"] == "scored"
    assert 'hx-trigger="scored from:body"' in page and 'hx-include="#filters"' in page
    today = datetime.now(UTC).date()
    for i in range(1, 6):  # found today (job 1) back to 4 days ago (job 5)
        web.db._exec("UPDATE jobs SET first_seen = ? WHERE external_id = ?",
                     (f"{today - timedelta(days=i - 1)}T12:00:00+00:00", str(i)))
    web.db._days.clear()
    note = client.get("/scoring").text
    first = today - timedelta(days=4)
    assert '<svg class="scoring-chart"' in note and f"{first:%b %-d, %Y}" in note
    assert f"<title>{today:%b %-d}: 1 of 1 scored</title>" in note
    assert f"<title>{today - timedelta(days=2):%b %-d}: 0 of 1 scored</title>" in note
    score_unscored(web.db, users=[guest])  # the fetching machine's pipeline: the rest, done
    web.db.finish_score_request(guest)
    done = client.get("/scoring", params={"seen": 5})  # nothing new, but done: once more
    assert done.headers["HX-Trigger"] == "scored"
    note = done.text
    assert "All 5 jobs have been scored for you. You're all set!" in note
    assert '<a href="" class="show-all"' in note  # this page again, with its filters
    assert "hx-trigger" not in note
    assert 'id="scoring-note"' not in client.get("/").text
    client.post("/logout")
    assert not web.db.score_requested(guest)


def test_guest_elsewhere_scores_newest_then_the_rest_itself(monkeypatch):
    from gnfj import guests
    from gnfj.web import app as web

    monkeypatch.setattr(guests, "FIRST_JOBS", 2)
    web.db.upsert_listings([_listing(i) for i in range(1, 6)])
    _guest_client(web, monkeypatch)
    (guest,) = [u for u in web.db.user_names() if u.startswith("guest-")]
    assert web.db.score_requested(guest) and web.db.scoring_progress(guest) == (2, 5)
    # Not production: the server's own pipeline, the fetching machine's code on one database
    _drain(web.db)
    assert not web.db.score_requested(guest) and web.db.scoring_progress(guest) == (5, 5)


def test_newest_unscored_by_posting_date_else_first_found(tmp_path):
    db = DB(tmp_path / "t.db")
    db.upsert_listings([
        Listing("t", "old-post", "C", "Dev", "u", posted_at=datetime(2025, 1, 1, tzinfo=UTC)),
        Listing("t", "new-post", "C", "Dev", "u", posted_at=datetime(2026, 1, 2, tzinfo=UTC)),
        Listing("t", "no-post", "C", "Dev", "u")])  # found now: the newest
    assert [j.external_id for j in db.newest_unscored("", 3)] == ["no-post", "new-post",
                                                                   "old-post"]
    assert [j.external_id for j in db.newest_unscored("", 1)] == ["no-post"]
    assert [d for d, _ in db.jobs_by_day()][:2] == ["2025-01-01", "2026-01-02"]


def test_guest_with_the_same_choices_gets_fits_copied(monkeypatch):
    from gnfj import guests
    from gnfj.web import app as web

    web.db.upsert_listings([_listing(i) for i in range(1, 6)])
    _guest_client(web, monkeypatch, "n1")
    (first,) = [u for u in web.db.user_names() if u.startswith("guest-")]
    scored = []
    real = guests.classify
    monkeypatch.setattr(guests, "classify", lambda j, m: (scored.append(j.id), real(j, m))[1])
    _guest_client(web, monkeypatch, "n2")  # the same choices: copied, none worked out
    (second,) = [u for u in web.db.user_names() if u.startswith("guest-") and u != first]
    assert scored == [] and web.db.scoring_progress(second) == (5, 5)

    def fits(u):
        return web.db._exec("SELECT job_id, score, verdict, pros, rules FROM fits WHERE email = ? "
                            "ORDER BY job_id", (u,)).fetchall()
    assert [tuple(r) for r in fits(second)] == [tuple(r) for r in fits(first)]
    # Their rules changed since (fits aren't worked out again till asked): not copied from
    web.db.save_preferences({**web.db.preferences(first), "skills": "Klingon"}, first)
    web.db.save_preferences({**web.db.preferences(second), "skills": "Klingon"}, second)
    assert web.db.twin(second) is None


def test_fetch_round_note_counts_its_new_jobs(monkeypatch):
    """A regular user's note in a fetch round: its jobs saved of those fetched so far, from
    0%, not their fits of the jobs there already; Admin shows the same."""
    from gnfj.web import app as web

    web.db.upsert_listings([_listing(i) for i in range(1, 4)])
    client = _signed_in(web)
    web.db.start_round_requests([U], 0)
    note = client.get("/scoring").text
    assert re.search(r"Saved 0 of 0 fetched\s+\(0%\)", note) and "Scoring all" not in note
    assert "scoring-chart" not in note
    web.db.count_round(fetched=4)
    web.db.count_round(scored=3, fit=2, saved=1)
    page = client.get("/").text
    assert re.search(r"Saved 1 of 4 fetched\s+\(25%\)", page)
    assert re.findall(r'<span class="(\w+)" style="flex-grow:(\d+)">', page) == [
        ("saved", "1"), ("fit", "1"), ("scored", "1"), ("fetched", "1")]
    legend = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", page))
    assert "fetched 4 scored 3 fitted 2 saved 1" in legend  # running totals
    assert "Still fetching from the job sites" in page
    web.db.round_stage("finishing")
    assert "Fetching done; finishing up" in client.get("/scoring").text
    admin = client.get("/admin/guest-scoring").text
    assert re.search(r"1 of 4 \(25%\)", admin) and "fetch round" in admin


def test_admin_sees_and_stops_guest_scoring(monkeypatch):
    from gnfj import guests
    from gnfj.web import app as web

    monkeypatch.setattr(guests, "FIRST_JOBS", 2)
    web.db.upsert_listings([_listing(i) for i in range(1, 6)])
    web.db.mark_production()  # the rest left to the fetching machine: still in progress
    guest, _ = _guest_client(web, monkeypatch)
    (email,) = [u for u in web.db.user_names() if u.startswith("guest-")]
    admin = _signed_in(web)
    page = admin.get("/admin").text
    assert "Scoring in progress (1)" in page and "Ada Lovelace" in page
    assert re.search(r"2 of 5\s+\(40%\)", page) and 'hx-trigger="every 5s"' in page
    stopped = admin.post("/admin/guest-scoring/stop", data={"email": email}).text
    assert "None in progress." in stopped and "hx-trigger" not in stopped
    assert not web.db.score_requested(email) and web.db.scoring_progress(email) == (2, 5)
    note = guest.get("/scoring").text
    assert "Scoring your jobs was stopped at 2 of 5." in note and "all set" not in note
    assert guest.post("/admin/guest-scoring/stop", data={"email": email}).status_code == 403


def test_local_scoring_stops_when_its_request_goes(tmp_path, monkeypatch):
    db = DB(tmp_path / "t.db")
    db.upsert_listings([_listing(i) for i in range(1, 6)])
    db.save_user("g", "x")
    db.save_preferences({"skills": "Python"}, "g")
    db.add_score_request("g")
    saves = []
    real = db.save_fits

    def save(*a, **kw):
        real(*a, **kw)
        saves.append(1)
        db.finish_score_request("g")  # stopped (Admin) after the first save
    monkeypatch.setattr(db, "save_fits", save)
    _drain(db)
    assert saves == [1] and db.scoring_progress("g") == (1, 5)


def test_a_guests_jobs_are_the_last_months(monkeypatch):
    from gnfj import guests
    from gnfj.web import app as web

    monkeypatch.setattr(guests, "FIRST_JOBS", 1)
    now = datetime.now(UTC)
    web.db.upsert_listings([
        Listing("t", "new", "C", "Backend Engineer", "u", posted_at=now - timedelta(days=2)),
        Listing("t", "newer", "C", "Backend Engineer", "u", posted_at=now - timedelta(days=1)),
        Listing("t", "old", "C", "Backend Engineer", "u", posted_at=now - timedelta(days=45))])
    client, _ = _guest_client(web, monkeypatch)
    (guest,) = [u for u in web.db.user_names() if u.startswith("guest-")]
    assert web.db.scoring_progress(guest) == (1, 2)  # of the last month's 2, not all 3
    assert [web.db.job(i).external_id for i in web.db.unscored_ids(guest)] == ["new"]
    _drain(web.db)
    assert web.db.scoring_progress(guest) == (2, 2)
    assert len(web.db.unscored_ids("someone")) == 3  # anyone else's: every job
    rows = client.get("/jobs", params={"age": "365"}).text  # not even asked for
    assert rows.count("<tr data-job=") == 2


def test_admin_rescores_changed_profiles():
    from gnfj.web import app as web

    web.db.upsert_listings([_listing(1, "Python Developer"), _listing(2, "Go Developer")])
    client = _signed_in(web)
    web.db.save_preferences({**web.db.preferences(U), "skills": "Go"}, U)
    score_unscored(web.db, users=[U])  # scored under Skills: Go
    assert web.db.changed_profiles() == [] and web.db.scoring_progress(U) == (2, 2)
    assert "None: every user's jobs are scored" in client.get("/admin").text
    web.db.save_preferences({**web.db.preferences(U), "skills": "Python"}, U)  # changed
    assert [(c["email"], c["stale"], c["asked"]) for c in web.db.changed_profiles()] == [
        (U, 2, False)]
    assert web.db.scoring_progress(U) == (0, 2) and len(web.db.unscored_ids(U)) == 2
    page = client.get("/admin").text
    assert "Profiles changed since scored" in page and 'hx-post="/admin/rescore"' in page
    r = client.post("/admin/rescore")
    assert r.headers["HX-Refresh"] == "true" and web.db.score_requested(U)
    assert "being scored" in r.text and 'hx-post="/admin/rescore"' not in r.text
    _drain(web.db)
    assert web.db.changed_profiles() == [] and web.db.scoring_progress(U) == (2, 2)
    pros = {j.title: j.pros for j in web.db.jobs(user=U, every=True)}
    assert any("Python" in p for p in pros["Python Developer"])  # by the new rules


def test_scoring_chart_fills_the_newest_first():
    from datetime import date

    from gnfj.web.app import scoring_chart

    days = [("2026-01-01", 4), ("2026-01-03", 2), ("not a day", 9), ("2026-01-04", 8)]
    chart = scoring_chart(days, 9, date(2026, 1, 5))
    assert chart["n"] == 5 and chart["first"] == "Jan 1, 2026"  # Jan 1 to 5, a bar a day
    bars = chart["bars"]
    # Heights on a log scale (the tallest: 8 jobs, ln 9); a bar's scored part its share of it
    log = math.log
    assert [b["total"] for b in bars] == pytest.approx([log(5) / log(9), 0, log(3) / log(9), 1, 0])
    assert [b["scored"] for b in bars] == pytest.approx(  # Jan 4's 8, then 1 of Jan 3's 2
        [0, 0, log(3) / log(9) / 2, 1, 0])
    assert [b["title"] for b in bars] == ["Jan 1: 0 of 4 scored", "Jan 2: none posted",
                                          "Jan 3: 1 of 2 scored", "Jan 4: 8 of 8 scored",
                                          "Jan 5: none posted"]
    assert not chart["older"]
    long = scoring_chart([("2025-01-01", 1)], 0, date(2026, 1, 1))  # 366 days: 7 a bar
    assert long["n"] == 53 and long["bars"][0]["title"] == "Jan 1 to Jan 7: 0 of 1 scored"
    assert long["bars"][-1]["title"] == "Dec 31 to Jan 1: none posted"  # not past the end
    assert scoring_chart([], 0, date(2026, 1, 1)) == {}
    # Posted years back: the oldest 1% in one bar first, the chart from where the rest are
    tail = scoring_chart([("2009-12-05", 1), ("2026-01-01", 200), ("2026-01-02", 100)], 250,
                         date(2026, 1, 3))
    assert tail["older"] and tail["first"] == "Jan 1, 2026" and tail["n"] == 4
    assert [b["title"] for b in tail["bars"]] == [
        "Before Jan 1, 2026: 0 of 1 scored", "Jan 1: 150 of 200 scored",
        "Jan 2: 100 of 100 scored", "Jan 3: none posted"]
    assert [b["older"] for b in tail["bars"]] == [True, False, False, False]


def test_guests_never_see_tjfg_jobs(monkeypatch):
    from gnfj.web import app as web

    web.db.upsert_listings([_listing(1, "Open Engineer"),
                            Listing(source="techjobsforgood", external_id="2", company="C",
                                    title="Premium Engineer", url="u")])
    tjfg = web.db.jobs(every=True, q="Premium")[0].id
    client, _ = _guest_client(web, monkeypatch)
    page = client.get("/").text
    assert "Open Engineer" in page and "Premium Engineer" not in page
    assert 'value="techjobsforgood"' not in page  # not in the sources picker
    hidden = client.get("/", params={"hidden_view": "1"}).text
    assert "Premium Engineer" not in hidden
    assert client.get(f"/jobs/{tjfg}").status_code == 404
    assert client.post(f"/jobs/{tjfg}/flag", data={"flag": "saved", "on": "1"}).status_code == 404
    assert "techjobsforgood" not in client.get("/preferences").text  # nor My Sources
    assert "Premium Engineer" in _signed_in(web).get("/").text  # others see it


def test_about_open_signed_out():
    from fastapi.testclient import TestClient

    from gnfj.web import app as web

    client = TestClient(web.app, follow_redirects=False)
    login = client.get("/login").text
    assert '<a href="/about" target="_blank" rel="noopener">About</a>' in login
    about = client.get("/about")
    assert about.status_code == 200 and "How jobs are ranked" in about.text
    assert 'action="/logout"' not in about.text  # no account menu signed out


def test_worker_fetch_rounds_at_their_times(tmp_path):
    import threading

    from gnfj.fetching import pipeline, sources, worker

    times = ["08:00", "13:00"]
    at = datetime(2026, 12, 3, 9, 30)
    assert worker.latest_time(times, at) == datetime(2026, 12, 3, 8, 0)
    assert worker.latest_time(times, datetime(2026, 12, 3, 7, 0)) == datetime(2026, 12, 2, 13, 0)
    assert worker.round_due(times, datetime(2026, 12, 3, 7, 59), at)
    assert not worker.round_due(times, datetime(2026, 12, 3, 8, 0), at)  # this one's begun
    assert not worker.round_due(times, None, at)  # never run: none due yet
    assert not worker.round_due([], datetime(2026, 1, 1), at)

    db = DB(tmp_path / "t.db")
    clock = iter([datetime(2026, 12, 3, 7, 0),  # the first start: notes the time, no round
                  datetime(2026, 12, 3, 7, 59),
                  datetime(2026, 12, 3, 8, 0),  # due: a round
                  datetime(2026, 12, 3, 8, 5),  # it ends
                  datetime(2026, 12, 3, 12, 0),
                  datetime(2026, 12, 4, 9, 0),  # 13:00 and 8:00 missed: one round, now
                  datetime(2026, 12, 4, 9, 1)])  # it fails
    rounds, stop = [], threading.Event()

    def fetch():
        rounds.append(len(rounds))
        if len(rounds) == 2:
            raise ValueError("a source broke")  # logged; the worker goes on
        return pipeline.FetchRound(runs={
            "lever": sources.SourceRun("2026-12-03T15:00:01+00:00", "2026-12-03T15:04:00+00:00",
                                       7, None),
            "hn": sources.SourceRun("2026-12-03T15:00:01+00:00", "2026-12-03T15:00:30+00:00",
                                    0, "timed out")})

    def sleep(_):
        if len(rounds) == 2:
            stop.set()

    worker.fetch_rounds(db, times, fetch, now=lambda: next(clock), sleep=sleep, stop=stop,
                        say=lambda _: None)
    assert rounds == [0, 1]
    assert db._sync_state(worker.LAST_ROUND) == "2026-12-04T09:00:00"
    utc = lambda *a: datetime(*a).astimezone(UTC).isoformat(timespec="seconds")  # noqa: E731
    failed, done = db.fetch_round_history()  # newest first
    assert {k: done[k] for k in ("requested_at", "requested_by", "reason", "started_at",
                                 "finished_at", "outcome")} == {
        "requested_at": utc(2026, 12, 3, 8, 0), "requested_by": None, "reason": "scheduled",
        "started_at": utc(2026, 12, 3, 8, 0), "finished_at": utc(2026, 12, 3, 8, 5),
        "outcome": "done"}
    assert done["sources"] == [
        {"source": "hn", "started_at": "2026-12-03T15:00:01+00:00",
         "finished_at": "2026-12-03T15:00:30+00:00", "jobs": 0, "error": "timed out"},
        {"source": "lever", "started_at": "2026-12-03T15:00:01+00:00",
         "finished_at": "2026-12-03T15:04:00+00:00", "jobs": 7, "error": None}]
    # the missed 8:00 round, run at 9:00
    assert (failed["requested_at"], failed["started_at"], failed["finished_at"],
            failed["outcome"], failed["sources"]) == (
        utc(2026, 12, 4, 8, 0), utc(2026, 12, 4, 9, 0), utc(2026, 12, 4, 9, 1), "failed", [])


def test_worker_notes_when_admin_asked_for_a_round(tmp_path):
    import threading

    from gnfj.fetching import worker

    db, stop = DB(tmp_path / "t.db"), threading.Event()
    db._set_sync_state(worker.LAST_ROUND, "2026-12-03T08:00:00")
    clock = iter([datetime(2026, 12, 3, 10, 0), datetime(2026, 12, 3, 10, 2)])
    shown = DB(tmp_path / "app.db")  # the app's database: Admin's Most recent fetch
    worker.fetch_rounds(db, ["08:00"], lambda: None, now=lambda: next(clock),
                        sleep=lambda _: stop.set(), stop=stop, say=lambda _: None,
                        asked=lambda: ("2026-12-03T16:59:00+00:00", "zbigniew"), shown=shown)
    (r,) = db.fetch_round_history()
    assert (r["requested_at"], r["requested_by"], r["reason"], r["outcome"], r["sources"]) == (
        "2026-12-03T16:59:00+00:00", "zbigniew", "asked", "done", [])
    assert shown.fetch_round_history() == [r]


def test_admin_shows_the_most_recent_fetch():
    from gnfj.fetching import sources
    from gnfj.web import app as web

    admin = _signed_in(web)
    assert "No fetch recorded yet." in admin.get("/admin").text
    old = web.db.start_fetch_round("2026-12-04T15:00:00+00:00", None, "scheduled",
                                   "2026-12-04T15:00:00+00:00")
    web.db.finish_fetch_round(old, "2026-12-04T15:10:00+00:00", "done")
    i = web.db.start_fetch_round("2026-12-05T14:00:00+00:00", None, "scheduled",
                                 "2026-12-05T14:36:00+00:00")
    page = admin.get("/admin").text
    assert "Started 2026-12-05 14:36 UTC" in page and "scheduled for 14:00 UTC" in page
    assert "Running" in page
    web.db.finish_fetch_round(i, "2026-12-05T14:48:00+00:00", "done", {
        "lever": sources.SourceRun("2026-12-05T14:36:01+00:00", "2026-12-05T14:40:01+00:00",
                                   1234, None),
        "hn": sources.SourceRun("2026-12-05T14:36:01+00:00", "2026-12-05T14:36:31+00:00",
                                0, "timed out")})
    page = admin.get("/admin").text
    assert "Done at 14:48 UTC, about 12 min." in page and "Running" not in page
    assert re.search(r"<td>hn</td><td class=\"num\">0</td><td>under a minute</td>\s*"
                     r"<td>timed out</td>", page)
    assert re.search(r"<td>lever</td><td class=\"num\">1,234</td><td>about 4 min</td>", page)


def test_a_failing_source_flares_till_dismissed():
    from gnfj.fetching import sources
    from gnfj.web import app as web

    client = _signed_in(web)

    def round_(hour, error):
        at = f"2026-12-07T{hour:02}:00:00+00:00"
        i = web.db.start_fetch_round(at, None, "scheduled", at)
        web.db.finish_fetch_round(i, at, "done", {
            "techjobsforgood": sources.SourceRun(at, at, 0 if error else 5, error),
            "hn": sources.SourceRun(at, at, 3, None)})

    round_(8, None)
    assert "flare" not in client.get("/flares").text
    assert 'id="flares"' in client.get("/about").text
    round_(10, "UserError: TJFG_SESSIONID isn't a logged-in premium session")
    round_(12, "UserError: TJFG_SESSIONID isn't a logged-in premium session (2) "
               "(at techjobsforgood.py:47); kept the 3 listings before it")
    page = client.get("/flares").text
    assert page.count('class="flare"') == 1
    assert "has failed 2 fetch rounds in a row, since 2026-12-07 10:00 UTC" in page
    assert ("TJFG_SESSIONID isn&#39;t a logged-in premium session (2); kept the 3 listings "
            "before it</span>") in page
    assert "UserError" not in page and "techjobsforgood.py" not in page and "hn" not in page
    assert 'class="flare"' not in client.post("/flares/dismiss",
                                              data={"source": "techjobsforgood"}).text
    round_(14, "still failing")  # dismissed: quiet while it keeps failing
    assert 'class="flare"' not in client.get("/flares").text
    round_(16, None)
    round_(18, "failed again")  # after succeeding: a new flare
    page = client.get("/flares").text
    assert "has failed 1 fetch round in a row" in page and "failed again" in page


def test_guests_see_no_flares(monkeypatch):
    from gnfj.web import app as web

    client, _ = _guest_client(web, monkeypatch)
    assert 'id="flares"' not in client.get("/about").text
    assert client.get("/flares").status_code == 403


def test_save_chunks_never_cross_sources_or_users(tmp_path, monkeypatch):
    from gnfj.fetching import pipeline

    monkeypatch.setattr(pipeline, "CHUNK", 2)
    own, jobs = DB(tmp_path / "own.db"), DB(tmp_path / "jobs.db")
    for user, skills in (("a@x", "Python"), ("b@x", "Go")):
        jobs.save_user(user, "h")
        jobs.save_preferences({"locations": "Denver", "skills": skills}, user)
    own.queue_fetched([Listing(src, str(i), "C", "Backend Engineer", "u")
                       for src in ("hn", "lever") for i in range(3)])
    commits = []
    save_jobs = pipeline.Pipeline._save_jobs
    save_fits = jobs.save_fits

    def watch_jobs(self, part):
        commits.append(("jobs", {x.listing.source for x in part}, len(part)))
        return save_jobs(self, part)

    def watch_fits(user, scored, *a, **kw):
        srcs = {r["source"] for r in jobs._exec("SELECT source FROM jobs WHERE id IN ("
                                                + ", ".join(str(i) for i, _ in scored) + ")")}
        commits.append((user, srcs, len(scored)))
        return save_fits(user, scored, *a, **kw)

    monkeypatch.setattr(pipeline.Pipeline, "_save_jobs", watch_jobs)
    monkeypatch.setattr(jobs, "save_fits", watch_fits)
    _drain(own, jobs)
    assert jobs.count_jobs() == 6
    assert all(len(srcs) == 1 and n <= 2 for _, srcs, n in commits)  # one source, CHUNK at most
    assert {who for who, _, _ in commits} == {"jobs", "a@x", "b@x"}  # each user's on its own
    assert sum(n for who, _, n in commits if who == "a@x") == 6


def test_no_pipeline_or_fetch_on_a_workers_own_store(monkeypatch):
    from gnfj.web import app as web

    monkeypatch.setattr(web, "_status", {"message": "", "busy": False})  # not another test's
    web.db.mark_worker_store()  # a dev web app on the fetching machine's database
    client = _signed_in(web)
    client.post("/fetch")
    assert "Fetching isn&#39;t done here" in client.get("/status").text
    assert web.db.queued() == 0


def test_no_sqlite_where_the_apps_database_is_required(monkeypatch):
    from gnfj import config

    monkeypatch.delenv("GNFJ_APP_DATABASE_URL", raising=False)
    assert config.Config().database == "gnfj.db"  # local: the SQLite file
    monkeypatch.setenv("GNFJ_REQUIRE_APP_DATABASE_URL", "1")  # the image's
    with pytest.raises(UserError, match="set GNFJ_APP_DATABASE_URL"):
        _ = config.Config().database
    with pytest.raises(UserError):
        _ = config.Config().fetch_database
    monkeypatch.setenv("GNFJ_APP_DATABASE_URL", "postgresql://h/db")
    assert config.Config().database == "postgresql://h/db"


def test_jobs_without_facts_and_how_often_scoring_looks(tmp_path):
    from gnfj.fetching import pipeline
    from gnfj.scoring import score_unscored

    db = DB(tmp_path / "t.db")
    db.upsert_listings([_listing(1), _listing(2)])
    score_unscored(db, users=[])  # both have facts
    db.upsert_listings([_listing(3)])  # imported since: none
    assert [j.external_id for j in db.jobs_without_facts(10)] == ["3"]
    now = [0.0]
    p = pipeline.Pipeline(db, db, say=lambda _: None, clock=lambda: now[0])
    assert p.score() and p.to_save.qsize() == 1  # found, its facts on their way
    db.upsert_listings([_listing(4)])
    now[0] += 1
    assert not p.score()  # not looked for again yet
    now[0] += pipeline.BARE_EVERY
    assert p.score() and p.to_save.qsize() == 2


def test_fetch_writes_go_in_chunks_of_one_source(tmp_path, monkeypatch):
    from gnfj.fetching import store
    from gnfj.fetching.known import Known

    saved = []
    b = sources.Batches(lambda batch: saved.append({li.source for li in batch}) or len(batch),
                        size=2)
    for src, i in (("a", 1), ("b", 1), ("a", 2), ("b", 2), ("a", 3)):
        b.add(Listing(src, str(i), "C", "T", "u"))
    assert b.finish() == 5 and all(len(s) == 1 for s in saved)  # never two sources at once

    monkeypatch.setattr(store, "CHUNK", 2)
    db = DB(tmp_path / "t.db")
    calls = []
    real = db._exec_many
    monkeypatch.setattr(db, "_exec_many", lambda sql, rows: (calls.append(
        {r[0] for r in rows} | {len(rows)}), real(sql, rows)))
    db.queue_seen({"a": Known(seen_ids={"1", "2", "3"}), "b": Known(seen_ids={"9"})})
    db.save_hits([("a", "1", "s", "us"), ("b", "9", "s", "us"), ("a", "2", "s", "us")])
    assert all(len(c - {1, 2}) == 1 for c in calls)  # each write: one source, at most 2 rows
    assert len(db.take_seen()) == 4


def test_a_save_pass_writes_one_chunk_per_unit_fits_right_after_their_jobs(tmp_path,
                                                                           monkeypatch):
    from gnfj.fetching import pipeline

    monkeypatch.setattr(pipeline, "CHUNK", 2)
    db = DB(tmp_path / "t.db")
    db.save_user("me@x", "h")
    db.save_preferences({"locations": "Denver", "skills": "Python"}, "me@x")
    db.queue_fetched([_listing(i) for i in range(5)])
    p = pipeline.Pipeline(db, db, say=lambda _: None)
    while p.score() | p.fit():  # everything scored and fitted, waiting to be saved
        pass
    fits = "SELECT COUNT(*) AS n FROM fits WHERE email = 'me@x'"
    assert p.save() and db.count_jobs() == 2  # one chunk of the source's jobs a pass
    assert db._exec(fits).fetchone()["n"] == 2  # with their fits, in the same pass
    assert p.save() and db.count_jobs() == 4
    assert not p.save()  # one left, less than a chunk: it waits SECONDS
    p._buffered_at -= pipeline.SECONDS
    assert p.save() and db.count_jobs() == 5 and db.queued() == 0
    assert db._exec(fits).fetchone()["n"] == 5


def test_upserting_a_chunk_of_jobs_is_one_statement_and_returns_their_ids(tmp_path):
    from gnfj import store

    db = DB(tmp_path / "t.db")
    db.upsert_listings([_listing(1)])
    times = store.SqlTimes()
    token = store.sql_times.set(times)
    try:
        ids, _ = db.upsert_jobs([_listing(1, "Lead"), _listing(2), _listing(2, "Twice")])
    finally:
        store.sql_times.reset(token)
    assert times.count == 1  # inserts, refreshes, ids: one round trip
    by_ext = {r["external_id"]: (r["id"], r["title"]) for r in db._exec("SELECT * FROM jobs")}
    assert ids == {("t", e): i for e, (i, _) in by_ext.items()}
    assert by_ext["1"][1] == "Lead" and by_ext["2"][1] == "Twice"  # refreshed; the last wins
    assert db.upsert_listings([_listing(2), _listing(3)]) == 1  # counted when asked


def test_scoring_progress_has_an_eta_from_how_fast_it_moves():
    from gnfj.web.app import Eta

    now = [0.0]
    eta = Eta(clock=lambda: now[0])
    assert eta("u", 100, 1000) == ""  # one sample: can't tell
    now[0] = 10
    assert eta("u", 150, 1000) == ""  # too soon to tell
    now[0] = 60
    assert eta("u", 400, 1000) == "about 2 min"  # 300 a minute, 600 left
    now[0] = 120
    assert eta("u", 400, 1000) == "about 4 min"  # slower lately: over the window
    now[0] = 500
    assert eta("u", 400, 1000) == ""  # standing still within the window
    assert eta("v", 5, 10) == ""  # each user's own
    now[0] = 530
    assert eta("u", 990, 1000) == "under a minute"
    now[0] = 9000
    eta("w", 0, 100_000)
    now[0] = 9060
    assert eta("w", 100, 100_000) == "about 16 h 39 min"


def test_both_progress_meters_show_the_eta(monkeypatch):
    from gnfj import guests
    from gnfj.web import app as web

    monkeypatch.setattr(guests, "FIRST_JOBS", 2)
    monkeypatch.setattr(web, "eta", lambda user, done, total: "about 3 min")
    web.db.upsert_listings([_listing(i) for i in range(1, 6)])
    web.db.mark_production()  # the rest left to the fetching machine: still in progress
    guest, _ = _guest_client(web, monkeypatch)
    assert "about 3 min left" in guest.get("/scoring").text
    assert "about 3 min left" in guest.get("/").text
    assert "about 3 min left" in _signed_in(web).get("/admin").text
    web.db.start_round_requests([U], 0)  # a fetch round's: its own counts' time left
    web.db.count_round(fetched=4, scored=4, fit=4, saved=1)
    seen = []
    monkeypatch.setattr(web, "eta", lambda user, done, total: seen.append((user, done, total))
                        or "about 2 min")
    assert re.search(r"Saved 1 of 4 fetched\s+\(25%\), about 2 min left",
                     _signed_in(web).get("/scoring").text)
    assert seen == [(U, 1, 4)]


def test_a_job_from_a_folders_files():
    from gnfj.folders import listing_from_files

    files = [("about the job.txt", "text/plain",
              b"Job Title: Staff Engineer\nLocation: Denver, Colorado, United States\nHybrid\n"),
             ("about the company.txt", "text/plain", b"See https://acme.example/about\n"),
             ("job-posting-url.txt", "text/plain",
              b"https://www.linkedin.com/jobs/view/45/?refId=x&trackingId=y\n"),
             ("Cover Letter Acme.md", "text/markdown", b"Hello https://other.example\n")]
    li = listing_from_files("Acme - Staff Engineer", files)
    assert (li.source, li.company, li.title) == ("manual", "Acme", "Staff Engineer")
    # the URL file's first, tracking left off; it's the job's id
    assert li.url == li.external_id == "https://www.linkedin.com/jobs/view/45/"
    assert li.location == "Denver, Colorado, United States"
    assert "Job Title: Staff Engineer" in li.description and "acme.example" in li.description
    assert "Hello" not in li.description  # .txt files only
    posting = ("Acme - Staff Engineer Job Posting.txt", "text/plain", b"The posting\n")
    li = listing_from_files("Acme - Staff Engineer", [*files, posting], "https://a.example/1#x")
    assert li.description == "The posting" and li.url == "https://a.example/1"  # url given
    li = listing_from_files("Acme", [("p.txt", "text/plain", b"posting")])
    assert (li.company, li.title, li.url, li.external_id) == ("", "Acme", "", "Acme")
    assert listing_from_files("Acme", [("Resume.pdf", "application/pdf", b"%PDF")]) is None


def test_uploading_a_folder_adds_its_job():
    from gnfj.web import app as web

    client = _signed_in(web)
    folder = [("Acme - Staff Engineer/about the job.txt",
               b"Location: Denver, Colorado\nBuild things in Python.\n"),
              ("Acme - Staff Engineer/url.txt", b"https://jobs.example/45?ref=x\n")]
    client.post("/applications", files=[("files", f) for f in folder])
    [job] = web.db.jobs(every=True)
    assert (job.source, job.external_id, job.company, job.title, job.location) == (
        "manual", "https://jobs.example/45", "Acme", "Staff Engineer", "Denver, Colorado")
    assert web.db.job(job.id, U).work_mode is not None  # scored, as every job is
    [app] = web.db.applications(U)
    assert (app["name"], app["job_id"]) == ("Acme - Staff Engineer", job.id)
    assert web.db.job(job.id, U).saved
    client.post("/applications", files=[("files", f) for f in folder])  # again: the same job
    assert len(web.db.jobs(every=True)) == 1
    assert len(web.db.applications(U)[0]["versions"]) == 2


def test_discover_boards_jobs_link_to():
    from gnfj import discover
    from gnfj.models import JobScore

    db = DB(":memory:")
    db.upsert_listings([
        Listing(source="adzuna", external_id="1", company="Acme", title="Analyst",
                url="https://job-boards.greenhouse.io/acme/jobs/1"),
        Listing(source="hn", external_id="2", company="Acme Inc", title="Editor", url="u",
                description="Apply: https://boards.greenhouse.io/acme/jobs/2"),
        Listing(source="hn", external_id="3", company="RAND", title="Writer", url="u",
                description="https://rand.wd5.myworkdayjobs.com/en-US/External/job/x"),
        Listing(source="hn", external_id="4", company="Known", title="Dev", url="u",
                description="https://boards.greenhouse.io/stripe/jobs/4"),  # configured
        Listing(source="greenhouse", external_id="b:5", company="B", title="Dev",  # an ATS own
                url="https://boards.greenhouse.io/b/jobs/5"),
    ])
    scores = {"1": 80, "2": 50}
    for j in db.jobs(every=True):
        if s := scores.get(j.external_id):
            db.save_score(j.id, JobScore(work_mode="remote", home=False, remote_us=True,
                                         location_ok=True, score=s, verdict="maybe", summary="",
                                         pros=[], cons=[]), "rules", user="me")
    db.save_application("me", "Array - Engineer", [],
                        came_from=(None, None, "https://job-boards.greenhouse.io/array/jobs/9"))
    sources = {"greenhouse": {"boards": ["stripe"]}}
    cands = discover.candidates(db, "me", sources)
    assert [(c.source, c.slug) for c in cands] == [
        ("greenhouse", "array"), ("greenhouse", "acme"),
        ("workday", "https://rand.wd5.myworkdayjobs.com/External")]
    array, acme, rand = cands
    assert array.mine == ["Array - Engineer"] and array.jobs == 0 and array.company == "Array"
    assert acme.jobs == 2 and acme.best == 80 and acme.via == {"adzuna": 1, "hn": 1}
    assert acme.titles == [(80, "Analyst"), (50, "Editor")]
    assert rand.best is None and rand.company == "RAND"


def test_smartrecruiters_parse():
    detail = {"id": "74983486", "name": "SEO Consultant",
              "company": {"identifier": "acme", "name": "Acme"},
              "releasedDate": "2011-12-19T15:28:46.493Z",
              "location": {"country": "us", "region": "FL", "city": "Orlando", "remote": False,
                           "hybrid": True},
              "postingUrl": "https://jobs.smartrecruiters.com/acme/74983486-seo",
              "jobAd": {"sections": {"jobDescription": {"title": "Job Description",
                                                        "text": "<p>Rank &amp; grow</p>"},
                                     "qualifications": {"title": "", "text": "<p>SEO</p>"}}}}
    li = smartrecruiters.parse("acme", detail)
    assert (li.external_id, li.company, li.location, li.remote) == (
        "acme:74983486", "Acme", "Orlando, FL, US", False)
    assert li.description == "Workplace: hybrid\n\nJob Description\nRank & grow\n\nSEO"
    assert li.url.endswith("74983486-seo") and li.posted_at.year == 2011


def test_recruitee_parse():
    data = {"offers": [{"company_name": "Acme", "title": "Editor", "id": 1853589,
                        "slug": "editor", "careers_url": "https://acme.recruitee.com/o/editor",
                        "published_at": "2026-09-26 10:46:21 UTC", "description": "<p>Edit</p>",
                        "requirements": "<p>Words</p>", "remote": True, "on_site": False,
                        "hybrid": False,
                        "locations": [{"city": "Amsterdam", "country": "Netherlands"}]}]}
    [li] = recruitee.parse("acme", data)
    assert (li.external_id, li.company, li.location, li.remote) == (
        "acme:1853589", "Acme", "Amsterdam, Netherlands", True)
    assert li.description == "Workplace: remote\n\nEdit\n\nWords"
    assert li.posted_at == datetime(2026, 9, 26, 10, 46, 21, tzinfo=UTC)


def test_personio_parse():
    xml = """<?xml version="1.0" encoding="UTF-8"?><workzag-jobs><position><id>4103</id>
      <office>Munich</office><department>Management</department><name>Office Manager</name>
      <jobDescriptions><jobDescription><name>Your tasks</name>
      <value><![CDATA[<p>Run the office</p>]]></value></jobDescription></jobDescriptions>
      <employmentType>permanent</employmentType><createdAt>2016-05-31T12:14:07+0200</createdAt>
      </position></workzag-jobs>"""
    [li] = personio.parse("acme", "Acme", xml)
    assert (li.external_id, li.company, li.title, li.location) == (
        "acme:4103", "Acme", "Office Manager", "Munich")
    assert li.url == "https://acme.jobs.personio.de/job/4103"
    assert li.description == "Your tasks\nRun the office" and li.posted_at.year == 2016


def test_teamtailor_parse():
    xml = """<?xml version="1.0"?><rss version="2.0" xmlns:tt="https://teamtailor.com/locations">
      <channel><title>Acme</title><item><title>Analyst</title>
      <link>https://acme.teamtailor.com/jobs/123456-analyst</link>
      <description><![CDATA[<p>Analyse</p>]]></description>
      <pubDate>Tue, 01 Dec 2026 10:00:00 +0000</pubDate><remoteStatus>fully</remoteStatus>
      <tt:locations><tt:location><tt:city>Stockholm</tt:city><tt:country>Sweden</tt:country>
      </tt:location></tt:locations></item></channel></rss>"""
    [li] = teamtailor.parse("acme.teamtailor.com", "Acme", xml)
    assert (li.external_id, li.location, li.remote) == (
        "acme.teamtailor.com:123456", "Stockholm, Sweden", True)
    assert li.description == "Workplace: fully\n\nAnalyse"
    assert li.posted_at == datetime(2026, 12, 1, 10, tzinfo=UTC)
    assert teamtailor.host_of("acme") == "acme.teamtailor.com"
    assert teamtailor.host_of("careers.acme.com") == "careers.acme.com"


def test_pinpoint_parse_skips_demo_postings():
    data = {"data": [
        {"id": "1", "title": "Writer", "url": "https://acme.pinpointhq.com/en/postings/1",
         "description": "<p>Write</p>", "benefits_header": "Perks", "benefits": "<p>Tea</p>",
         "location": {"id": 2, "name": "London"}, "workplace_type": "remote",
         "workplace_type_text": "Fully remote", "compensation_visible": False},
        {"id": "2", "title": "Head of DEI - UK", "description": pinpoint.DEMO}]}
    [li] = pinpoint.parse("acme", "Acme", data)
    assert (li.external_id, li.location, li.remote) == ("acme:1", "London", True)
    assert li.description == "Workplace: Fully remote\n\nWrite\n\nPerks\nTea"


def test_find_ats_refs_more_ats():
    text = """https://jobs.smartrecruiters.com/BoschGroup/123-x https://acme.recruitee.com/o/x
      https://beta.jobs.personio.de/job/4 https://gamma.teamtailor.com/jobs/1-x
      https://app.teamtailor.com/login https://delta.pinpointhq.com/en/postings/9
      https://app.dover.com/jobs/eps https://app.dover.com/apply/zeta/aa-1"""
    assert find.ats_refs(text) == [
        ("smartrecruiters", "BoschGroup"), ("recruitee", "acme"), ("personio", "beta"),
        ("teamtailor", "gamma"), ("pinpoint", "delta"), ("dover", "eps"), ("dover", "zeta")]


def test_dover_parse():
    # The shape of a live answer (December 2026), cut down
    job = {"id": "aa-1", "client_name": "Dover", "title": "Head of People", "location": None,
           "user_provided_description": "<h2>Company Overview</h2><p>Hiring</p>",
           "locations": [{"location_type": "REMOTE", "name": "United States",
                          "location_option": {"display_name": "United States",
                                              "location_type": "COUNTRY", "country": "US"}}],
           "workplace_type": "REMOTE",
           "compensation": {"upper_bound": 200000, "lower_bound": 150000, "currency_code": "USD",
                            "open_to_sharing_comp": True},
           "created": "2026-04-03T22:38:52.626553Z", "active": True, "is_private": False}
    li = dover.parse("dover", "Dover", job)
    assert (li.external_id, li.company, li.location, li.remote) == (
        "dover:aa-1", "Dover", "United States", True)
    assert li.url == "https://app.dover.com/apply/dover/aa-1"
    assert li.description == ("Workplace: remote\n\nPay: 150,000-200,000 USD\n\n"
                              "Company Overview\n\nHiring")
    assert li.posted_at.year == 2026


def test_version_running(monkeypatch):
    from gnfj import version

    monkeypatch.setenv("GNFJ_VERSION", "2026-12-22_02.16.03_130a874")
    assert version.running() == "2026-12-22_02.16.03_130a874"
    monkeypatch.delenv("GNFJ_VERSION")
    monkeypatch.setattr("subprocess.run", lambda args, **kw: subprocess_result(
        "release-v2026-12-22_02.16.03_130a874-2-g3226ddf-dirty\n"))
    assert version.running() == "2026-12-22_02.16.03_130a874-2-g3226ddf-dirty"

    def no_git(*a, **kw):
        raise FileNotFoundError("git")
    monkeypatch.setattr("subprocess.run", no_git)
    assert version.running() == "dev"


def subprocess_result(stdout):
    import subprocess

    return subprocess.CompletedProcess([], 0, stdout=stdout)


def test_admin_shows_the_workers_version(monkeypatch):
    from gnfj.fetching import worker
    from gnfj.web import app as web

    client = _signed_in(web)
    assert "No worker has started against this database" in client.get("/admin").text
    web.db._set_sync_state(worker.VERSION, "v2")
    web.db._set_sync_state(worker.STARTED, "2026-12-24T09:30:00+00:00")
    monkeypatch.setitem(web.templates.env.globals, "version", "v1")
    page = client.get("/admin").text
    assert "Running version v2, started 2026-12-24 09:30 UTC" in page
    assert "This site runs v1." in page
    monkeypatch.setitem(web.templates.env.globals, "version", "v2")
    assert "The same as this site's." in client.get("/admin").text
