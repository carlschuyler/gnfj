import argparse
import getpass
import io
import json
import logging
import os
import shutil
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TextIO

from gnfj import accounts, config, find, folders, scoring, version
from gnfj.db import DB, PROVENANCE_FILE
from gnfj.errors import UserError
from gnfj.fetching import pipeline, sources
from gnfj.fetching.progress import Tracker
from gnfj.jobs.store import PRUNE_DAYS
from gnfj.text import media_type


def main() -> None:
    p = argparse.ArgumentParser(prog="gnfj", description="Job aggregator with rule-based scoring")
    p.add_argument("-c", "--config", help="default: config.toml")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    f = sub.add_parser("fetch", help="one fetch round: pull listings from the configured "
                       "sources into the fetch store's queue, for the "
                       "worker to score, fit and save to the app's database "
                       "($GNFJ_APP_DATABASE_URL; the fetch store: $GNFJ_FETCH_DATABASE_URL, "
                       "else the app's database)")
    f.add_argument("only", nargs="*", help="limit to these sources")
    f.add_argument("--full", action="store_true",
                   help="read every listing page, not only up to jobs already fetched "
                   "(Eightfold), to see jobs taken down and refresh old ones")

    s = sub.add_parser("score", help="score unscored listings that pass the filter")
    s.add_argument("-n", "--limit", type=int)
    s.add_argument("--rescore", action="store_true",
                   help="rescore every job, e.g. after editing Preferences or the rules")
    s.add_argument("--days", type=int, metavar="N",
                   help="with --rescore: only jobs from the last N days (posted, else first "
                   "seen, as the Freshness filter goes)")
    s.add_argument("--user", help="only this user's fit (default: every user with rules)")

    sm = sub.add_parser("sample", help="draw a user's sample of jobs to review the scores of "
                        "(the Review tab), replacing any before: spread over sources, their "
                        "searches and fetch days, and scores")
    sm.add_argument("--user", help="whose (default: the only user)")
    sm.add_argument("--size", type=int, default=100)
    sm.add_argument("--seed", type=int, help="for drawing the same sample again")
    sm.add_argument("--yes", action="store_true",
                    help="replace the sample in use without asking (it's kept, done)")

    ft = sub.add_parser("feature", help="turn a feature on or off for a user, e.g. review "
                        "(the Review tab)")
    ft.add_argument("name")
    ft.add_argument("state", choices=["on", "off"])
    ft.add_argument("--user", help="whose (default: the only user)")

    a = sub.add_parser("assign-shared", help="make the preferences, job statuses and scores "
                       "from before they were per user this user's (once, after upgrading)")
    a.add_argument("--user", help="whose they become (default: the only user)")

    fd = sub.add_parser("find", help="find a company's job board and add it to the config")
    fd.add_argument("query", nargs="+", help="company name, or a careers or job-board URL")
    fd.add_argument("--company", help="display name to store (default: the name searched for)")

    dc = sub.add_parser("discover", help="list job boards not in the config that jobs already "
                        "fetched (from other sources) or My Jobs entries link to, best fits "
                        "first, and offer to add them")
    dc.add_argument("--user", help="whose fits and My Jobs (default: the only user)")
    dc.add_argument("-n", "--limit", type=int, default=30, help="show this many "
                    "(default: %(default)s)")

    pr = sub.add_parser("prune", help="delete the jobs no source has listed for --days, except "
                        "those in someone's My Jobs, with their scores, fits and flags; and "
                        "fetch history (search hits, stage times, fetch rounds, request "
                        "counts) older than that, in both databases")
    pr.add_argument("--days", type=int, default=PRUNE_DAYS,
                    help="keep this many days' (default: %(default)s)")

    cp = sub.add_parser("copy-db", help="copy jobs and scores from a SQLite file into the "
                        "configured database, which must have no jobs yet")
    cp.add_argument("sqlite_file", type=Path)

    au = sub.add_parser("adduser", help="add a web UI user or reset their password (prompts)")
    au.add_argument("user", help="an email or any other user name")

    st = sub.add_parser("start-application", help="start a job application's folder from a job "
                        "in gnfj: its posting, and where it came from (which save-application "
                        "records)")
    st.add_argument("job", type=int, help="the job's number in gnfj")
    st.add_argument("--name", help="the folder's name (default: Company - Role)")

    sa = sub.add_parser("save-application", help="save a job application's folder (posting, "
                        "resume, cover letter) to the database as its next version; once sent, a "
                        "version after sending (the one sent stays)")
    sa.add_argument("folder", type=Path, help="the folder; its name is the application's")
    sa.add_argument("--user", help="whose it is (default: the only user)")
    sa.add_argument("--from", dest="came_from", metavar="JOB_ID_OR_URL",
                    help="where the job came from: its id in gnfj, or its URL (a job in gnfj "
                    "if one has that URL); default: what start-application wrote in the "
                    "folder, else kept as it was; a job not in gnfj is added to it, made from the "
                    "folder: its name (Company - Role) and its .txt files (posting, URL, "
                    "Location: line)")

    cc = sub.add_parser("check-claims", help="check that each claim in a job application's "
                        "claims.json quotes its source, word for word")
    cc.add_argument("folder", type=Path)
    cc.add_argument("--profile", type=Path, default=Path("_Profile"),
                    help="the user's notes, CV and resume (default: %(default)s)")
    cc.add_argument("--user", help="whose it is, for the Resumes page (default: the only user)")

    cd = sub.add_parser("cv-draft", help="print a resume.json drafted from the faceted CV "
                        "(cv.yaml) for the facets given")
    cd.add_argument("cv", type=Path, help="the CV (cv.yaml)")
    cd.add_argument("--focus", default="", help="facets, comma-separated (facets.yaml's keys)")
    cd.add_argument("--full", action="store_true", help="include the full CV's detail")

    for command, what in (("render-resume", "resume.json"), ("render-letter", "letter (.md)")):
        rp = sub.add_parser(command, help=f"render a {what} as a PDF; print its pages")
        rp.add_argument("source", type=Path)
        rp.add_argument("pdf", type=Path)
        if command == "render-letter":
            rp.add_argument("--profile", type=Path, default=Path("_Profile"),
                            help="signs the letter with its signature.png, if there "
                            "(default: %(default)s)")

    sub.add_parser("worker", help="the fetching machine's one long-running process: "
                        "serves production's scoring requests, and runs a fetch round at each "
                        "of config.toml's [worker] fetch_times (a missed one as soon as it's "
                        "running again)")

    gl = sub.add_parser("guest-link", help="print a one-time guest link, as the linking site "
                        "makes them (signed with $GNFJ_GUEST_KEY: the server's must match)")
    gl.add_argument("--base", default="http://localhost:8002",
                    help="the gnfj it's into (default: %(default)s, serve's)")
    gl.add_argument("--minutes", type=int, default=5, help="good for (default: %(default)s)")

    sv = sub.add_parser("serve", help="run the web UI")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8002)
    sv.add_argument("--reload", action="store_true")

    args = p.parse_args()
    # What runs as a task or a server, not to a terminal (a task's log, a host's): each line
    # stamped with when. Not what prints something to use (guest-link's link).
    if args.cmd in LOGGED:
        for name in ("stdout", "stderr"):
            stream = getattr(sys, name)
            if not stream.isatty():
                setattr(sys, name, StampedLines(stream))
    # Each message starts a fresh line, so a warning (a source skipping a job, say) doesn't
    # land in the middle of the fetch's status line
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format=(CLEAR if sys.stderr.isatty() else "")
                        + "%(levelname)s %(name)s: %(message)s")
    cfg = config.load(args.config)

    try:
        _run(args, cfg)
    except UserError as e:
        sys.exit(f"gnfj: {e}")
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        sys.exit(130)


