# Architecture

**The fetch job (`gnfj worker`) is a pipeline of four concurrent stages**, each in a thread of
its own, with a queue between each pair; none waits for another to finish:

1. **Fetch**: read the sources; each job is persisted at once in the fetch store's queue.
2. **Score**: each job's facts, from the job alone.
3. **Fit**: each user's fit, by their rules, round-robin across users (a guest's or a
   Rescore's request interleaves with a fetch's jobs).
4. **Write to the app's database**: the only writer of jobs, in chunks per source (fits per
   user and source), a pass at a time, each job chunk followed at once by its fits (a fit
   refers to its job's row, so it's written after it).

Where gnfj's parts run, what each reads and writes. Top to bottom: where jobs come from, the
worker's pipeline (one line, left to right), and production with the web app. Yellow: stored
in the worker's own Postgres (its fetch store, e.g. on a NAS). Blue: stored in production's
Postgres (e.g. on Render). `architecture-target.md` is where it's going.

```mermaid
flowchart TB
  SRC["Job sources<br/>Adzuna, Workday, Eightfold, HN, ..."]

  subgraph WORKER["Worker machine: one task, gnfj worker (fetching/pipeline.py). Stages run concurrently"]
    direction LR
    FETCH["1 Fetch<br/>8:00, 13:00,<br/>or Admin's Fetch"]
    Q1[("fetched<br/>persisted")]
    SCORE["2 Score<br/>facts, from<br/>the job alone"]
    Q2["scored<br/>in memory"]
    FIT["3 Fit<br/>each user's rules,<br/>round-robin"]
    Q3["fitted<br/>in memory"]
    SAVE["4 Write to the app's database<br/>chunks per source,<br/>fits per user"]
    FETCH --> Q1 --> SCORE --> Q2 --> FIT --> Q3 --> SAVE
  end

  FSTATE[("fetch state<br/>request counts, cursors, search hits")]
  PERSONAS{{"Personas (gnfj/personas)<br/>persona definitions, gazetteer, tech vocabulary<br/>ships with the code"}}

  subgraph PROD["Production (e.g. Render)"]
    direction LR
    JOBS[("Jobs (jobs/store.py)<br/>jobs, facts, fits")]
    PREFS[("User prefs (userprefs/store.py)<br/>rules")]
    INBOX[("score_requests (fetching/store.py)<br/>the worker's inbox")]
    WEBDATA[("Web data (web/webdata.py)<br/>users, sessions, flags,<br/>My Jobs, resumes, ...")]
    WEB["Web app<br/>web/app.py"]
  end

  BROWSER["Browser<br/>users, guests, admin; import userscript"]

  SRC -->|HTTP| FETCH
  FETCH <-.->|with each batch| FSTATE
  FETCH -.->|skip jobs already in| JOBS
  PERSONAS -.-> SCORE
  PERSONAS -.-> FIT
  PREFS -.->|rules| FIT
  INBOX -->|guest sign-in, Rescore,<br/>a round's regular users| FIT
  JOBS -.->|jobs lacking facts:<br/>imported ones| SCORE
  SAVE ==>|the only writer of jobs| JOBS
  SAVE -.->|close done requests| INBOX

  WEB -->|reads; imports write jobs| JOBS
  WEB <-->|Preferences| PREFS
  WEB -->|sign-in, Rescore, Fetch| INBOX
  WEB <--> WEBDATA
  BROWSER --> WEB

  classDef worker fill:#fff3c4,stroke:#b08800,color:#000
  classDef prod fill:#dbeafe,stroke:#1d4ed8,color:#000
  class Q1,FSTATE worker
  class JOBS,PREFS,INBOX,WEBDATA prod
```

- Fetching is the expensive work, so each fetched job is persisted at once (fetched), with
  the fetch state; nothing downstream ever makes it fetch again. Scoring and fitting are
  cheap: their queues are in memory, redone from `fetched` after a stop.
- The worker's store holds only in-flight items: each leaves once saved to Jobs.
- Facts come from the job alone; fits need a user's rules (User prefs). Guests are never in
  a fetch: their requests come from sign-in.
- One database class, `gnfj.db.DB`, composed of each owner's part (`jobs/store.py`,
  `fetching/store.py`, `userprefs/store.py`, `web/webdata.py`): each has its own tables and
  the SQL that writes them, on a shared connection (`store.py`). Every database gets every
  part's tables; each is written only where its owner runs.
- Imported jobs (the userscript) are still written into Jobs by the web app; the pipeline
  gives them their facts. Bringing them through the pipeline is planned.
- A web app on a database of its own (local, tests) runs the same pipeline in its own
  process, that one database serving as both stores. On production's database, or on a
  worker's own store, it neither runs the pipeline nor
  fetches: the worker does.
