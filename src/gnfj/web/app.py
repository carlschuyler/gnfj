import json
import logging
import math
import os
import re
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from datetime import UTC, date, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import parse_qs, parse_qsl, quote, urlencode, urlparse

from fastapi import BackgroundTasks, FastAPI, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape
from pydantic import BaseModel, ConfigDict
from starlette.concurrency import run_in_threadpool

from gnfj import (
    accounts,
    config,
    folders,
    guests,
    personas,
    review,
    scoring,
    userprefs,
    version,
)
from gnfj.classify import LANGUAGES, band, key_terms
from gnfj.db import (
    DB,
    GUEST_JOB_DAYS,
    LOCATION_ALIASES,
    PROVENANCE_FILE,
    SqlTimes,
    sql_times,
)
from gnfj.errors import UserError
from gnfj.fetching import pipeline, sources, worker
from gnfj.fetching.progress import Tracker
from gnfj.fetching.store import RoundProgress
from gnfj.models import DEFAULT_INCLUDE, FLAG_NAMES, FLAGS, INCLUDES, Flag, Job, Listing
from gnfj.personas import places
from gnfj.text import ago, media_type

log = logging.getLogger(__name__)

cfg = config.load()
db = DB(cfg.database)


@asynccontextmanager
async def _lifespan(app: FastAPI):
    guests.check_settings()
    await run_in_threadpool(guests.sweep, db)  # guests past their day, while it was down
    await run_in_threadpool(db.source_tree, ())  # kept, so no page waits to build it
    # The pipeline here, but not on production's database (the fetching machine's worker runs
    # its) nor on a worker's own store (that worker takes its queue)
    if not db.is_production() and not db.is_worker_store():
        threading.Thread(target=_run_pipeline, daemon=True).start()
    yield


app = FastAPI(title="gnfj", lifespan=_lifespan)
# Pages, list fragments and API answers of 1 KB or more gzipped when the browser takes it (the
# scripts come compressed already: ui_script)
app.add_middleware(GZipMiddleware, minimum_size=1024)
TEMPLATE_DIR = Path(__file__).parent / "templates"  # read on every request: edits need no restart
templates = Jinja2Templates(directory=TEMPLATE_DIR)
templates.env.filters["ago"] = ago
# The deploy time and commit, YYYY-MM-DD_hh.mm.ss_<short sha> (UTC), as the image was
# built with it; in a checkout, the release it's at (gnfj.version). About and Admin show it.
templates.env.globals["version"] = version.running()
# The pages' scripts, bundled from ui/src: run npm run build first (production: each named by
# its content, listed in manifest.json, with a .br and .gz beside it), or npm run bundle (plain
# names, for development).
UI_DIST = Path(__file__).parents[3] / "ui" / "dist"
SCRIPT_NAME = re.compile(r"[A-Za-z0-9_-]+\.js")
_manifest: tuple[int, dict[str, str]] = (0, {})


def _scripts() -> dict[str, str]:
    """Each page script's built name ("filters.js" -> "filters-<hash>.js"); {} without a
    manifest (a development build: the plain names). Read again when the build changes."""
    global _manifest
    path = UI_DIST / "manifest.json"
    try:
        mtime = path.stat().st_mtime_ns
    except OSError:
        return {}
    if _manifest[0] != mtime:
        _manifest = (mtime, json.loads(path.read_text()))
    return _manifest[1]


def script_url(name: str) -> str:
    """A page script's address, e.g. script_url("filters.js"), for the templates."""
    return f"/ui/dist/{_scripts().get(name, name)}"


templates.env.globals["script"] = script_url
# A built script's content never changes under its name: browsers keep it a year without asking
YEAR = "public, max-age=31536000, immutable"


@app.get("/ui/dist/{name}", include_in_schema=False)
def ui_script(request: Request, name: str) -> FileResponse:
    """A page script: the Brotli or gzip copy built beside it when the browser takes one (no
    compressing per request); a production one cached for good, a development one checked
    each time."""
    path = UI_DIST / name
    if not SCRIPT_NAME.fullmatch(name) or not path.is_file():
        raise HTTPException(404)
    accepts = {e.split(";")[0].strip() for e in
               request.headers.get("accept-encoding", "").split(",")}
    headers = {"Cache-Control": YEAR if name in _scripts().values() else "no-cache",
               "Vary": "Accept-Encoding"}
    for encoding, suffix in (("br", ".br"), ("gzip", ".gz")):
        packed = path.with_name(name + suffix)
        if encoding in accepts and packed.is_file():
            headers["Content-Encoding"] = encoding
            return FileResponse(packed, media_type="text/javascript; charset=utf-8",
                                headers=headers)
    return FileResponse(path, media_type="text/javascript; charset=utf-8", headers=headers)
# Images the pages use, and the app's icons.
UI_STATIC = Path(__file__).parents[3] / "ui" / "static"
app.mount("/ui/static", StaticFiles(directory=UI_STATIC), name="ui-static")


@app.get("/favicon.ico", include_in_schema=False)
def favicon() -> FileResponse:
    """Where browsers look for it without being told."""
    return FileResponse(UI_STATIC / "favicon.ico", media_type="image/x-icon")
# The import script, so the How To page can link to it: Tampermonkey offers to install a
# .user.js it's sent to. Served with this server's address as its default (see import_script).
IMPORT_SCRIPT = Path(__file__).parents[3] / "userscripts" / "gnfj-import.user.js"


# Every page and API call needs a signed-in user, except signing in (a guest link too), About,
# the dev reload check and the pages' scripts, images and icons (the sign-in page uses them).
PUBLIC = ("/login", "/login/guest", "/login/guest/setup", "/login/guest/places",
          "/api/dev/reload",
          "/userscripts/gnfj-import.user.js", "/favicon.ico")
OPEN = ("/about",)  # signed in or out: signed in, as any page


# The request's timed parts (spent), for Server-Timing: name -> milliseconds
_spans: ContextVar[dict[str, float] | None] = ContextVar("spans", default=None)


@contextmanager
def spent(name: str):
    """Times the block as part `name` of the request's Server-Timing (added up if repeated)."""
    started = time.perf_counter()
    try:
        yield
    finally:
        if (spans := _spans.get()) is not None:
            spans[name] = spans.get(name, 0.0) + (time.perf_counter() - started) * 1000


@app.middleware("http")
async def require_sign_in(request: Request, call_next):
    path = request.url.path
    if path in PUBLIC or path.startswith(("/ui/dist/", "/ui/static/")):
        return await call_next(request)
    token = request.cookies.get(accounts.SESSION_COOKIE, "")
    with spent("auth"):
        user = await run_in_threadpool(db.session_user, token)
    if not user and path in OPEN:
        return await call_next(request)
    if not user:
        if path.startswith("/api/"):
            return PlainTextResponse("Sign in to gnfj first.\n", 401)
        if request.headers.get("hx-request"):  # htmx follows this instead of swapping
            return Response(status_code=401, headers={"HX-Redirect": "/login"})
        return RedirectResponse("/login", 303)
    request.state.user = user
    with spent("auth"):
        request.state.guest = await run_in_threadpool(db.guest, user)
    if request.state.guest and not (GUEST_PATHS.fullmatch(path)
                                    or (path == "/feedback" and request.method == "POST")
                                    or (path == "/applications" and request.method == "GET")):
        return PlainTextResponse("Not available to guests.\n", 403)
    return await call_next(request)


@app.middleware("http")  # added last, so outermost: it times sign-in too
async def server_timing(request: Request, call_next):
    """Every response says where its time went, for the browser's developer tools (Network,
    Timing): db, the SQL statements' (how many in its description), the parts timed (spent:
    each includes its SQL), and total."""
    started, times, spans = time.perf_counter(), SqlTimes(), {}
    token = sql_times.set(times)  # threads the request runs in get it too
    s_token = _spans.set(spans)
    try:
        response = await call_next(request)
    finally:
        sql_times.reset(token)
        _spans.reset(s_token)
    total = (time.perf_counter() - started) * 1000
    response.headers["Server-Timing"] = ", ".join([
        f'db;dur={times.ms:.1f};desc="{times.count} statements"',
        *(f"{name};dur={ms:.1f}" for name, ms in spans.items()), f"total;dur={total:.1f}"])
    return response


# What a guest may use: the job list and jobs, their own preferences, My Jobs without files
# (their saved jobs, notes, dates), About, and sending feedback (not reading everyone's). Not
# resumes, application files, Review, Sources, fetching or scoring everything, the import
# script, Admin.
GUEST_PATHS = re.compile(r"/(jobs(/.*)?|companies(/hide)?|sources/hide|preferences(/.*)?|"
                         r"about|status|logout|scoring|"
                         # My Jobs (GET /applications, below), without files: notes, the
                         # sent date, Application sent and its undo, deleting an entry
                         r"applications/(\d+/(notes|sent-date|sent|unsent|delete)|"
                         r"notes/\d+/delete))?")


def _session_cookie(response: Response, request: Request, token: str,
                    ttl: int = accounts.SESSION_TTL) -> Response:
    """Set the session cookie ("" clears it)."""
    response.set_cookie(accounts.SESSION_COOKIE, token,
                        max_age=ttl if token else 0, path="/", httponly=True,
                        samesite="lax", secure=request.url.scheme == "https")
    return response


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    if db.session_user(request.cookies.get(accounts.SESSION_COOKIE, "")):
        return RedirectResponse("/", 303)
    return templates.TemplateResponse(request, "login.html", {"error": "", "email": ""})


@app.post("/login", response_class=HTMLResponse)
def login(request: Request, email: Annotated[str, Form()] = "",
          password: Annotated[str, Form()] = ""):
    user = accounts.normalize_username(email)
    if not user or not db.authenticate(user, password):
        return templates.TemplateResponse(
            request, "login.html", {"error": "Wrong user name or password.", "email": email},
            status_code=401)
    return _session_cookie(RedirectResponse("/", 303), request, db.create_session(user))


@app.post("/logout")
def logout(request: Request):
    db.end_session(request.cookies.get(accounts.SESSION_COOKIE, ""))
    if request.state.guest:  # a guest's account goes when they sign out
        db.delete_user(request.state.user)
    return _session_cookie(RedirectResponse("/login", 303), request, "")