def _run(args: argparse.Namespace, cfg: config.Config) -> None:
    match args.cmd:
        case "fetch":
            _fetch(cfg, args.only, args.full)
        case "score":
            if args.days is not None and not args.rescore:
                raise UserError("--days goes with --rescore")
            db = DB(cfg.database)
            users = ([accounts.normalize_username(args.user)] if args.user
                     else db.users_with_rules())
            if not users or not any((m := db.match(u)).locations or m.skills for u in users):
                raise UserError("No scoring rules yet: add places and skills on the web "
                                "UI's Preferences page.")
            if args.rescore:
                n = scoring.rescore_all(db, users, progress_line("rescoring"), days=args.days)
                end_progress()
                print(f"rescored {n}")
                return

            def progress(job, result, done, total):
                print(f"{done * 100 // total:3d}% {result.score:3d} {result.verdict:12} "
                      f"{result.work_mode:7} {job.company} — {job.title}")

            n = scoring.score_unscored(db, limit=args.limit, progress=progress, users=users)
            if n == 0:
                print("Nothing to score: every job has a score.")
            else:
                print(f"scored {n}")
        case "sample":
            from gnfj import review

            db = DB(cfg.database)
            user = _the_user(db, args.user)
            if old := review.current(db, user):
                done, total = review.progress(db, old)
                print(f"{user}'s sample from {old['created_at'][:10]} (rules "
                      f"{old['rules_version']}): {done} of {total} reviewed.")
                if not args.yes:
                    if not sys.stdin.isatty():
                        raise UserError("a sample is in use: --yes to replace it")
                    if input("Draw a new one? This one is kept, marked done. [y/N] ").strip()\
                            .lower() not in ("y", "yes"):
                        print("kept it")
                        return
            sample_id = review.draw(db, user, args.size, args.seed)
            jobs = db.sample_jobs(sample_id)
            by_source: dict[str, int] = {}
            for j in jobs:
                name = j["stratum"].split(" | ", 1)[0]
                by_source[name] = by_source.get(name, 0) + 1
            print(f"{user}: sample {sample_id}, {len(jobs)} jobs, from {len(by_source)} "
                  "sources")
            for name, n in sorted(by_source.items()):
                print(f"  {name} {n}")
        case "feature":
            db = DB(cfg.database)
            user = _the_user(db, args.user)
            db.set_feature(user, args.name, args.state == "on")
            print(f"{user}: {args.name} {args.state}")
        case "assign-shared":
            db = DB(cfg.database)
            user = _the_user(db, args.user)
            got = db.assign_shared(user)
            print(f"{user}: {got['preferences']} preferences, {got['statuses']} job statuses, "
                  f"{got['fits']} scores")
        case "find":
            _find(args, cfg)
        case "discover":
            _discover(args, cfg)
        case "adduser":
            _adduser(args, cfg)
        case "worker":
            _worker(args, cfg)
        case "prune":
            _prune(args.days, cfg)
        case "start-application":
            _start_application(args, cfg)
        case "save-application":
            _save_application(args, cfg)
        case "check-claims" | "cv-draft" | "render-resume" | "render-letter":
            _applying(args, cfg)
        case "copy-db":
            if not args.sqlite_file.is_file():  # DB() would create an empty one
                raise UserError(f"no such file: {args.sqlite_file}")
            if Path(cfg.database).resolve() == args.sqlite_file.resolve():
                raise UserError(f"{args.sqlite_file} is the configured database already")
            jobs, scores = DB(cfg.database).copy_from(DB(args.sqlite_file))
            print(f"copied {jobs} jobs, {scores} scores")
        case "guest-link":
            from gnfj import guests

            print(guests.link(args.base, args.minutes))
        case "serve":
            import uvicorn

            if args.reload:  # the reloader's server process inherits this
                os.environ[config.LIVE_RELOAD_ENV] = "1"
            uvicorn.run("gnfj.web.app:app", host=args.host, port=args.port, reload=args.reload)


