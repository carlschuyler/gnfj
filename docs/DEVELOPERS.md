# Developing gnfj

A local environment of its own: its own databases, nothing shared with production's (the
site's Postgres, and the worker's fetch store). How the parts fit:
[architecture.md](architecture.md). Setting up and using it: [GUIDE.md](GUIDE.md).

## Databases

- `GNFJ_APP_DATABASE_URL`: the app's database (jobs, their facts and fits, users, preferences,
  flags, My Jobs, ...). A `postgresql://` URL, or a SQLite file's path. Unset: `config.toml`'s
  `db_path` (`gnfj.db`, SQLite).
- `GNFJ_FETCH_DATABASE_URL`: the fetch store (the fetch state, and the queue of fetched jobs
  not yet saved to the app's database). Unset: the app's database.

## Fetching locally, on SQLite

### A. One SQLite file, no worker (simplest)

```
unset GNFJ_APP_DATABASE_URL GNFJ_FETCH_DATABASE_URL   # both: gnfj.db
./run-dev.sh
```

The web app runs the pipeline (scoring, fitting, saving) in its own process, as the worker
does in production. Fetch with Admin → Fetch, or from another shell:

```
./gnfj fetch hn        # a round, limited to these sources (all of them take long)
```

Sources that need keys (Adzuna, USAJobs, ReliefWeb, Tech Jobs for Good; [GUIDE.md, Sources](GUIDE.md#sources)) need
them in the environment. A round reads only the sources due under their own request limits.

### B. With a worker, as production does

```
export GNFJ_APP_DATABASE_URL=gnfj.db          # a path: a SQLite file
export GNFJ_FETCH_DATABASE_URL=gnfj-fetch.db  # the fetch store, a file of its own
./gnfj worker                                 # one shell: fetch rounds at config.toml's
                                              # [worker] fetch_times, and the pipeline
./run-dev.sh                                  # another
```

The worker marks the app's database as served by a worker (`sync_state`'s `production` row),
for good: from then on the web app neither runs the pipeline nor fetches there, and Admin's
Fetch asks the worker. Its first start runs no round, only notes the time; Admin's Fetch
starts one within a minute. Back to A: delete that row (`DELETE FROM sync_state WHERE name =
'production'` in `gnfj.db`), and don't run the worker.

### SQLite's limits (untested)

The pipeline runs its stages in three threads, and on SQLite they share one connection with the
web server's threads: one thread's transaction can take
in another's statements. The tests drive the pipeline single-threaded on SQLite; the threaded
test is on Postgres. Errors such as "database is locked", or a transaction within a
transaction, are possible, most of all in B, where two processes share the app's file. Sturdier:
a local Postgres (e.g. in Docker) as `GNFJ_APP_DATABASE_URL`, used as in A.

## Checks

Tests: `./test-everything.sh` runs `./test-backend.sh` (pytest, ruff), `./test-frontend.sh`
(TypeScript), `./test-postgres.sh` (a throwaway Postgres in Docker) and `./smoke-local.sh`
(builds the image and checks every page answers); arguments pick parts, e.g.
`./test-everything.sh backend frontend`.

## WSL2

Keep the clone on the Linux filesystem, not `/mnt/c` (slow, and SQLite locking there is
unreliable). Windows browsers reach `serve` at `localhost:8002` through WSL's port
forwarding.

## Lint and timing

```sh
uv run pytest
uv run ruff check src tests
```

Timing: every response has a `Server-Timing` header (`db`: the SQL statements' milliseconds and
count; `total`), shown in the browser's developer tools (Network, Timing). Statements slower
than `GNFJ_SLOW_SQL_MS` (default 100; 0 logs every one) are logged with their SQL, not their
arguments: run those through `EXPLAIN ANALYZE` to see whether an index would help.
