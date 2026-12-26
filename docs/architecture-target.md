# Architecture: where it's going

The organization being worked toward, in increments. `architecture.md` is how it is today.

Top to bottom: where jobs come from, the worker's pipeline (one line, left to right, its
queues in the line), and production with the web app. Yellow: stored in the worker's own Postgres
(its fetch store, e.g. on a NAS). Blue: stored in production's Postgres (e.g. on Render).

```mermaid
flowchart TB
  SRC["Job sources<br/>Adzuna, Workday, Eightfold, HN, ..."]

  subgraph WORKER["Worker machine: one task, gnfj worker. Stages run concurrently"]
    direction LR
    FETCH["1 Fetching<br/>8:00, 13:00,<br/>or Admin's Fetch"]
    Q1[("fetched")]
    SCORE["2 Scoring<br/>facts, from<br/>the job alone"]
    Q2[("scored")]
    FIT["3 Fitting<br/>each user's rules,<br/>round-robin"]
    Q3[("fitted")]
    SAVE["4 Saving<br/>in chunks"]
    FETCH --> Q1 --> SCORE --> Q2 --> FIT --> Q3 --> SAVE
  end

  FSTATE[("fetch state<br/>request counts, cursors, search hits")]
  PERSONAS{{"Personas<br/>persona definitions, gazetteer, tech vocabulary<br/>ships with the code"}}

  subgraph PROD["Production (e.g. Render)"]
    direction LR
    JOBS[("Jobs<br/>jobs, facts, fits")]
    PREFS[("User prefs<br/>rules")]
    INBOX[("score_requests<br/>the worker's inbox")]
    WEBDATA[("Web data<br/>users, sessions, flags,<br/>My Jobs, resumes, ...")]
    WEB["Web app<br/>+ web data module"]
  end

  BROWSER["Browser<br/>users, guests, admin"]

  SRC -->|HTTP| FETCH
  FETCH <-.->|moves with each job| FSTATE
  FETCH -.->|skip jobs already in| JOBS
  PERSONAS -.-> SCORE
  PERSONAS -.-> FIT
  PREFS -.->|rules| FIT
  INBOX -->|guest sign-in, Rescore| FIT
  SAVE ==>|chunks: the only writer| JOBS
  SAVE -.->|close done requests| INBOX

  WEB -->|reads| JOBS
  WEB <-->|Preferences| PREFS
  WEB -->|sign-in, Rescore, Fetch| INBOX
  WEB <--> WEBDATA
  BROWSER --> WEB

  classDef worker fill:#fff3c4,stroke:#b08800,color:#000
  classDef prod fill:#dbeafe,stroke:#1d4ed8,color:#000
  class Q1,Q2,Q3,FSTATE worker
  class JOBS,PREFS,INBOX,WEBDATA prod
```

- Fetching is the expensive work, so each fetched job is persisted at once (fetched), with
  the fetch state; nothing downstream ever makes it fetch again. Scoring and fitting are
  cheap and are redone from their queue after a stop.
- The worker's store holds only in-flight items: each leaves once saved to Jobs.
- Facts come from the job alone; fits need a user's rules (User prefs). Guests are never in
  a fetch: their requests come from sign-in.
- Open: imported jobs (the userscript), which reach the web app, not the worker.