def _fetch(cfg: config.Config, only: list[str] | None = None, full: bool = False) -> None:
    """One fetch round into the fetch store's queue (gnfj fetch)."""
    jobs = DB(cfg.database)
    own = jobs if cfg.fetch_database == cfg.database else DB(cfg.fetch_database)
    status = StatusLine(len(cfg.sources)) if sys.stdout.isatty() else None
    done = pipeline.fetch_round(cfg, own, jobs, status, only, full)
    for name, w in done.waiting.items():  # in this machine's time zone
        print(sources.waiting_text(name, w, w.until.astimezone()))
    print(f"{done.listings} listings, {done.queued} queued for the worker")
    for name, err in done.errors.items():
        print(f"  {name}: {err}", file=sys.stderr)


class StatusLine(Tracker):
    """A line per finished source (`workday 230`), under a status line rewritten in place:
    `[5/12] 312 requests, 230 listings: workday 40%, hn`."""

    def finished(self, source: str, count: int, error: str | None) -> None:
        if error:  # in full, on stderr, so it stays above the status line
            print(f"{CLEAR}{source} FAILED: {error}", file=sys.stderr, flush=True)
        else:
            said = f" ({self.notes[source]})" if self.notes.get(source) else ""
            print(f"{CLEAR}{source} {count}{said}")

    def show(self) -> None:
        if not self.running:
            print(CLEAR, end="", flush=True)
            return
        line = (f"[{self.finished_count}/{self.total}] {self.requests} requests, "
                f"{self.listings} listings: {self.running_text()}")
        width = shutil.get_terminal_size().columns - 1  # a wrapped line can't be rewritten
        print(CLEAR + line[:width], end="", flush=True)


