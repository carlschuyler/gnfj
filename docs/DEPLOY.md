# Deploying gnfj

The site on Render, with fetching on a machine of your own. First [set it up](GUIDE.md#setup).

## Deploy (Render), with a worker machine

The site runs on Render with its own Postgres (production): the one store of jobs, with
everything else on the site. Fetching runs on a machine of your own, in `gnfj worker`, whose own store
is a Postgres of its own, e.g. on a NAS ([architecture.md](architecture.md)).

Each environment has its own databases; nothing is copied between environments.

- **The app's database** (`GNFJ_APP_DATABASE_URL`; production's: Render's Postgres): the
  jobs, their facts and each user's fits; users, preferences and defaults, job flags (saved,
  applied, unwanted: "not interested"), My Jobs, resumes, feedback; scoring requests.
- **The fetch store** (`GNFJ_FETCH_DATABASE_URL`; production's: the worker's own Postgres, set
  on the worker machine): the worker's fetch state (request counts, cursors, search hits) and the jobs
  fetched but not yet saved to the app's database. Unset, it's the app's database (one
  database for both, as for local development).

Setting up on Render (once):

1. A Postgres. Its external URL is the worker's `GNFJ_APP_DATABASE_URL`.
2. A web service from an existing image: `docker.io/<GNFJ_REGISTRY>:latest`. Environment:
   `GNFJ_APP_DATABASE_URL` = the Postgres's internal URL, `PORT=8000`, and `FORWARDED_ALLOW_IPS=*` (Render ends HTTPS at its proxy; this has the server
   trust the proxy's `X-Forwarded-Proto`, so the sign-in cookie is Secure and the import script
   gets an `https://` address). No config file to set up: the image has `config.toml` (the
   site reads its sources for My Sources and the Admin page's Fetch). Health check path:
   `/login`.
3. A user, against production:
   `GNFJ_APP_DATABASE_URL=<its external URL> ./gnfj adduser you@example.com`. Then set your Preferences on the site.
4. A domain (optional): the web service's Settings > Custom Domains, add it (Render adds
   `www.` too). At your DNS provider, with any proxying off so Render can issue the
   certificate: the domain and `www`, each a CNAME to the service's `onrender.com` host (or
   the A record Render shows for the apex). Then Verify on Render.

Deploying: commit, then `deploy/image.sh` (refuses with uncommitted changes or commits on
origin not pulled here; runs every test; builds `$GNFJ_REGISTRY` (required, e.g. `your-dockerhub-user/gnfj`) for linux/amd64 and pushes it as
the version and `latest`; tags the commit `release-v<version>`; pushes the branch). Then on
Render, the web service: Manual Deploy > Deploy latest reference. The first connection of the
new code migrates production's database. Deploy before pushing to main: the script pushes.

The worker machine runs three tasks ([`worker-task-scripts/`](../worker-task-scripts/README.md), whose README has the setup): hourly, an update
to the latest release (`deploy/image.sh`'s tag), restarting the worker; daily, `gnfj prune`
(jobs no source has listed for 30 days, and old fetch history, deleted); and `gnfj worker`,
with `GNFJ_APP_DATABASE_URL` at production's database and `GNFJ_FETCH_DATABASE_URL` at its
fetch store. It's a pipeline of four concurrent stages (`fetching/pipeline.py`,
[architecture.md](architecture.md)): fetch → score → fit → write to the app's database, each in a thread
of its own, with a queue between each pair.

- **Fetching**: a round at each of `config.toml`'s `[worker] fetch_times` (its local
  time; a missed one as soon as it's running again), or when Admin's Fetch asks
  (within a minute). It skips jobs production already has (unless they're due for fetching
  again), and keeps each job it fetches in the worker's store at once, with the fetch state:
  fetching is the expensive work, so it's never done again for a failure further down. Its
  writes go in chunks that never cross a source (one source's jobs every 1,000, or every 10
  seconds; still-listed jobs and search hits 500 at a time).
- **Scoring**: each job's facts, from the job alone (and any job in production without
  them: one imported there).
- **Fitting**: each user's fit, by their rules in production, round-robin: every fetched job
  for every regular user, in turn with each scoring request (a guest's at sign-in, Admin's
  Rescore, and each regular user's from a round: those cover the jobs already there that
  lack a fit under the user's rules now). Admin's Scoring in progress shows each request.
- **Saving**: the only writer of jobs to production, in chunks of at most 500 (saved every
  few seconds) that never cross a source or a user: one source's jobs with their facts, then
  each user's fits for them, each chunk committed on its own; then off the worker's store. It never touches a job's
  flags or anything users made on the site.

By hand: `./gnfj fetch` (one round into this database's queue; `--full` now and then).