def _guest_form(request: Request, ticket: str, form: dict[str, Any], error: str = "",
                status_code: int = 200) -> HTMLResponse:
    return templates.TemplateResponse(request, "guest.html", {
        "ticket": ticket, "form": form, "error": error, "roles": personas.ROLES,
        "careers": personas.CAREERS, "languages": LANGUAGES}, status_code=status_code)


def _guest_refused(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(request, "guest_refused.html", {
        "back": guests.settings()[1]}, status_code=403)


@app.get("/login/guest", response_class=HTMLResponse)
def guest_link(request: Request, t: str = "", ticket: str = ""):
    """A guest link from another site (t): good once, used up here, then on to the guest form
    at an address with its ticket (ticket), which can be loaded again (a refresh, Back, the
    development server's reload) until the form is sent or the ticket expires."""
    if t:
        new = guests.open_link(db, t)
        return (RedirectResponse(f"/login/guest?ticket={quote(new)}", 303) if new
                else _guest_refused(request))
    if ticket and db.guest_ticket_live(accounts.digest(ticket), int(time.time())):
        return _guest_form(request, ticket, {})
    return _guest_refused(request)


@app.post("/login/guest", response_class=HTMLResponse)
async def guest_login(request: Request):
    form = await request.form()
    ticket = str(form.get("ticket", ""))
    name = " ".join(str(form.get("name", "")).split())
    role, career = str(form.get("role", "")), str(form.get("career", ""))
    location, relocate = (
        "\n".join(line.strip() for line in str(form.get(box, "")).splitlines()
                  if line.strip())[:MAX_LOCATION] for box in ("location", "relocate"))
    languages = [lang for lang in form.getlist("language") if lang in LANGUAGES]
    kept = {"name": name, "role": role, "career": career, "location": location,
            "relocate": relocate, "languages": languages}
    error = ("Enter your name." if not name else
             f"Your name can be at most {guests.MAX_NAME} characters."
             if len(name) > guests.MAX_NAME else
             "Choose a role and a career point." if role not in personas.ROLES
             or career not in personas.CAREERS else "")
    if error:  # the ticket isn't used up: the form can be sent again
        return _guest_form(request, ticket, kept, error, 400)
    if not db.use_guest_ticket(accounts.digest(ticket), int(time.time())):
        return _guest_refused(request)
    setup = GuestSetup()
    _guest_setups[accounts.digest(ticket)] = setup

    def run() -> None:
        try:
            user = guests.create(db, name, role, career, location, languages, setup.say,
                                 relocate=relocate)
            setup.session = db.create_session(user, guests.GUEST_TTL)
        except Exception:
            log.exception("guest setup failed")
            setup.failed = True
            return
        guests.sweep(db)  # others past their day: after, so this guest doesn't wait for it

    threading.Thread(target=run, daemon=True).start()
    return templates.TemplateResponse(request, "guest_setup.html", {
        "ticket": ticket, "back": guests.settings()[1], **setup.shown()})


def _run_pipeline() -> None:
    """Elsewhere than production: this server runs the pipeline itself, on its one database
    (its fetches' jobs, its guests' requests), as the fetching machine's worker does
    production's (the same code: pipeline.Pipeline), for good."""
    pipeline.Pipeline(db, db, say=log.info).run(threading.Event())


@app.post("/preferences/places")
def preference_places(location: Annotated[str, Form()] = "") -> dict[str, list[str]]:
    """Preferences' Lookup: the places its box suggests (places.suggest), one a line."""
    return {"places": places.suggest(location[:MAX_LOCATION])}


MAX_LOCATION = 4000  # the guest form's places, one a line (a Lookup's can be a hundred or so)


@app.post("/login/guest/places")
def guest_places(ticket: Annotated[str, Form()] = "",
                 location: Annotated[str, Form()] = "") -> dict[str, list[str]]:
    """The guest form's Lookup: the places to work its box suggests (places.suggest), one a
    line. Only for a form whose ticket is live (not used up by this), not as an open service."""
    if not db.guest_ticket_live(accounts.digest(ticket), int(time.time())):
        raise HTTPException(403)
    return {"places": places.suggest(location[:MAX_LOCATION])}


class GuestSetup:
    """A guest account being set up (guests.create, in a thread): its stage, for the page
    that waits on it, then its session, or that it failed."""

    def __init__(self) -> None:
        self.started = time.monotonic()
        self.step, self.of, self.text, self.done, self.total = 0, 0, "Starting", 0, 0
        self.session, self.failed = "", False

    def say(self, step: int, of: int, text: str, done: int, total: int) -> None:
        self.step, self.of, self.text, self.done, self.total = step, of, text, done, total

    def shown(self) -> dict[str, Any]:
        part = self.done / self.total if self.total else 0
        return {"step": self.step, "of": self.of, "text": self.text, "done": self.done,
                "total": self.total, "secs": int(time.monotonic() - self.started),
                "percent": round(100 * (max(self.step - 1, 0) + part) / self.of)
                if self.of else 0, "failed": self.failed}


# Guest set-ups under way, by their ticket's digest (the ticket is used up: only the browser
# that sent it has it); gone once the page has been told the outcome. Per server process, as
# the page waiting on one is.
_guest_setups: dict[str, GuestSetup] = {}


@app.get("/login/guest/setup", response_class=HTMLResponse)
def guest_setup(request: Request, ticket: str = ""):
    """How the guest's account setup is going (the setup page asks every second); once done,
    signs them in and sends them to the job list."""
    key = accounts.digest(ticket)
    setup = _guest_setups.get(key)
    if setup and setup.session:
        del _guest_setups[key]
        response = Response(headers={"HX-Redirect": "/"})
        return _session_cookie(response, request, setup.session, guests.GUEST_TTL)
    if setup and setup.failed:
        del _guest_setups[key]
    return templates.TemplateResponse(request, "_guest_setup.html", {
        "ticket": ticket, "back": guests.settings()[1],
        **(setup.shown() if setup else {"failed": True})})


@app.get("/scoring", response_class=HTMLResponse)
def scoring_note(request: Request, seen: int = -1):
    """The job list's note while the user's jobs are being scored in the background (a new
    guest's, a rescore): how far it's got, asked again every SCORING_POLL seconds; once done,
    says so (no more asking). `seen`: how many were scored when the page last asked; if
    more since (or it's done), the list is told to load again ("scored": the rows)."""
    user = request.state.user
    done, total, left, in_round = _progress(user)
    pending = db.score_requested(user)
    moved = seen >= 0 and (done != seen or not pending)
    return templates.TemplateResponse(request, "_scoring.html", {
        "pending": pending, "done": done, "total": total, "eta": left, "poll": SCORING_POLL,
        "in_round": in_round, "chart": {} if in_round else _scoring_chart(user, done)},
        headers={"HX-Trigger": "scored"} if moved else {})


SCORING_POLL = 10  # seconds between the scoring note's asks (and the list's reloads)


class Eta:
    """How long a user's scoring has left, from how fast its count has moved lately: the
    counts the pages ask for (scoring_progress), kept here for WINDOW seconds, a user's
    samples at a time. In memory only (gone with a restart; a transient guess, not data):
    none till two samples MIN_SPAN apart, or while the count stands still."""

    WINDOW, MIN_SPAN = 300.0, 20.0

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock, self._samples = clock, {}
        self._lock = threading.Lock()

    def __call__(self, user: str, done: int, total: int) -> str:
        """The time left, in words ("about 12 min"), or "" when it can't be told."""
        now = self.clock()
        with self._lock:
            samples = [(t, d) for t, d in self._samples.get(user, [])
                       if now - t <= self.WINDOW and d <= done] + [(now, done)]
            self._samples[user] = samples
        (t0, d0), (t1, d1) = samples[0], samples[-1]
        if t1 - t0 < self.MIN_SPAN or d1 <= d0 or done >= total:
            return ""
        return _duration((total - done) * (t1 - t0) / (d1 - d0))


def _duration(seconds: float) -> str:
    if seconds < 60:
        return "under a minute"
    minutes = round(seconds / 60)
    if minutes < 90:
        return f"about {minutes} min"
    return f"about {minutes // 60} h {minutes % 60} min"


eta = Eta()


def _progress(user: str) -> tuple[int, int, str, RoundProgress | None]:
    """`user`'s scoring progress and the time it has left (eta), and their fetch round's
    counts if it's a round's: then its jobs saved of those fetched so far (the time left for
    those: more may come while it fetches), else their fits (scoring_progress)."""
    if (r := db.round_progress(user)) is not None:
        return r.saved, r.fetched, eta(user, r.saved, r.fetched), r
    done, total = db.scoring_progress(user)
    return done, total, eta(user, done, total), None


CHART_BARS = 60  # the scoring chart's most bars: a longer span takes more days a bar
CHART_TAIL = 0.01  # the oldest jobs, up to this share of them, go in one "before" bar


def scoring_chart(days: list[tuple[str, int]], done: int, today: date) -> dict[str, Any]:
    """The scoring note's chart: jobs by the day they were posted (`days`: (YYYY-MM-DD, how
    many), oldest first) up to `today`, a bar per day or per few days, with the `done` scored
    so far filled in from the newest back (they're scored newest first). Posting dates reach
    back years, so the chart starts where all but CHART_TAIL of the jobs are, those before
    it in one bar first ("older"). A bar's height is its count's on a log scale, as a fraction
    of the tallest's (a few weeks hold most jobs: on a straight scale the rest would be flat),
    and its scored part that fraction of it. {} with no jobs."""
    dated = []
    for day, n in days:
        try:
            dated.append((date.fromisoformat(day), n))
        except ValueError:  # not a date: left out
            continue
    if not dated:
        return {}
    total, seen, first = sum(n for _, n in dated), 0, dated[0][0]
    for day, n in reversed(dated):  # where the newest reach all but the tail
        seen += n
        if seen >= total * (1 - CHART_TAIL):
            first = day
            break
    older = sum(n for day, n in dated if day < first)
    end = max(today, dated[-1][0])
    span = (end - first).days + 1
    per = -(-span // CHART_BARS)  # days a bar
    counts = [0] * -(-span // per)
    for day, n in dated:
        if day >= first:
            counts[(day - first).days // per] += n
    if older:
        counts.insert(0, older)
    scored, left = [0] * len(counts), done
    for i in reversed(range(len(counts))):
        scored[i] = min(counts[i], left)
        left -= scored[i]
    top = math.log1p(max(counts))

    def when(i: int) -> str:
        if older and i == 0:
            return f"Before {first:%b %-d, %Y}"
        i -= bool(older)
        start = first + timedelta(days=i * per)
        stop = min(start + timedelta(days=per - 1), end)
        return f"{start:%b %-d}" + (f" to {stop:%b %-d}" if stop > start else "")
    return {"n": len(counts), "first": f"{first:%b %-d, %Y}", "older": bool(older), "bars": [
        {"total": (h := math.log1p(c) / top), "scored": h * d / c if c else 0,
         "older": bool(older) and i == 0,
         "title": f"{when(i)}: {d:,} of {c:,} scored" if c else f"{when(i)}: none posted"}
        for i, (c, d) in enumerate(zip(counts, scored, strict=True))]}


def _scoring_chart(user: str, done: int) -> dict[str, Any]:
    """The chart of `user`'s jobs: a guest's, the last GUEST_JOB_DAYS' only."""
    since = (db.guest_since(user) or "")[:10]
    return scoring_chart([(day, n) for day, n in db.jobs_by_day() if day >= since], done,
                         datetime.now(UTC).date())


@app.exception_handler(UserError)
def _user_error(request: Request, exc: Exception) -> HTMLResponse:
    # 200 so htmx swaps the message into the target instead of silently dropping it
    return templates.TemplateResponse(request, "_error.html", {"message": str(exc)})

# Background jobs report here; the page polls /status.
_status = {"message": "", "busy": False}
_lock = threading.Lock()


def _set_status(message: str, busy: bool) -> None:
    with _lock:
        _status.update(message=message, busy=busy)


class FetchProgress(Tracker):
    """Banner text: sources done, requests and listings so far, and the sources still
    running, with a percentage where the source says how many requests it has left."""

    def show(self) -> None:
        msg = (f"Fetching: {self.finished_count} of {self.total} sources done, "
               f"{self.requests} requests, {self.listings} listings so far")
        if self.running:
            msg += f". Running: {self.running_text()}"
        _set_status(msg, True)


def _run_fetch(user: str) -> None:
    """Admin's Fetch, by `user`: in production, asks the fetching machine's worker for a round (its
    progress shows under Scoring in progress); elsewhere, a round here, its jobs queued for
    this server's pipeline."""
    if db.is_production():
        db._set_sync_state(worker.ASKED_BY, user)
        db._set_sync_state(worker.ASKED, datetime.now(UTC).isoformat(timespec="seconds"))
        _set_status("Asked the fetching machine for a fetch round: it starts within a minute, "
                    "and its scoring shows under Scoring in progress.", False)
        return
    if db.is_worker_store():
        _set_status("Fetching isn't done here: this database is the fetching machine's own, "
                    "and it fetches for production.", False)
        return
    _set_status("Fetching…", True)
    try:
        done = pipeline.fetch_round(cfg, db, db, FetchProgress(len(cfg.sources)))
    except Exception as e:  # otherwise the banner says "Fetching…" forever
        log.exception("fetch failed")
        _set_status(f"Fetch failed: {e}", False)
        return
    msg = f"Fetched {done.listings} listings; {done.queued} queued for scoring."
    if done.errors:
        msg += " Errors: " + "; ".join(f"{k}: {v}" for k, v in done.errors.items())
    for name, w in done.waiting.items():  # UTC: the server's zone needn't be the user's
        msg += " " + sources.waiting_text(name, w) + "."
    _set_status(msg, False)


def _score_all() -> int:
    """Every job's facts and each user's fit where missing, with progress in the banner."""
    def progress(job, result, done: int, total: int) -> None:
        _set_status(f"Scoring… {done:,} of {total:,} ({done * 100 // total}%)", True)

    _set_status("Scoring…", True)
    return scoring.score_unscored(db, progress=progress)


def _run_score() -> None:
    try:
        _set_status(f"Scored {_score_all()}.", False)
    except Exception as e:
        _set_status(f"Scoring failed: {e}", False)


PAGE_SIZE = 100  # jobs per page of the list
# The job list's columns: name, heading, starting width. Shown unless the Columns picker says
# otherwise: all but SOURCE and STATUS.
COLUMNS = [("score", "Score", "5%"), ("role", "Role", "31%"), ("company", "Company", "15%"),
           ("location", "Location", "24%"), ("salary", "Salary", "10%"),
           ("posted", "Freshness", "10%"), ("level", "Level", "8%"), ("source", "Source", "7%"),
           ("status", "Status", "5%")]
DEFAULT_HIDDEN = {"level", "source", "status"}
# Experience levels as the filter and pages name them (classify.LEVELS, then none)
# The Location filter's kinds, in its order: none checked is All
LOCATION_KINDS = {"local": "On-Site", "remote": "Remote", "relocate": "Relocate"}
templates.env.globals["location_kinds"] = LOCATION_KINDS
# The Freshness filter's choices (days), in its order
AGES = (("", "Any age"), ("1", "Past day"), ("2", "Past 2 days"), ("3", "Past 3 days"),
        ("7", "Past week"), ("30", "Past month"))
templates.env.globals["ages"] = AGES
LEVEL_NAMES = {"new-hire": "New Grad", "junior": "Junior", "senior": "Senior",
               "super-senior": "Super-Senior", "unspecified": "Unspecified"}
templates.env.globals["level_names"] = LEVEL_NAMES
templates.env.globals["now"] = time.time  # a guest's hours left
templates.env.globals["flag_names"] = FLAG_NAMES
templates.env.globals["band"] = band  # a score's colour, whatever its verdict
# The Review tab is shown only to users with its feature on (gnfj feature review on)
templates.env.globals["reviewing"] = lambda user: bool(user) and db.has_feature(user,
                                                                              review.FEATURE)


class Filters(BaseModel):
    """The jobs page's filters, as the form sends them. The page keeps them in its URL too,
    so a reload shows the same jobs."""

    q: str = ""
    min_score: str = ""
    max_score: str = ""  # below this
    source: list[str] = []  # "workday" (the whole source) or "workday:rand" (one board)
    company: list[str] = []
    # The kinds of job shown (models.INCLUDES); none: what the filters before it meant
    include: list[str] = []
    # The filters before include (saved defaults, old links): show, the flags applied and
    # unwanted shown besides the rest; hidden_view "1", only jobs from hidden companies and
    # sources; saved "1", only saved jobs; hide_saved "1", no saved jobs; status, the one
    # before show and hidden_view
    show: list[str] = []
    hidden_view: str = ""
    status: str = ""
    saved: str = ""
    hide_saved: str = ""
    loc: list[str] = []  # LOCATION_KINDS' keys; none: All
    remote: str = ""  # the Location filter before loc (saved defaults, old links): "only"...
    unspecified: str = ""  # "1": Local or Relocate also with jobs not saying how they work

    def included(self) -> list[str]:
        """The kinds of job shown, in INCLUDES' order: include, else what the filters before
        it meant (DEFAULT_INCLUDE when none of them is set)."""
        if got := [k for k in INCLUDES if k in self.include]:
            return got
        if self.hiding():
            return ["hidden"]
        if self.saved:
            return ["saved"]
        old = ["other", *([] if self.hide_saved else ["saved"]), *self.shown()]
        return [k for k in INCLUDES if k in old]

    def shown(self) -> list[str]:
        """The old show: the flags shown besides the rest, else what an old `status` meant."""
        show = [RETIRED_FLAGS.get(s, s) for s in self.show]
        return ([s for s in SHOWABLE if s in show]
                or STATUS_ALIASES.get(self.status, {}).get("show", []))

    def hiding(self) -> bool:
        """Only jobs from hidden companies and sources: hidden_view, or an old `status`."""
        return bool(self.hidden_view or STATUS_ALIASES.get(self.status, {}).get("hidden_view"))

    def kinds(self) -> list[str]:
        """The Location filter's kinds checked: loc, else what an old `remote` meant."""
        return ([k for k in self.loc if k in LOCATION_KINDS]
                or LOCATION_ALIASES.get(self.remote, []))
    age: str = ""
    level: list[str] = []  # LEVEL_NAMES' keys; none: any level
    pay: str = ""
    pay_min: str = ""
    pay_max: str = ""
    page: str = ""  # 1 when empty
    sort: str = ""  # columns (db.SORTS), latest first, "-company,score"; empty: best first
    cols: list[str] = []  # the columns shown (not a filter); empty: the default ones
    view: str = ""  # "table", "summary" (a few lines a job); else auto: summary on a small screen

    def visible(self) -> list[str]:
        names = [c for c, _, _ in COLUMNS]
        return [c for c in names if c in self.cols] or [c for c in names if c not in DEFAULT_HIDDEN]

    def _query(self, user: str) -> dict:
        """The filters for db's job queries, for the signed-in `user` (their fit, status and
        hidden companies and sources)."""
        age = int(self.age) if self.age else None
        if db.guest(user):  # a guest's jobs: only the last GUEST_JOB_DAYS'
            age = min(age or GUEST_JOB_DAYS, GUEST_JOB_DAYS)
        return dict(user=user, q=self.q, min_score=int(self.min_score) if self.min_score else None,
                    max_score=int(self.max_score) if self.max_score else None,
                    source=self.source, company=self.company,
                    **self._hidden(user), include=self.included(),
                    location=self.kinds(), unspecified=bool(self.unspecified),
                    max_age_days=age, pay=self.pay,
                    level=[lv for lv in self.level if lv in LEVEL_NAMES],
                    pay_min=float(self.pay_min) if self.pay_min else None,
                    pay_max=float(self.pay_max) if self.pay_max else None,
                    # a new guest's, while the rest are scored elsewhere: those scored so far
                    scored=db.score_requested(user))

    def _hidden(self, user: str) -> dict:
        """What makes a job hidden (include's "hidden"): its company or source hidden, or
        requiring a clearance unless opted in (Preferences). A guest's unseen sources are
        never shown, not even as hidden."""
        return {"hidden_company": db.hidden_companies(user),
                "hidden_source": db.hidden_sources(user),
                "hidden_clearance": not db.include_clearance(user),
                "not_source": sorted(_unseen_sources(user))}

    def companies(self, user: str, found: dict[str, int] | None = None
                  ) -> list[tuple[str, int]]:
        """The companies among the jobs the other filters match (`found`, else looked up), so
        more can be picked; picked ones stay listed (with 0) when nothing else matches them
        now."""
        if found is None:
            found = dict(db.companies(**{**self._query(user), "company": []}))
        return sorted([*found.items(), *((c, 0) for c in self.company if c not in found)],
                      key=lambda cn: (cn[0].lower(), cn[0]))

    def rows(self, user: str) -> dict:
        """The page of jobs to show, and where it is among all that match."""
        with spent("rows"):
            query = self._query(user)  # once: it reads the user's hidden companies and sources
            counts = db.counts(**query)  # the total and the per-company and per-source counts
            pages = max(1, -(-counts.total // PAGE_SIZE))
            page = min(max(1, int(self.page) if self.page.isdigit() else 1), pages)
            jobs = db.jobs(**query, sort=self.sort, limit=PAGE_SIZE,
                           offset=(page - 1) * PAGE_SIZE)
        first = (page - 1) * PAGE_SIZE + 1 if counts.total else 0
        companies = self.companies(user, counts.companies)
        return {"jobs": jobs, "total": counts.total, "page": page, "pages": pages,
                "first": first, "last": first + len(jobs) - 1 if jobs else 0,
                "columns": COLUMNS, "vis": self.visible(),
                # for the Company and Source cells' Only this / Hide: the jobs each would show
                # or hide, among those the other filters match (all pages)
                "company_jobs": dict(companies), "source_jobs": counts.sources,
                "companies": companies}  # for the Company picker


def _relocating(f: Filters, user: str) -> tuple[Filters, bool]:
    """The filters as they apply to `user`, and whether they have places they'd relocate to
    (Preferences): without any, the Location filter's Relocate is off (the page disables it),
    whatever a link or saved default says."""
    if db.match(user).relocate:
        return f, True
    kinds = [k for k in f.kinds() if k != "relocate"]
    return f.model_copy(update={"loc": kinds, "remote": ""}), False


# The old Filters.show's flags: left out unless shown
SHOWABLE = [f for f in FLAGS if f != "saved"]
# The kinds of job (Filters.include), as the Show filter names them
INCLUDE_NAMES = {"other": "Other jobs", "saved": "Saved", "applied": "Application sent",
                 "unwanted": "Not interested", "hidden": "Hidden companies and sources"}
# Flags merged into another, as it (saved defaults and links keep them): ignored is unwanted
RETIRED_FLAGS = {"ignored": "unwanted"}
# The Status filter's old values, as what replaced it (saved defaults and links keep them)
STATUS_ALIASES: dict[str, dict[str, Any]] = {
    "applied": {"show": ["applied"]}, "hidden": {"show": ["unwanted"]},
    "only-hidden": {"hidden_view": True}}


# The filters that can have defaults: not the search, the companies (Preferences has My
# Hidden Companies), the page or the columns.
DEFAULTABLE = ("min_score", "max_score", "loc", "remote", "unspecified", "age", "pay",
               "pay_min", "pay_max", "level", "include", "show", "hidden_view", "status",
               "saved", "hide_saved", "source")
LISTS = ("level", "loc", "include", "show", "source")  # the defaultable filters with several values


def _defaults(query: str) -> dict[str, Any]:
    """Default filters from their saved query, as Filters fields."""
    got = parse_qs(query)
    return {k: (v if k in LISTS else v[0]) for k, v in got.items() if k in DEFAULTABLE}


def _default_query(query: str) -> str:
    """Saved default filters as the job list's form sends them now: an old `remote` as the
    Location kinds it meant, the filters before include as the kinds of job they meant (for
    telling whether the filters are at the defaults)."""
    old = dict(parse_qsl(query))
    OLD = ("remote", "status", "show", "hidden_view", "saved", "hide_saved", "include")
    pairs = [(k, v) for k, v in parse_qsl(query) if k not in OLD]
    if not any(k == "loc" for k, _ in pairs):
        pairs += [("loc", k) for k in LOCATION_ALIASES.get(old.get("remote", ""), [])]
    pairs += [("include", k) for k in Filters(**_defaults(query)).included()]
    return urlencode(pairs)


@app.get("/", response_class=HTMLResponse)
def index(request: Request, f: Annotated[Filters, Query()]):
    # Opened with no filter set (a bare link, Back to defaults): the user's defaults
    user = request.state.user
    if not set(request.query_params) & set(DEFAULTABLE):
        f = Filters(**{**f.model_dump(), **_defaults(db.default_filters(user))})
    f, relocates = _relocating(f, user)
    context = {
        **f.rows(user), "include_names": INCLUDE_NAMES, "default_include": DEFAULT_INCLUDE,
        "f": f,  # rows has the companies too
        "relocates": relocates,  # places to relocate to: else Relocate is off
        # For Back to defaults: the filters it would set, and every filter it resets
        "default_query": _default_query(db.default_filters(user)), "reset_keys": " ".join(
            [*DEFAULTABLE, "company"]),
        "sources": _picker_sources(user),
        # A new guest's jobs still being scored (production): a note, and only scored jobs
        "scoring": (scoring := db.score_requested(user)),
        "progress": (progress := _progress(user) if scoring else (0, 0, "", None)),
        "chart": _scoring_chart(user, progress[0]) if scoring and not progress[3] else {}}
    with spent("render"):
        return templates.TemplateResponse(request, "index.html", context)


def _picker_sources(user: str) -> list[tuple[str, list[tuple[str, str]]]]:
    """The sources picker's tree, without what the user's My Sources hides (or a guest's
    can't see)."""
    hidden = set(db.hidden_sources(user)) | _unseen_sources(user)
    return [(s, [(b, c) for b, c in boards if f"{s}:{b}" not in hidden])
            for s, boards in db.source_tree(sources.BOARDS) if s not in hidden]


# Sources whose jobs guests never see, anywhere: Tech Jobs for Good's come through a paid
# account (TJFG_SESSIONID), not for showing to the public.
GUEST_UNSEEN_SOURCES = frozenset({"techjobsforgood"})


def _unseen_sources(user: str) -> frozenset[str]:
    return GUEST_UNSEEN_SOURCES if db.guest(user) else frozenset()


def _job(job_id: int, user: str):
    """The job with `user`'s fit and status, or None if there's none (or a guest can't see it)."""
    job = db.job(job_id, user)
    return None if job and job.source in _unseen_sources(user) else job


@app.get("/sources", response_class=HTMLResponse)
def sources_page(request: Request):
    return templates.TemplateResponse(request, "sources.html", {
        "tree": db.source_tree(sources.BOARDS), "counts": db.source_counts(),
        "configured": list(cfg.sources), "requests": db.requests_this_month(),
        "limits": {name: c["monthly_requests"] for name, c in cfg.sources.items()
                   if c.get("monthly_requests")}})


def _search_label(params: dict[str, Any]) -> str:
    """An Adzuna search's params, for people: title words, words left out, and the rest."""
    names = {"title_only": "title has", "what": "has", "what_or": "has any of",
             "what_phrase": "has the phrase", "what_exclude": "leaving out",
             "category": "category"}
    return ", ".join(f"{names.get(k, k)} “{v}”" for k, v in params.items())


def _page_ranges(pages: list[int]) -> str:
    """[1, 2, 3, 6, 7] as "1–3, 6–7"."""
    runs: list[list[int]] = []
    for p in pages:
        if runs and p == runs[-1][1] + 1:
            runs[-1][1] = p
        else:
            runs.append([p, p])
    return ", ".join(f"{a}" if a == b else f"{a}–{b}" for a, b in runs)


@app.get("/sources/adzuna", response_class=HTMLResponse)
def adzuna_page(request: Request):
    """Each Adzuna search: what its last fetch read, its totals, and where it resumes."""
    acfg = cfg.sources.get("adzuna", {})
    saved = db.cursors(["adzuna"])["adzuna"]
    rows = []
    from gnfj.fetching.sources import adzuna

    for country, params in adzuna.searches(acfg):
        got = saved.get(adzuna.search_key(country, params), {})
        cursor, stats = got.get("cursor", {}), got.get("stats", {})
        last = stats.get("last", {})
        results = last.get("results", [])
        periods = {}
        for label, days in (("7", 7), ("30", 30)):
            cut = (datetime.now(UTC) - timedelta(days=days - 1)).date().isoformat()
            got_days = [v for d, v in stats.get("days", {}).items() if d >= cut]
            n, jobs = sum(v[0] for v in got_days), sum(v[1] for v in got_days)
            periods[label] = (n, round(jobs / n, 1) if n else None)
        rows.append({"label": _search_label(params), "country": country.upper(),
                     "stats": stats, "last": last, "results": results, "periods": periods,
                     "per_request": round(sum(results) / len(results), 1) if results else None,
                     "all_per_request": round(stats["jobs"] / stats["pages"], 1)
                     if stats.get("pages") else None,
                     "pages": _page_ranges(last.get("pages", [])),
                     "where": "read to the end" if cursor.get("end") else
                     f"resumes after page {cursor['page']}" if cursor.get("page") else
                     "not fetched yet"})
    now = datetime.now(UTC)
    since = (now - timedelta(days=sources.WINDOW_DAYS)).date().isoformat()
    week = sum(db.requests_by_day(since).get("adzuna", {}).values())
    return templates.TemplateResponse(request, "sources_adzuna.html", {
        "rows": rows, "cfg": acfg, "month": db.requests_this_month().get("adzuna", 0),
        "week": week, "window": sources.WINDOW_DAYS})


@app.get("/userscripts/gnfj-import.user.js")
def import_script(request: Request) -> Response:
    """The import script, sending to this gnfj by default. Public: Tampermonkey downloads it
    itself, perhaps without the sign-in cookie, and it holds nothing private."""
    here = str(request.base_url).rstrip("/")
    script = IMPORT_SCRIPT.read_text().replace('const DEFAULT_GNFJ = "http://localhost:8002";',
                                               f"const DEFAULT_GNFJ = {json.dumps(here)};", 1)
    return Response(script, media_type="text/javascript; charset=utf-8")


@app.get("/howto/import", response_class=HTMLResponse)
def howto_import(request: Request):
    return templates.TemplateResponse(request, "howto_import.html", {})


@app.get("/admin", response_class=HTMLResponse)
def admin(request: Request):
    with _lock:
        busy = _status["busy"]
    return templates.TemplateResponse(request, "admin.html", {
        "busy": busy, "guest_logins": db.guest_logins(), "roles": personas.ROLES,
        "careers": personas.CAREERS, **_guest_scoring(), "changed": db.changed_profiles(),
        "last_fetch": _last_fetch(), "worker": _worker()})


def _worker() -> dict[str, Any] | None:
    """For Admin: the version the worker serving this database runs, and since when; None if
    none has said."""
    if not (v := db._sync_state(worker.VERSION)):
        return None
    started = db._sync_state(worker.STARTED)
    return {"version": v, "started_at": datetime.fromisoformat(started) if started else None}


def _last_fetch() -> dict[str, Any] | None:
    """For Admin: the most recent fetch round (as the worker recorded it in this database),
    its times as datetimes and how long it and each source took; None if none yet."""
    rounds = db.fetch_round_history(1)
    if not rounds:
        return None
    r = rounds[0]
    when = {k: datetime.fromisoformat(r[k]) if r[k] else None
            for k in ("requested_at", "started_at", "finished_at")}
    took = lambda a, b: _duration((datetime.fromisoformat(b)  # noqa: E731
                                   - datetime.fromisoformat(a)).total_seconds())
    return {**r, **when,
            "took": took(r["started_at"], r["finished_at"]) if r["finished_at"] else "",
            "sources": [{**x, "took": took(x["started_at"], x["finished_at"])}
                        for x in r["sources"]]}


def _guest_scoring() -> dict[str, Any]:
    """For Admin: each guest's scoring in progress, its start and how far it's got."""
    keys = ("done", "total", "eta", "in_round")
    return {"scoring": [{**r, **dict(zip(keys, _progress(r["email"]), strict=True)),
                         "requested_at": datetime.fromisoformat(r["requested_at"])}
                        for r in db.score_requests_in_progress()]}


@app.get("/admin/guest-scoring", response_class=HTMLResponse)
def guest_scoring(request: Request):
    """Admin's Guest scoring section, asked again every few seconds while any is running."""
    return templates.TemplateResponse(request, "_guest_scoring.html", _guest_scoring())


@app.post("/admin/rescore", response_class=HTMLResponse)
def rescore_changed(request: Request):
    """Admin's Rescore: a scoring request for each user whose preferences changed since their
    jobs were scored (DB.changed_profiles); their stale fits count as unscored, so they're
    scored again in the background, newest first, as a new guest's rest is. The page reloads
    to show them under Scoring in progress."""
    for c in db.changed_profiles():
        db.add_score_request(c["email"])
    return templates.TemplateResponse(request, "_changed_profiles.html",
                                      {"changed": db.changed_profiles()},
                                      headers={"HX-Refresh": "true"})


@app.post("/admin/guest-scoring/stop", response_class=HTMLResponse)
def stop_guest_scoring(request: Request, email: Annotated[str, Form()]):
    """Stop scoring a guest's jobs: their request removed. The fetching machine drops them at
    its next turn (production), this server's own scoring at its next batch (elsewhere); the
    jobs scored so far stay."""
    db.finish_score_request(email)
    return guest_scoring(request)


@app.get("/about", response_class=HTMLResponse)
def about(request: Request):
    return templates.TemplateResponse(request, "about.html", {})


@app.post("/feedback", response_class=HTMLResponse)
def send_feedback(request: Request, message: Annotated[str, Form()] = "",
                  page: Annotated[str, Form()] = ""):
    # An empty one brings the box back saying so (an error would replace the box)
    if message.strip():
        db.add_feedback(request.state.user, page, message.strip())
    return templates.TemplateResponse(request, "_feedback_form.html",
                                      {"page": page, "sent": bool(message.strip())})


@app.get("/feedback", response_class=HTMLResponse)
def feedback(request: Request, q: str = ""):
    return templates.TemplateResponse(request, "feedback.html", {"items": db.feedback(q), "q": q})


# Resumes: the user's own, several, each with its upload time and an optional title.
RESUME_TYPES = (".pdf", ".docx", ".doc", ".odt", ".rtf", ".txt", ".md")
RESUME_MAX_BYTES = 10 * 1024 * 1024


async def _resume_upload(file: UploadFile | None) -> tuple[str, str, bytes]:
    """The upload's file name, type and bytes; UserError for no file, the wrong kind or too big."""
    name = Path(file.filename or "").name if file else ""
    if not name:
        raise UserError("Choose a file first.")
    if not name.lower().endswith(RESUME_TYPES):
        raise UserError(f"{name} isn't a resume file gnfj takes: "
                        f"{', '.join(t.lstrip('.').upper() for t in RESUME_TYPES)}.")
    data = await file.read(RESUME_MAX_BYTES + 1)
    if len(data) > RESUME_MAX_BYTES:
        raise UserError(f"{name} is over {RESUME_MAX_BYTES // 2**20} MB.")
    if not data:
        raise UserError(f"{name} is empty.")
    return name, file.content_type or "application/octet-stream", data


def _resumes_page(request: Request, error: str = "", status_code: int = 200):
    return templates.TemplateResponse(request, "resumes.html", {
        "resumes": db.resumes(request.state.user), "error": error,
        "accept": ",".join(RESUME_TYPES)}, status_code=status_code)


@app.get("/resumes", response_class=HTMLResponse)
def resumes(request: Request):
    return _resumes_page(request)


@app.post("/resumes", response_class=HTMLResponse)
async def upload_resume(request: Request, file: UploadFile | None = None,
                        title: Annotated[str, Form()] = ""):
    try:
        name, kind, data = await _resume_upload(file)
    except UserError as e:
        return _resumes_page(request, str(e), 400)
    db.add_resume(request.state.user, title.strip(), name, kind, data)
    return RedirectResponse("/resumes", 303)


@app.post("/resumes/{resume_id}/replace", response_class=HTMLResponse)
async def replace_resume(request: Request, resume_id: int, file: UploadFile | None = None):
    try:
        name, kind, data = await _resume_upload(file)
    except UserError as e:
        return _resumes_page(request, str(e), 400)
    if not db.replace_resume(request.state.user, resume_id, name, kind, data):
        _404()
    return RedirectResponse("/resumes", 303)


@app.post("/resumes/{resume_id}/delete")
def delete_resume(request: Request, resume_id: int):
    if not db.delete_resume(request.state.user, resume_id):
        _404()
    return RedirectResponse("/resumes", 303)


@app.get("/resumes/{resume_id}")
def resume_file(request: Request, resume_id: int):
    r = db.resume_file(request.state.user, resume_id) or _404()
    return Response(r["data"], media_type=r["content_type"], headers={
        "Content-Disposition": f"inline; filename*=UTF-8''{quote(r['filename'])}"})


# Job applications (My Jobs), saved here or from their folders by `gnfj save-application`;
# marked once sent.
def _applications_page(request: Request, form: dict, error: str = "", status_code: int = 200,
                       sort: str = ""):
    user = request.state.user
    entries = db.applications(user)
    # Each entry's job in brief, as the job list shows it, and what its page highlights
    jobs = {j.id: j for j in db.jobs_by_ids([a["job_id"] for a in entries if a["job_id"]], user)}
    rules = db.match(user)
    highlighted = {i: _term_names(j.description, rules) for i, j in jobs.items()}
    sort = sort if sort in SAVED_SORTS else ""
    return templates.TemplateResponse(request, "applications.html", {
        "applications": entries, "saved": _saved_order(entries, sort, jobs), "form": form,
        "error": error, "jobs": jobs, "highlighted": highlighted,
        "saved_sorts": SAVED_SORTS, "sort": sort}, status_code=status_code)


# The Saved subtab's orders, as its Sort by names them: "" (the default), worked on last first
SAVED_SORTS = {"": "Last worked on", "saved": "Date saved", "posted": "Date posted",
               "score": "Score"}


def _saved_order(entries: list[dict[str, Any]], sort: str = "",
                 jobs: dict[int, Job] | None = None) -> list[dict[str, Any]]:
    """The Saved subtab's entries (not sent), by `sort`: "saved" (last saved first),
    "posted" (its job's newest first), "score" (its job's highest first), those without one
    last, ties as saved; else those with files or notes first, the latest upload or note
    first, then the rest, as they come (last saved first)."""
    def latest(a: dict[str, Any]) -> datetime:
        return max([*(v["saved_at"] for v in a["versions"]),
                    *(n["created_at"] for n in a["notes"])])

    unsent = [a for a in entries if not a.get("sent_at")]  # last saved first
    if sort == "saved":
        return unsent
    if sort in ("posted", "score"):
        def value(a: dict[str, Any]) -> Any:
            job = (jobs or {}).get(a["job_id"])
            return job and (job.posted_at if sort == "posted" else job.score)
        known = [a for a in unsent if value(a) is not None]
        return (sorted(known, key=value, reverse=True)
                + [a for a in unsent if value(a) is None])
    worked = sorted((a for a in unsent if a["versions"] or a["notes"]), key=latest, reverse=True)
    return worked + [a for a in unsent if not (a["versions"] or a["notes"])]


@app.get("/applications", response_class=HTMLResponse)
def applications(request: Request, sort: str = ""):
    return _applications_page(request, {}, sort=sort)


@app.post("/applications", response_class=HTMLResponse)
async def save_application(request: Request, name: Annotated[str, Form()] = "",
                           came_from: Annotated[str, Form()] = "",
                           files: list[UploadFile] | None = None):
    """A new version of an application, from a chosen folder or files. Its name is the
    form's, else the folder's, else its job's entry's; where from is the form's, else the
    folder's provenance file (start-application's), else a job made from its files if it
    isn't in gnfj (folders.job_for)."""
    name, came_from = name.strip(), came_from.strip()
    try:
        saved, folder, provenance = await _application_upload(files)
        user, name = request.state.user, name or folder or None
        where = folders.job_for(db, user, name, saved,
                                db.job_from(came_from) if came_from else provenance)
        db.save_application(user, name, saved, where)
    except UserError as e:
        return _applications_page(request, {"name": name, "came_from": came_from}, str(e), 400)
    return RedirectResponse("/applications", 303)


@app.post("/applications/{app_id}/update", response_class=HTMLResponse)
async def update_application(request: Request, app_id: int,
                             files: list[UploadFile] | None = None):
    """An entry's Upload: files, or a folder's, added to its files as its next version (one
    of the same name replaced; ones the same as its current files left out, and no version
    if nothing changed), for its job. From the page's script (x-upload), an error is
    just the message, shown by the button."""
    try:
        saved, _, _ = await _application_upload(files)
        if not db.update_application(request.state.user, app_id, saved):
            _404()
    except UserError as e:
        if request.headers.get("x-upload"):
            return PlainTextResponse(str(e), 400)
        return _applications_page(request, {}, str(e), 400)
    return RedirectResponse(f"/applications#entry-{app_id}", 303)


async def _application_upload(files: list[UploadFile] | None
                              ) -> tuple[list[tuple[str, str, bytes]], str,
                                         tuple[str | None, str | None, str | None] | None]:
    """A chosen folder's or files' (filename, type, data), the folder's name ("" for files)
    and its provenance file's where from (None without one). Hidden files are left out."""
    saved, folder, provenance = [], "", None
    for f in files or []:
        path = Path(f.filename or "")
        if not path.name:
            continue
        if len(path.parts) > 1:  # chosen as a folder: "Life360/Cover Letter Life360.md"
            folder = folder or path.parts[0]
        data = await f.read(RESUME_MAX_BYTES + 1)
        if path.name == PROVENANCE_FILE:
            provenance = db.provenance(data.decode("utf-8", "replace"))
            continue
        if path.name.startswith("."):  # .DS_Store and the like
            continue
        if len(data) > RESUME_MAX_BYTES:
            raise UserError(f"{path.name} is over {RESUME_MAX_BYTES // 2**20} MB.")
        if any(s[0] == path.name for s in saved):
            raise UserError(f"Two files are named {path.name}: choose one folder's files.")
        saved.append((path.name, media_type(path.name, data), data))
    if not saved:
        raise UserError("Choose its folder or files first.")
    return saved, folder, provenance


@app.post("/applications/{app_id}/notes", response_class=HTMLResponse)
def add_note(request: Request, app_id: int, text: Annotated[str, Form()] = ""):
    if not text.strip():
        return _applications_page(request, {}, "Type the note first.", 400)
    if not db.add_note(request.state.user, app_id, text.strip()):
        _404()
    return RedirectResponse(f"/applications#entry-{app_id}", 303)


@app.post("/applications/notes/{note_id}/delete")
def delete_note(request: Request, note_id: int):
    if not (app_id := db.delete_note(request.state.user, note_id)):
        _404()
    return RedirectResponse(f"/applications#entry-{app_id}", 303)


def _sent_when(sent_on: str) -> str | None:
    """A sent date as chosen (YYYY-MM-DD, the browser's day) as a time to store: midday UTC,
    so it shows as that day. None if none was chosen (now). UserError for a future one (a
    day's leeway: the browser's today can be UTC's tomorrow)."""
    if not sent_on.strip():
        return None
    try:
        day = date.fromisoformat(sent_on.strip())
    except ValueError:
        raise UserError("Choose the date it was sent.") from None
    if day > datetime.now(UTC).date() + timedelta(days=1):
        raise UserError("The date it was sent can't be in the future.")
    return f"{day.isoformat()}T12:00:00+00:00"


@app.post("/applications/{app_id}/sent", response_class=HTMLResponse)
def mark_sent(request: Request, app_id: int, sent_on: Annotated[str, Form()] = ""):
    """Application sent, on the day chosen (today if none): dated, as its latest version
    stands, and its job's status says so."""
    try:
        when = _sent_when(sent_on)
    except UserError as e:
        return _applications_page(request, {}, str(e), 400)
    if not db.mark_sent(request.state.user, app_id, when):
        _404()
    return RedirectResponse(f"/applications#entry-{app_id}", 303)  # now under Application Sent


@app.post("/applications/{app_id}/sent-date", response_class=HTMLResponse)
def application_sent_date(request: Request, app_id: int, sent_on: Annotated[str, Form()]):
    """Change the date an application was sent (My Jobs' or a job's Change date): back to
    the page it was changed on."""
    try:
        when = _sent_when(sent_on)
    except UserError as e:
        return _applications_page(request, {}, str(e), 400)
    if not when:
        return _applications_page(request, {}, "Choose the date it was sent.", 400)
    if not db.set_sent_date(request.state.user, app_id, when):
        _404()
    back = urlparse(request.headers.get("referer", ""))
    if back.path and back.path != "/applications" and back.netloc == request.url.netloc:
        return RedirectResponse(back.path + (f"?{back.query}" if back.query else ""), 303)
    return RedirectResponse(f"/applications#entry-{app_id}", 303)


@app.post("/applications/{app_id}/delete", response_class=HTMLResponse)
def delete_application(request: Request, app_id: int):
    """Delete an entry with no files or notes (its job, if saved, goes back to new)."""
    try:
        if not db.delete_entry(request.state.user, app_id):
            _404()
    except UserError as e:
        return _applications_page(request, {}, str(e), 400)
    return RedirectResponse("/applications", 303)


@app.post("/applications/{app_id}/unsent", response_class=HTMLResponse)
def unmark_sent(request: Request, app_id: int):
    """Undo Application sent (a misclick): no date, new versions allowed again."""
    if not db.unmark_sent(request.state.user, app_id):
        _404()
    return RedirectResponse(f"/applications#entry-{app_id}", 303)  # back under Saved


@app.get("/applications/versions/{version_id}/files/{filename}")
def application_file(request: Request, version_id: int, filename: str):
    f = db.application_file(request.state.user, version_id, filename) or _404()
    kind = f["content_type"]
    if kind.startswith("text/"):  # shown, not downloaded
        kind = "text/plain; charset=utf-8"
    return Response(f["data"], media_type=kind, headers={
        "Content-Disposition": f"inline; filename*=UTF-8''{quote(filename)}"})


@app.get("/preferences", response_class=HTMLResponse)
def preferences(request: Request):
    return templates.TemplateResponse(request, "preferences.html", {
        "prefs": db.preferences(request.state.user), "roles": personas.ROLES,
        "careers": personas.CAREERS,
        "my_sources": _my_sources(request.state.user),
        "defaults": _describe(_defaults(db.default_filters(request.state.user)))})


@app.post("/preferences/default-filters", response_class=HTMLResponse)
async def save_default_filters(request: Request):
    """The job list's "Make these my defaults": the filters it has set now."""
    form = await request.form()
    pairs = [(k, str(v)) for k in DEFAULTABLE for v in form.getlist(k) if str(v)]
    db.set_default_filters(query := urlencode(pairs), request.state.user)
    # The list takes them as its defaults (Back to defaults has nothing to do now)
    return HTMLResponse('<span class="muted">Saved as your defaults.</span>', headers={
        "HX-Trigger": json.dumps({"defaultsSaved": {"query": _default_query(query)}})})


@app.post("/preferences/default-filters/reset")
def reset_default_filters(request: Request):
    db.set_default_filters("", request.state.user)
    return RedirectResponse("/preferences#defaults", 303)


def _describe(d: dict[str, Any]) -> list[tuple[str, str]]:
    """Default filters in the job list's words, for Preferences."""
    words = {"age": dict(AGES), "pay": {"hourly": "Hourly", "not-hourly": "Not hourly"}}
    out = []
    if score := ", ".join([*([f"≥ {d['min_score']}"] if d.get("min_score") else []),
                           *([f"< {d['max_score']}"] if d.get("max_score") else [])]):
        out.append(("Score", score))
    if kinds := Filters(loc=d.get("loc", []), remote=d.get("remote", "")).kinds():
        out.append(("Location", ", ".join(LOCATION_KINDS[k] for k in kinds)))
    for key, label in (("age", "Freshness"), ("pay", "Pay")):
        if d.get(key):
            out.append((label, words[key].get(d[key], d[key])))
    if d.get("pay_min") or d.get("pay_max"):
        out.append(("Pay range", f"{d.get('pay_min') or 'any'} to {d.get('pay_max') or 'any'} "
                                 "a year"))
    if d.get("level"):
        out.append(("Level", ", ".join(LEVEL_NAMES.get(lv, lv) for lv in d["level"])))
    if d.get("source"):  # a whole source, or one of its boards: "workday (rand)"
        out.append(("Sources", ", ".join(
            f"{s} ({b})" if b else s for s, _, b in (v.partition(":") for v in d["source"]))))
    if (kinds := Filters(**d).included()) != list(DEFAULT_INCLUDE):
        out.append(("Show", ", ".join(INCLUDE_NAMES[k] for k in kinds)))
    return out


def _my_sources(user: str) -> list[tuple[str, bool, list[tuple[str, str, bool]]]]:
    """My Sources: each source, whether it's checked, and its boards (board, company, checked).
    Every source with jobs or configured, and any the user hid."""
    hidden = set(db.hidden_sources(user))
    unseen = _unseen_sources(user)
    tree = {s: boards for s, boards in db.source_tree(sources.BOARDS) if s not in unseen}
    for s in (set(cfg.sources) | {h.split(":", 1)[0] for h in hidden}) - unseen:
        tree.setdefault(s, [])
    out = []
    for s in sorted(tree):
        boards = [(b, c, s not in hidden and f"{s}:{b}" not in hidden) for b, c in tree[s]]
        out.append((s, s not in hidden, boards))
    return out


@app.post("/preferences", response_class=HTMLResponse)
async def save_preferences(request: Request):
    # Each Preferences tab sends its own fields; the others stay as they are.
    form = await request.form()
    user = request.state.user
    texts = db.preferences(user) | {name: str(form[name]) for name in userprefs.PREFERENCE_FIELDS
                                    if name in form}
    if "opt_in_listed" in form:  # Opt-In: an unchecked box isn't sent
        texts[userprefs.INCLUDE_CLEARANCE] = "1" if userprefs.INCLUDE_CLEARANCE in form else ""
    if "my_sources_listed" in form:  # My Sources: what's listed and left unchecked is hidden
        texts[userprefs.HIDDEN_SOURCES] = "\n".join(_hidden_sources(
            form.getlist("my_sources_listed"), set(form.getlist("my_source"))))
    try:
        userprefs.parse_match(texts)
    except ValueError as e:
        raise UserError(str(e)) from None
    if (texts[userprefs.PERSONA_ROLE] not in ("", *personas.ROLES)
            or texts[userprefs.PERSONA_CAREER] not in ("", *personas.CAREERS)):
        raise UserError("Choose a role and a career point from the lists.")
    db.save_preferences(texts, user)
    if db.has_feature(user, review.FEATURE):  # a Profile change: the sample carries on
        review.current(db, user)
    if set(form) <= {"home", userprefs.HIDDEN_COMPANIES, "my_source", "my_sources_listed",
                     userprefs.INCLUDE_CLEARANCE, "opt_in_listed"}:  # the job list's, not scoring
        return HTMLResponse('<span class="muted">Saved.</span>')
    return HTMLResponse('<span class="muted">Saved. Jobs already scored keep their scores for '
                        'now; new ones are scored with these.</span>')


@app.get("/companies", response_class=HTMLResponse)
def company_list(request: Request, f: Annotated[Filters, Query()]):
    """The Company filter's choices, for the current other filters."""
    f, _ = _relocating(f, request.state.user)
    return templates.TemplateResponse(request, "_companies.html",
                                      {"companies": f.companies(request.state.user), "f": f})


def _hidden_sources(listed: list[str], checked: set[str]) -> list[str]:
    """From My Sources' boxes: a source with boards and none checked is hidden whole (so boards
    found later stay hidden too); with some checked, the unchecked boards are. A source without
    boards is hidden when unchecked."""
    boards: dict[str, list[str]] = {}
    for entry in listed:
        name, _, board = entry.partition(":")
        boards.setdefault(name, [])
        if board:
            boards[name].append(entry)
    hidden = []
    for name, entries in boards.items():
        if not entries:
            if name not in checked:
                hidden.append(name)
        elif not any(e in checked for e in entries):
            hidden.append(name)
        else:
            hidden += [e for e in entries if e not in checked]
    return hidden


@app.post("/sources/hide", status_code=204)
def hide_source(request: Request, source: Annotated[str, Form()]) -> None:
    """A job row's source Hide: uncheck it in the user's Preferences, My Sources."""
    db.hide_source(source, request.state.user)


@app.post("/companies/hide", status_code=204)
def hide_company(request: Request, company: Annotated[str, Form()]) -> None:
    """The Company filter's Hide: into the user's Preferences, My Hidden Companies."""
    db.hide_company(company, request.state.user)


@app.get("/jobs", response_class=HTMLResponse)
def job_rows(request: Request, f: Annotated[Filters, Query()]):
    f, _ = _relocating(f, request.state.user)
    context = f.rows(request.state.user)
    with spent("render"):
        return templates.TemplateResponse(request, "_rows.html", context)


@app.get("/jobs/{job_id}/highlighted", response_class=PlainTextResponse)
def job_highlighted(request: Request, job_id: int):
    """What the job's page highlights, comma-separated (empty for none): for its title's
    tooltip in the list, asked for when it's hovered, not worked out for every job listed."""
    job = _job(job_id, request.state.user) or _404()
    return ", ".join(_term_names(job.description, db.match(request.state.user)))


@app.get("/jobs/{job_id}", response_class=HTMLResponse)
def job_detail(request: Request, job_id: int):
    job = _job(job_id, request.state.user) or _404()
    # htmx fills the jobs page's side panel with the job alone; otherwise its own page.
    page = "_job.html" if request.headers.get("hx-request") else "job.html"
    return templates.TemplateResponse(request, page, {
        "job": job, **_review_of(request.state.user, job_id),
        "description": _highlighted(job.description, request.state.user),
        **_stages(request.state.user, job)})


def _review_of(user: str, job_id: int) -> dict[str, Any]:
    """For the job panel's Review section: whether the job is in the user's sample in use
    (with the feature on), and their review of it, if any."""
    if not db.has_feature(user, review.FEATURE):
        return {"in_sample": False}
    sample = review.current(db, user)
    if not (sample and db.in_sample(sample["id"], job_id)):
        return {"in_sample": False, "can_review": True}  # Review This
    return {"in_sample": True, "verdicts": review.VERDICTS, "reasons": review.REASONS,
            "review": db.reviews(sample["id"]).get(job_id)}


def _reviewer(request: Request) -> str:
    user = request.state.user
    if not db.has_feature(user, review.FEATURE):
        _404()
    return user


@app.get("/review", response_class=HTMLResponse)
def review_page(request: Request, sort: str = ""):
    """The user's sample in use: pending and reviewed (carried on under the current rules,
    where they changed since), by `sort` (as the job list's: "-score,verdict")."""
    return templates.TemplateResponse(request, "review.html",
                                      _review_list(_reviewer(request), sort))


@app.get("/review/list", response_class=HTMLResponse)
def review_list(request: Request, sort: str = ""):
    return templates.TemplateResponse(request, "_review_list.html",
                                      _review_list(_reviewer(request), sort))


# The Review lists' sortable columns: each row's value for it (None: last either way)
VERDICT_RANK = {"strong": 4, "maybe": 3, "weak": 2, "no": 1, "bad location": 0}
REVIEW_SORTS: dict[str, Callable[[dict[str, Any]], float | None]] = {
    "score": lambda r: r["job"].score,
    "verdict": lambda r: VERDICT_RANK.get(r["job"].verdict or ""),
}


def _sorted_rows(rows: list[dict[str, Any]], sort: str) -> list[dict[str, Any]]:
    """Rows by `sort`, its keys latest first, each "-" first for descending: stably sorted
    by each in turn, the earliest first, so the latest decides and earlier ones break ties."""
    for key in reversed([k for k in sort.split(",") if k.lstrip("-") in REVIEW_SORTS]):
        value, down = REVIEW_SORTS[key.lstrip("-")], key.startswith("-")
        known = [r for r in rows if value(r) is not None]  # sorted (stable, reverse too)
        rows = (sorted(known, key=lambda r: value(r) or 0, reverse=down)
                + [r for r in rows if value(r) is None])   # then those without a value
    return rows


def _review_list(user: str, sort: str = "") -> dict[str, Any]:
    sample = review.current(db, user)
    if not sample:
        return {"sample": None, "pending": [], "reviewed": [], "dismissed": 0, "sort": sort}
    done = db.reviews(sample["id"])
    rows = []
    for s in db.sample_jobs(sample["id"]):
        if job := db.job(s["job_id"], user):
            rows.append({"job": job, "stratum": s["stratum"], "review": done.get(job.id)})
    rows = _sorted_rows(rows, sort)
    dismissed = [r for r in rows if r["review"] and r["review"]["dismissed"]]
    rows = [r for r in rows if not (r["review"] and r["review"]["dismissed"])]
    return {"sample": sample, "pending": [r for r in rows if not r["review"]],
            "reviewed": [r for r in rows if r["review"]], "dismissed": len(dismissed),
            "sort": sort}


@app.post("/review/{job_id}/add", response_class=HTMLResponse)
def add_to_review(request: Request, job_id: int):
    """The job panel's Review This: into the user's sample, and its review form in place."""
    user = _reviewer(request)
    if review.add(db, user, job_id) is None:
        _404()
    job = _job(job_id, user) or _404()
    response = templates.TemplateResponse(request, "_review_added.html", {
        "job": job, **_review_of(user, job_id)})
    response.headers["HX-Trigger"] = "sampled"  # the Review tab's list, if open, reloads
    return response


@app.post("/review/{job_id}", response_class=HTMLResponse)
async def save_review(request: Request, job_id: int):
    """The job panel's Review: what the verdict should be (and/or bad location), why, a note."""
    user = _reviewer(request)
    sample = review.current(db, user)
    if not (sample and db.in_sample(sample["id"], job_id)):
        _404()
    form = await request.form()
    job = _job(job_id, user) or _404()
    note = str(form.get("note", "")).strip()
    if "dismiss" in form:  # declined to review it: out of the lists
        db.save_review(sample["id"], job_id, "", False, [], note, dismissed=True)
        response = templates.TemplateResponse(request, "_review.html", {
            "job": job, **_review_of(user, job_id)})
        response.headers["HX-Trigger"] = "reviewed"
        return response
    if "agree" in form:  # "Its verdict is right": the verdict as it is
        should_be = job.verdict if job.verdict in review.VERDICTS else ""
        bad_location = job.verdict == "bad location"
    else:
        should_be = str(form.get("should_be", ""))
        should_be = should_be if should_be in review.VERDICTS else ""
        bad_location = "bad_location" in form
    if not (should_be or bad_location):  # said in the form, which stays as it is
        return templates.TemplateResponse(request, "_review.html", {
            "job": job, **_review_of(user, job_id),
            "problem": "Pick what the verdict should be, or bad location, or both."})
    reasons = [r for r in form.getlist("reasons") if r in review.REASONS]
    level = str(form.get("level", ""))
    level = level if level in LEVEL_NAMES else None
    if level and level != (job.level or "unspecified") and "level" not in reasons:
        reasons.append("level")  # a different level is what the score got wrong
    db.save_review(sample["id"], job_id, should_be, bad_location, reasons, note,
                   level=level)
    response = templates.TemplateResponse(request, "_review.html", {
        "job": job, **_review_of(user, job_id), "saved": True})
    response.headers["HX-Trigger"] = "reviewed"  # the Review tab's list reloads
    return response


def _term_names(text: str, m: userprefs.MatchConfig) -> list[str]:
    """The terms the job page highlights in the text (key_terms), each once, ignoring case,
    in the order they first appear."""
    seen: dict[str, str] = {}
    for start, end, _ in key_terms(text, m):
        seen.setdefault(text[start:end].casefold(), text[start:end])
    return list(seen.values())


def _highlighted(text: str, user: str) -> Markup:
    """The text, escaped, with its key terms (key_terms, by the user's rules) marked by kind."""
    out, at = [], 0
    for start, end, kind in key_terms(text, db.match(user)):
        out += [escape(text[at:start]),
                Markup('<mark class="kt-{}" title="{}">{}</mark>').format(
                    kind.replace(" ", "-"), kind, text[start:end])]
        at = end
    return Markup("").join([*out, escape(text[at:])])


@app.get("/jobs/{job_id}/folder.zip")
def job_folder_zip(request: Request, job_id: int) -> Response:
    """Download to Jobs Folder: the job's folder (as gnfj start-application writes it) as a
    .zip, to unzip where the user keeps them. Each is logged (who, when), and the stage shows
    it as done."""
    job = _job(job_id, request.state.user) or _404()
    name, files = folders.job_folder(job)
    db.log_folder_download(request.state.user, job.source, job.external_id)
    return Response(folders.zipped(name, files), media_type="application/zip", headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}.zip"})


@app.post("/jobs/{job_id}/steps", response_class=HTMLResponse)
def job_steps(request: Request, job_id: int, other: Annotated[bool, Form()] = False):
    """The job's stage Put posting in My Jobs (_stages.html): the folder's files, as uploading
    it would, as a version of its entry, which saves it too; not for guests. Re-renders the
    stages, and the job's save toggles (`other`: the list row's too)."""
    user = request.state.user
    job = _job(job_id, user) or _404()
    if request.state.guest:
        raise HTTPException(403)
    _put_posting(user, job)
    job = _job(job_id, user) or _404()
    return templates.TemplateResponse(request, "_stages.html", {
        "job": job, "save_oob": True, "other": other, **_stages(user, job)})


def _posting(job: Job) -> dict[str, bytes]:
    """The job's posting as put in My Jobs: its folder's files, as uploading it would."""
    _, files = folders.job_folder(job)
    return {f: text.encode() for f, text in files.items() if f != PROVENANCE_FILE}


def _put_posting(user: str, job: Job) -> None:
    """The job's posting (_posting) as a version of its My Jobs entry, which saves the job
    too."""
    posted = [(f, media_type(f, data), data) for f, data in _posting(job).items()]
    db.save_application(user, None, posted, (job.source, job.external_id, job.url))


@app.get("/jobs/{job_id}/my-jobs")
def job_in_my_jobs(request: Request, job_id: int) -> RedirectResponse:
    """A saved job's "In My Jobs": its entry in My Jobs (My Jobs itself if it has none)."""
    job = _job(job_id, request.state.user) or _404()
    entry = db.my_jobs_entry(request.state.user, job.source, job.external_id)
    return RedirectResponse(f"/applications#entry-{entry}" if entry else "/applications", 303)


@app.post("/jobs/{job_id}/flag", response_class=HTMLResponse)
def job_flag(request: Request, job_id: int, flag: Annotated[Flag, Form()],
             on: Annotated[str, Form()] = "", view: Annotated[str, Form()] = "",
             where: Annotated[str, Form()] = "row", other: Annotated[bool, Form()] = False,
             sent_on: Annotated[str, Form()] = "", files: Annotated[bool, Form()] = False):
    """Turn one of the user's flags on the job on (`on` "1") or off. `sent_on`: with
    application sent on, the day it was sent (sentdialog.ts asks). Saving, and application
    sent (a job is one or the other), put its posting in My Jobs (a guest's: the entry alone).
    Unsaving a job whose entry has files (and nothing else keeping it) deletes them with it,
    so it asks first: nothing changes, and the response says so (an "unsave-has-files" event,
    unsavedialog.ts), until `files` says to go ahead. Not when its only files are its
    posting as saving put it there (at any version): that can be put there again."""
    user = request.state.user
    job = _job(job_id, user) or _404()
    turn_on = on == "1"
    try:
        sent_when = _sent_when(sent_on) if flag == "applied" and turn_on else None
    except UserError as e:
        return HTMLResponse(f'<p class="bad-location">{e}</p>', 400)
    # Saved and sent jobs are in My Jobs. Unsaving takes the job out, unless its entry has
    # files or notes or is sent: then it stays (kept), and says so.
    kept = asks = False
    if flag in ("saved", "applied") and turn_on:  # either is in My Jobs
        if request.state.guest:
            db.add_to_my_jobs(user, job.source, job.external_id)
        elif not db.posting_in_my_jobs(user, job.source, job.external_id):
            _put_posting(user, job)
    elif flag == "saved" and (job.saved or job.applied):
        files = files or db.entry_files_are(user, job.source, job.external_id, _posting(job))
        asks = not files and db.entry_keeps(user, job.source, job.external_id) == {"files"}
        kept = not asks and not db.remove_from_my_jobs(user, job.source, job.external_id,
                                                       files=files)
    if not kept and not asks:
        db.set_flag(job_id, flag, turn_on, user)
        if sent_when and (entry := db.my_jobs_entry(user, job.source, job.external_id)):
            db.set_sent_date(user, entry, sent_when)
        job = _job(job_id, user) or _404()
    if view == "save":  # a save toggle; `other`: the job's other one is shown too
        stages = where == "panel" or other  # the panel is shown: its stages too
        response = templates.TemplateResponse(request, "_save_response.html", {
            "job": job, "where": where, "other": other, "kept": kept, "asks": asks,
            "stages": stages, **(_stages(user, job) if stages else {})})
        if asks:
            entry = db.my_jobs_entry(user, job.source, job.external_id)
            response.headers["HX-Trigger"] = json.dumps({"unsave-has-files": {
                "slot": f"save-{where}-{job.id}", "entry": f"/applications#entry-{entry}"}})
        return response
    if view == "stages":  # Application sent, a stage (_stages.html)
        return templates.TemplateResponse(request, "_stages.html", {
            "job": job, "save_oob": True, "other": other, **_stages(user, job)})
    return templates.TemplateResponse(request, "_status.html", {
        "job": job, "save_oob": True, "kept": kept})


def _stages(user: str, job: Job) -> dict[str, Any]:
    """For the job's stages (_stages.html): its posting in My Jobs (its entry has files), when
    its application was sent, its My Jobs entry, when its folder was last downloaded."""
    return {"posting": db.posting_in_my_jobs(user, job.source, job.external_id),
            "downloaded_at": db.folder_downloaded_at(user, job.source, job.external_id),
            "sent_at": db.sent_at(user, job.source, job.external_id),
            "entry": db.my_jobs_entry(user, job.source, job.external_id)}


@app.post("/fetch", response_class=HTMLResponse)
def fetch(request: Request, bg: BackgroundTasks):
    return _start(request, bg, partial(_run_fetch, request.state.user))


@app.post("/score", response_class=HTMLResponse)
def score(request: Request, bg: BackgroundTasks):
    return _start(request, bg, _run_score)


BOOT = uuid.uuid4().hex[:8]  # differs after every restart


@app.get("/api/dev/reload")
def dev_reload() -> dict[str, str]:
    """Under `serve --reload` only, else 404: a token that changes when the server restarts
    (after a .py change) or a page file changes. Pages poll it and reload. It looks at the
    templates and ui/dist, not ui/src: a .ts edit shows once esbuild has bundled it."""
    if os.environ.get(config.LIVE_RELOAD_ENV) != "1":
        raise HTTPException(404)
    files = [*TEMPLATE_DIR.glob("*.html"), *UI_DIST.glob("*.js")]
    newest = max((f.stat().st_mtime_ns for f in files), default=0)
    return {"token": f"{BOOT}:{newest}"}


@app.get("/flares", response_class=HTMLResponse)
def flares(request: Request):
    """Under the top bar: a red flare for each source failing in fetch rounds, till it's
    dismissed (or the source succeeds)."""
    failures = [{**f, "since": datetime.fromisoformat(f["since"]),
                 "error": sources.plain_error(f["error"])} for f in db.source_failures()]
    return templates.TemplateResponse(request, "_flares.html", {"failures": failures})


@app.post("/flares/dismiss", response_class=HTMLResponse)
def dismiss_flare(request: Request, source: Annotated[str, Form()]):
    db.dismiss_source_failure(source, request.state.user)
    return flares(request)


@app.get("/status", response_class=HTMLResponse)
def status(request: Request):
    with _lock:
        s = dict(_status)
    return templates.TemplateResponse(request, "_banner.html", {"s": s})


def _start(request: Request, bg: BackgroundTasks, fn) -> HTMLResponse:
    with _lock:
        busy = _status["busy"]
    if not busy:
        _set_status("Starting…", True)
        bg.add_task(fn)
    return status(request)


def _404():
    raise HTTPException(404)


class ImportedListing(BaseModel):
    """A job read from a page by the userscript (userscripts/gnfj-import.user.js)."""

    # Unknown fields are an error: a newer script talking to an older server must fail
    # loudly, not silently drop what it doesn't know (that lost bookmarks' "saved" status).
    model_config = ConfigDict(extra="forbid")
    source: str
    external_id: str
    company: str = ""
    title: str
    url: str
    description: str = ""
    location: str = ""
    remote: bool | None = None
    posted_at: datetime | None = None
    status: Literal["saved", "applied", "hidden"] | None = None  # "saved" for bookmarks


@app.post("/api/listings")
def import_listings(request: Request, listings: list[ImportedListing]) -> dict[str, int]:
    # A JSON content type forces a CORS preflight, which this app never grants, so other
    # web pages can't post here; the userscript's GM_xmlhttpRequest isn't bound by CORS.
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        raise HTTPException(415, "send application/json")
    new = db.upsert_listings(Listing(**li.model_dump(exclude={"status"})) for li in listings)
    # Reported so the userscript can check its statuses actually landed.
    wanted = [li for li in listings if li.status]
    # As the flags that replaced them: hidden is unwanted (not interested)
    saved = sum(db.set_flag_by_key(li.source, li.external_id,
                                   "unwanted" if li.status == "hidden" else li.status, True,
                                   request.state.user)
                for li in wanted)
    if saved != len(wanted):
        raise HTTPException(500, f"set status on {saved} of {len(wanted)} jobs")
    for li in wanted:  # saved jobs are in My Jobs
        if li.status == "saved":
            db.add_to_my_jobs(request.state.user, li.source, li.external_id)
    return {"received": len(listings), "new": new, "saved": saved}