CLEAR = "\r\033[K"  # to the start of the line, then erase it


LOGGED = {"fetch", "score", "worker", "serve", "prune"}  # commands that write logs


class StampedLines(io.TextIOBase):
    """A text stream that starts each line written to `out` with the local date and time
    (2026-12-02 14:05:09), for logs: everything gnfj writes, its own and logging's and the
    web server's, without each having to say when."""

    def __init__(self, out: TextIO) -> None:
        self._out, self._fresh = out, True  # _fresh: at the start of a line

    def write(self, text: str) -> int:
        for part in text.splitlines(keepends=True):
            if self._fresh:
                self._out.write(datetime.now().strftime("%Y-%m-%d %H:%M:%S "))
            self._out.write(part)
            self._fresh = part.endswith("\n")
        return len(text)

    def flush(self) -> None:
        self._out.flush()

    def isatty(self) -> bool:
        return False

    def fileno(self) -> int:
        return self._out.fileno()

    @property
    def encoding(self) -> str:  # type: ignore[override]
        return self._out.encoding


def progress_line(what: str) -> Callable[[int, int], None]:
    """progress(done, total) for a long step: on a terminal, one line rewritten in place
    (end_progress() after); otherwise (a log, a pipe) a line at the start and every 10%."""
    tty, shown = sys.stdout.isatty(), [-1]

    def show(done: int, total: int) -> None:
        pct = done * 100 // max(total, 1)
        text = f"{what} {done:,}/{total:,} ({pct}%)"
        if tty:
            print(CLEAR + text, end="", flush=True)
        elif pct // 10 > shown[0]:
            shown[0] = pct // 10
            print(text, flush=True)
    return show


def end_progress() -> None:
    if sys.stdout.isatty():
        print(CLEAR, end="", flush=True)


def _worker(args: argparse.Namespace, cfg: config.Config) -> None:
    import threading

    from gnfj.fetching import worker

    say = lambda m: print(m, flush=True)  # noqa: E731
    app, store = cfg.database, cfg.fetch_database
    jobs = DB(app)
    jobs.mark_production()  # served by this worker: its web app neither fetches nor scores
    jobs._set_sync_state(worker.VERSION, version.running())
    jobs._set_sync_state(worker.STARTED, datetime.now(UTC).isoformat(timespec="seconds"))
    DB(store).mark_worker_store()  # its queue: no web app's pipeline takes from it
    print(f"worker: fetch rounds at {', '.join(cfg.fetch_times)} (local time) queued in "
          f"{_where_db(store)}; saved to {_where_db(app)}", flush=True)
    fetching, stop = threading.Event(), threading.Event()

    def fetch() -> pipeline.FetchRound:
        # what Admin's Fetch asked for, if anything: this round
        jobs._exec("DELETE FROM sync_state WHERE name IN (?, ?)", (worker.ASKED, worker.ASKED_BY))
        done = pipeline.fetch_round(cfg, DB(store), DB(app))
        say(f"{done.listings} listings, {done.queued} queued"
            + "".join(f"; {n}: {e}" for n, e in done.errors.items()))
        return done

    def asked() -> tuple[str, str | None] | None:  # when Admin's Fetch asked, and who
        at = jobs._sync_state(worker.ASKED)
        return None if at is None else (at, jobs._sync_state(worker.ASKED_BY))

    threading.Thread(target=worker.fetch_rounds, daemon=True, name="fetching",
                     args=(DB(store), cfg.fetch_times, fetch),
                     kwargs={"say": say, "stop": stop, "fetching": fetching,
                             "asked": asked, "shown": jobs if store != app else None}
                     ).start()
    pipeline.Pipeline(DB(store), jobs, fetching, say).run(stop)


def _prune(days: int, cfg: config.Config) -> None:
    """Jobs no source has listed for `days`, out of the app's database; fetch history older
    than that out of both (each table's count printed), and their space made reusable."""
    if days < 1:
        raise UserError("--days must be at least 1")
    before = (datetime.now(UTC) - timedelta(days=days)).isoformat(timespec="seconds")
    app = DB(cfg.database)
    n = app.prune_jobs(before)
    print(f"{_where_db(cfg.database)}: {n:,} jobs not listed since {before[:10]} deleted",
          flush=True)
    if n:
        app.vacuum(["jobs", "scores", "fits", "job_statuses"])
    targets = [(cfg.database, app)]
    if cfg.fetch_database != cfg.database:
        targets.append((cfg.fetch_database, DB(cfg.fetch_database)))
    for url, db in targets:
        counts = db.prune_history(before)
        print(f"{_where_db(url)}: history before {before[:10]} deleted: "
              + ", ".join(f"{table} {c:,}" for table, c in counts.items()), flush=True)
        db.vacuum([table for table, c in counts.items() if c])


