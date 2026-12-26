# gnfj

A job aggregator. It pulls listings from public job boards and APIs (Greenhouse, Lever, Ashby,
Workday, Hacker News "Who is hiring?", USAJobs, ReliefWeb and more) into Postgres or SQLite,
and scores each one against your criteria with plain rules (no LLM), so every reason is a fact
from the listing. A FastAPI + htmx web UI, for one person or several.

- **Scoring by rules**: work mode, location (matched by where a place is, not only its name),
  the kind of role, your skills and languages, and an Avoid list; the About page explains the
  points.
- **Sources**: about twenty job boards and APIs, a userscript for sites with no API, and tools to
  find and add a company's board.
- **A background worker**: fetching, scoring and saving as a pipeline of concurrent stages, on
  a machine of its own or in the web app's process.
- **My Jobs and applications**: saved jobs, notes and dates; a folder per application, with a
  resume and cover letter whose every claim quotes its source.
- **Guests**: a signed one-time link gives a visitor an account of their own, seeded from a
  persona, deleted after a day.

## Architecture

[docs/architecture.md](docs/architecture.md): a diagram of where the parts run and what each
reads and writes, the worker's pipeline, and the databases.
[docs/architecture-target.md](docs/architecture-target.md) is where it's going.

## Quick start

Needs [uv](https://docs.astral.sh/uv/) and Node.js.

```sh
uv sync
npm install && npm run bundle            # the web pages' scripts (TypeScript)
cp config.example.toml config.toml       # then edit: sources, searches, filters
./gnfj adduser you@example.com           # a user to sign in as
uv run gnfj fetch hn                     # fetch a source (all of them take a while)
uv run gnfj serve                        # http://127.0.0.1:8002
```

## Documentation

- [docs/GUIDE.md](docs/GUIDE.md): setup, use, scoring, sources, job applications, guests,
  analysis.
- [docs/DEPLOY.md](docs/DEPLOY.md): on Render, with a worker machine for fetching.
- [docs/DEVELOPERS.md](docs/DEVELOPERS.md): a local environment, databases, tests.
- [worker-task-scripts/README.md](worker-task-scripts/README.md): the worker's scheduled
  tasks on Windows + WSL.

## License

MIT: [LICENSE](LICENSE). Third-party data and libraries: [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).