def _the_user(db: DB, given: str | None) -> str:
    """`given` (a user name), or the only user there is."""
    if given:
        return accounts.normalize_username(given)
    users = db.user_names()
    if len(users) != 1:
        raise UserError(f"say which user with --user: there are {len(users)} "
                        f"({', '.join(users) or 'none'})")
    return users[0]


def _where_db(url: str) -> str:
    """A database for showing: a URL without its password, or a file name."""
    from urllib.parse import urlsplit

    if not url.startswith(("postgres://", "postgresql://")):
        return url
    parts = urlsplit(url)
    port = parts.port or 5432
    return f"{parts.scheme}://{parts.username or ''}@{parts.hostname}:{port}{parts.path}"


def _adduser(args: argparse.Namespace, cfg: config.Config) -> None:
    """A new user, or a new password (which ends their sessions)."""
    user = accounts.normalize_username(args.user)
    if not user:
        raise UserError(f"not a valid user name: {args.user!r}")
    password = getpass.getpass(f"Password for {user}: ")
    if len(password) < accounts.MIN_PASSWORD:
        raise UserError(f"use at least {accounts.MIN_PASSWORD} characters")
    if password != getpass.getpass("Repeat password: "):
        raise UserError("the passwords don't match")
    existed = DB(cfg.database).save_user(user, accounts.hash_password(password))
    print(f"{'Password reset (sessions ended)' if existed else 'Added'}: {user}")


def _start_application(args: argparse.Namespace, cfg: config.Config) -> None:
    db = DB(cfg.database)
    job = db.job(args.job)
    if not job:
        raise UserError(f"no job {args.job} in this database")
    name, files = folders.job_folder(job, args.name)  # as the job panel's download
    folder = Path(name)
    if folder.exists():
        raise UserError(f"{folder} already exists: move it aside, or choose another --name")
    folder.mkdir()
    for filename, text in files.items():
        (folder / filename).write_text(text)
    print(f"started {folder.resolve()}: {job.title} — {job.company}")


def _save_application(args: argparse.Namespace, cfg: config.Config) -> None:
    folder: Path = args.folder
    if not folder.is_dir():
        raise UserError(f"no such folder: {folder}")
    files = [(f.name, media_type(f.name, data := f.read_bytes()), data)
             for f in sorted(folder.iterdir())
             if f.is_file() and not f.name.startswith(".") and f.name != PROVENANCE_FILE]
    if not files:
        raise UserError(f"{folder} has no files")
    db = DB(cfg.database)
    user = accounts.normalize_username(args.user) if args.user else ""
    if not user:
        users = db.user_names()  # see _the_user
        if len(users) != 1:
            raise UserError("say whose it is with --user" if users else "add a user first")
        user = users[0]
    name = _name_on_disk(folder)
    came_from = folders.job_for(
        db, user, name, files, db.job_from(args.came_from) if args.came_from
        else _provenance(folder))
    saved = db.save_application(user, name, files, came_from)
    print(f"saved {saved['name']} version {saved['version']} for {user} ({len(files)} files)"
          + (f", from {_where(came_from)}" if came_from else ""))


def _applying(args: argparse.Namespace, cfg: config.Config) -> None:
    """The application tools (the apply extra)."""
    try:
        from gnfj.applying import claims, cv_draft, render_letter, render_resume
        from gnfj.applying import sources as app_sources
    except ImportError as e:
        raise UserError("the application tools need the apply extra: uv sync --extra apply") \
            from e
    match args.cmd:
        case "cv-draft":
            focus = [f.strip() for f in args.focus.split(",") if f.strip()]
            json.dump(cv_draft.draft_file(args.cv, focus, args.full), sys.stdout, indent=2,
                      ensure_ascii=False)
            print()
            return
        case "render-resume" | "render-letter":
            if args.cmd == "render-resume":
                n = render_resume.render_file(args.source, args.pdf)
            else:
                sig = args.profile / render_letter.SIGNATURE
                n = render_letter.render_file(args.source, args.pdf, sig if sig.is_file() else None)
            print(f"{args.pdf}: {n} page{'s' if n > 1 else ''}")
            return
    folder: Path = args.folder
    if not folder.is_dir():
        raise UserError(f"no such folder: {folder}")
    db = DB(cfg.database)
    user = _the_user(db, args.user) if args.user or db.user_names() else ""
    resume = app_sources.newest_resume(args.profile, _uploaded_resume(db, user))
    srcs = app_sources.gather(folder, args.profile, resume)
    results = claims.check(claims.load(folder), srcs)
    print(claims.report(results), end="")
    if any(r.problem for r in results):
        sys.exit(1)


def _uploaded_resume(db: DB, user: str):
    """The user's newest resume on the Resumes page, as a source; None if there's none."""
    from gnfj.applying.sources import Resume

    rows = db.resumes(user) if user else []
    for r in rows:
        f = db.resume_file(user, r["id"])
        if f and f["content_type"] == "application/pdf":
            return Resume(f"the Resumes page ({r['filename']})", r["uploaded_at"], f["data"])
    return None


def _provenance(folder: Path) -> tuple[str | None, str | None, str | None] | None:
    """Where start-application said the folder's job came from; None if it didn't."""
    f = folder / PROVENANCE_FILE
    return DB.provenance(f.read_text()) if f.is_file() else None


def _where(came_from: tuple[str | None, str | None, str | None]) -> str:
    source, external_id, url = came_from
    return url if url else f"job {source}:{external_id}"


def _name_on_disk(folder: Path) -> str:
    """The folder's name as the directory spells it, not as typed: on a case-insensitive file
    system (macOS) "COnfiz" opens Confiz."""
    folder = folder.resolve()
    return next((e.name for e in folder.parent.iterdir()
                 if e.name.lower() == folder.name.lower() and e.samefile(folder)), folder.name)


def _find(args: argparse.Namespace, cfg: config.Config) -> None:
    query = " ".join(args.query)
    with sources.client(cfg.throttle) as client:
        boards, failed = find.find(client, query)
    for source, err in failed.items():
        print(f"couldn't check {source}: {err}", file=sys.stderr)
    if not boards and failed:
        raise UserError(f"no board found for {query!r}, but some couldn't be checked")
    if not boards:
        raise UserError(f"no board found for {query!r}. Try its careers page URL.")
    find.show(boards, cfg.sources)
    is_url = query.startswith(("http://", "https://"))
    for b in _picks(boards, args.config):
        if find.configured(cfg.sources, b):
            print(f"{b.source} {b.slug}: already in config")
            continue
        company = args.company or b.name or ("" if is_url else query)
        find.add_to_config(Path(args.config), b, company)
        print(f"added {b.source} {b.slug}")


def _picks[T](items: list[T], config_path: str) -> list[T]:
    """The items the user picks by number to add to the config; none if not a terminal."""
    if not sys.stdin.isatty():
        return []
    try:
        picks = input(f"Add which to {config_path}? (numbers, blank for none) ").split()
    except (EOFError, KeyboardInterrupt):
        print()
        return []
    for pick in picks:
        if not pick.isdigit() or not 1 <= int(pick) <= len(items):
            raise UserError(f"not one of the numbers above: {pick}")
    return [items[int(p) - 1] for p in picks]


def _discover(args: argparse.Namespace, cfg: config.Config) -> None:
    """Candidates from the database; each picked is checked against its ATS before it's
    added, as `find` does."""
    from gnfj import discover

    db = DB(cfg.database)
    cands = discover.candidates(db, _the_user(db, args.user), cfg.sources)
    if not cands:
        print("No boards to discover: every board jobs link to is in the config.")
        return
    shown = cands[:args.limit]
    discover.show(shown)
    if len(cands) > len(shown):
        print(f"... and {len(cands) - len(shown)} more (--limit)")
    picked = _picks(shown, args.config)
    if not picked:
        return
    with sources.client(cfg.throttle) as client:
        for c in picked:
            found, err = find.probe_all(client, c.source, [c.slug])
            if not found:
                print(f"{c.source} {c.slug}: " + (f"couldn't check ({err})" if err
                                                   else "no such board"))
                continue
            find.show(found, cfg.sources)
            find.add_to_config(Path(args.config), found[0], found[0].name or c.company)
            print(f"added {c.source} {c.slug}")
