# Using gnfj

Setting it up, using it, and how it scores and fetches. Deploying: [DEPLOY.md](DEPLOY.md);
developing: [DEVELOPERS.md](DEVELOPERS.md); how the parts fit: [architecture.md](architecture.md).

## Setup

```sh
uv sync
cp config.example.toml config.toml       # then edit: sources, searches, filters (no secrets)
npm install && npm run bundle              # the web pages' scripts (TypeScript); needs Node.js
export ADZUNA_APP_ID=... ADZUNA_APP_KEY=... # optional
export USAJOBS_API_KEY=... USAJOBS_EMAIL=... # optional; email the key was issued to
export TJFG_SESSIONID=...                  # optional; Tech Jobs for Good premium
export RELIEFWEB_APPNAME=...               # optional; approved ReliefWeb API appname
export GNFJ_APP_DATABASE_URL=postgresql://user:pass@host:5432/gnfj  # optional; else SQLite at db_path
export GNFJ_FETCH_DATABASE_URL=postgresql://…  # optional: the fetch store; else the app's database
```

The web UI needs a signed-in user. Add one (or reset a password) with
`./gnfj adduser you@example.com`, or `./adduser.sh` for several; there's no self-registration.
Passwords are scrypt hashes in the same format as Snooze News's, so a Snooze News user can be copied over.

The tables are created on first use. `gnfj copy-db gnfj.db` copies jobs, statuses and scores
from a SQLite file into an empty `GNFJ_APP_DATABASE_URL` database.

`_Profile/` holds your resume, `criteria.md` and `skills.md`, your notes. The scoring rules
are kept in the database and edited on the UI's **Preferences** page (see [Scoring](#scoring)).

`gnfj.db` and `.envrc` are gitignored. `config.toml` holds no secrets (those come from the
environment), and the image carries it, so deploying updates it.

## Use

```sh
uv run gnfj fetch                 # all sources; or `gnfj fetch greenhouse hn`
uv run gnfj score -n 20           # scores unscored jobs (fetch already scores the new ones)
uv run gnfj serve                 # http://127.0.0.1:8002
./run-dev.sh                      # the same, for development: reloads on changes (see below)
```

`./run-dev.sh` rebuilds and type-checks the pages' TypeScript (`ui/src`) as it changes and
serves with `--reload`: the server restarts when a `.py` file changes, and open pages reload
themselves (their title ends in DEV), also after a template or script change.

`./gnfj` runs gnfj without `uv run`, with the shell's environment (load `.envrc` into your
shell first; no script reads it). With no arguments it starts the UI; otherwise it passes
them on (`./gnfj fetch`, `./gnfj score -n 20`).

The UI also has Fetch / Score buttons, per-job rescore, and status tracking
(new / saved / application sent / hidden). Application sent is the same as the job's My Jobs
entry being sent (with the date): setting either sets both, and undoing either undoes
both.

## Job applications

A folder per job (`gnfj start-application <job>`, or the job panel's Download to Jobs Folder),
drafted with an assistant following `skills/job-application/SKILL.md`, under the rules in
`src/gnfj/applying/rules.md`. The tools it uses (`uv sync --extra apply`; the dev setup has
them):

```sh
uv run gnfj cv-draft --focus backend,ai _Profile/cv.yaml > "Acme - Engineer/resume.json"
uv run gnfj render-resume "Acme - Engineer/resume.json" "Acme - Engineer/Pat Doe Resume Acme.pdf"
uv run gnfj render-letter "Acme - Engineer/Cover Letter Acme.md" "Acme - Engineer/Cover Letter Acme.pdf"
uv run gnfj check-claims "Acme - Engineer"   # each claim in claims.json quotes its source
uv run gnfj save-application "Acme - Engineer"   # to My Jobs, once you're happy with it
```

The cover letter is built from up to 3 salient points (`points.md`), yours to edit. Every
claim in the resume and letter cites its source with a verbatim quote (`claims.json`), and
`check-claims` confirms each quote is in its source. The resume is laid out by RenderCV
(its engineeringresumes theme), the letter to match it.

## Scoring

`gnfj score` checks each job against your rules, without a model, so it takes seconds and
every reason is a fact from the listing. The rules are edited on the UI's Preferences page:
home places, top-choice and other places (regions like "Front Range" or "Europe" spelled
out as the place names listings use), skills, and languages with levels. The About page
explains the points.

- **Work mode:** remote, hybrid, onsite or unknown, from the listing's wording.
- **Location:** a top-choice place (bonus), another listed place or a place you'd relocate
  to, or remote and open to the US or worldwide. The job list's Location filter: All, or any
  of Local (home places), Remote (open to the US) and Relocate. Anything else is **bad location**. An unstated location isn't.
- **Points for:** the kind of role, your skills mentioned in the listing, domain words
  (geopolitics, news, national security…), languages you're fluent in, contract work.
- **Points against:** a language you don't have (or not at the level needed), a required
  security clearance, common technologies you don't list among your skills, and terms on
  your Avoid list (more in the title than the text). Experience
  level doesn't count, unless you choose a career point (below); the Level filter (and each
  user's default filters) picks levels.
- **Persona** (optional, Preferences > Profile): a role (Programmer, Manager in tech,
  Geopolitical analyst, Translator) and a career point (Intern, Recent grad, Junior, Senior,
  Executive), defined in `personas.py`. The role replaces the title kinds and domain words
  above, and decides whether unlisted technologies cost points (Programmer only) and whether
  contract work earns them (Translator only). The career point gives +10 for the level wanted,
  −20 for two or more levels off, and +10 for its title words (internship, entry level,
  director…). With no persona, scoring is as above.

After changing Preferences, run `gnfj score --rescore`.

Places: a job's location is matched part by part ("Richmond, VA; Glendale Heights, IL")
against each list of places by where it is, not only by name (`places.resolve`, from the same
GeoNames data as Lookup): a ZIP code, a state, a county, a country or the city after a
neighborhood says where; a list's entries ("Glendale, CO", "Colorado") are placed the same
way. A name that's somewhere else doesn't match ("Glendale" in "Glendale Heights, Illinois"
for a list around Denver); a place within 15 miles of one of the list's does, named or not;
a name with nothing saying where is an incomplete match (a top choice: +5, not +10). The
explanation says which. `uv run python tools/place_matches.py USER` compares it with
matching names alone, on the configured database (read only). `config.SCORING_VERSION` is
raised when scoring changes like this, so Admin lists every profile to rescore.

## Sources

| Source     | Key needed | Notes |
|------------|------------|-------|
| greenhouse | no  | board slug from `boards.greenhouse.io/<slug>` |
| lever      | no  | slug from `jobs.lever.co/<slug>` |
| ashby      | no  | slug from `jobs.ashbyhq.com/<slug>` |
| hn         | no  | latest "Who is hiring?" thread; title/location parsed from first line |
| remotive   | no  | remote jobs; rate-limit politely |
| himalayas  | no  | remote jobs search; `country` and `employment_type` params filter |
| adzuna     | yes | descriptions are truncated snippets |
| workday    | no  | career site URL `https://<tenant>.<wdN>.myworkdayjobs.com/<site>`; one request per job |
| linguistlist | no | linguistics jobs RSS (latest 20; mostly academic) |
| workable   | no  | account slug from `apply.workable.com/<slug>`; one request per job |
| bamboohr   | no  | subdomain from `<slug>.bamboohr.com/careers`; one request per job; verify the org |
| smartrecruiters | no | company from `careers.smartrecruiters.com/<company>` (case kept); one request per job |
| recruitee  | no  | subdomain from `<slug>.recruitee.com` |
| personio   | no  | subdomain from `<slug>.jobs.personio.de`; the company must have its XML feed on |
| teamtailor | no  | career site host: `<slug>` for `<slug>.teamtailor.com`, or the company's own domain |
| pinpoint   | no  | subdomain from `<slug>.pinpointhq.com`; no posting dates |
| dover      | no  | slug from `app.dover.com/jobs/<slug>`; undocumented endpoints (its careers pages'); one request per job |
| techjobsforgood | no | mission-driven tech jobs; premium jobs with `TJFG_SESSIONID` (below) |
| getonbrd   | no  | Latin American tech jobs, many remote; `searches` are full-text, e.g. "costa rica" |
| reliefweb  | appname | UN/NGO humanitarian and IR jobs; `searches` are full-text, `filter` is a ReliefWeb API filter |
| usajobs    | yes | US federal jobs; searches are API params, e.g. `JobCategoryCode` (OPM series) |

Tech Jobs for Good premium: log in at techjobsforgood.com, then in Chrome DevTools →
Application → Cookies → `https://techjobsforgood.com`, copy `sessionid` into
`TJFG_SESSIONID`. It expires eventually (fetch says so); copy it again. Raise
`max_pages` to see all of them (~30 jobs a page). TJFG gave permission for this access.

Sites with no API (elempleo, Computrabajo, Buscojobs): install
`userscripts/gnfj-import.user.js` in Tampermonkey: the UI's Sources tab links to a How To
page with a one-click install (the server serves the script at `/userscripts/`), or use
Dashboard → Utilities → Import from file. With `./gnfj` running, open a job page and click
**→ gnfj** (bottom right) to add that job. It reads only pages you open. **★ Save to gnfj** adds it with
status `saved`; on Indeed and LinkedIn (no scraping) it stores just the URL and a title you
confirm. To add a site:
an `@match` line, plus a selector extractor unless the page has schema.org JobPosting data.

Find a company's board: `gnfj find <company name>` guesses slugs and checks Greenhouse,
Lever, Ashby, BambooHR, SmartRecruiters, Recruitee, Pinpoint and Dover; `gnfj find <URL>` reads a board or job URL (any ATS, including
Workday and Workable), or scans a careers page for board links. It shows job counts and
titles so you can check it's the right org, then offers to add it to `config.toml`.
Workable isn't guessed: it blocks your IP for 24 hours after a few dozen requests.

Discover boards: `gnfj discover` lists the boards (on those ATSes) not in `config.toml`
that jobs from other sources link to in their URL or description, or that your My Jobs
entries do: those in My Jobs first, then by the best fit among their jobs. It reads only
the database. Each one you pick is checked against its ATS, then added.

Add a source: write `sources/<name>.py` with `fetch(client, cfg) -> Iterable[Listing]`,
register it in `sources/__init__.py`.

The import script sends jobs to the gnfj it was installed from (the How To page's install link
fills in that server's address); Tampermonkey's menu > Set gnfj address… changes it.

## Guests

Visitors can try the site as a guest through a signed one-time link from another site
(`gnfj.guests.sign` makes the token; `gnfj guest-link` makes a link). The link is used up when opened and leads to a form
(whose address loads again, e.g. on a refresh, until it's sent): name, persona, optionally
places, and optionally the languages they speak. Each guest gets an account of their own (`guest-…`),
seeded from the persona (`personas.seed`) and scored for every job: the newest 300 at sign-up
(seconds), while a page shows the steps, and a request for the rest
(`score_requests`), which `gnfj worker` scores from production's copies of the
jobs (a few minutes); elsewhere (an environment of its own, e.g. local) the server scores the rest itself, in
the background. Meanwhile the guest's job list shows the jobs scored so far, under a note with
the count and a chart of the jobs by the day they were posted, the scored ones filled in
(they're scored newest posted first); when
the rest are done, the note says so. It's deleted with all its data after a day or when they sign out (expired ones at the
next guest sign-in and at server start). Guests can't use Resumes, application files, Review, Sources, Admin,
fetching or the import script, or read others' feedback; My Jobs they have without files
(saved jobs, notes, dates). Admin lists every guest sign-in;
the list outlives the accounts.

Where they'd work: the form's Lookup turns each US ZIP code or city typed, or a city elsewhere
with its country ("Naples, Italy", "Naples IT"; a US state is tried first, so "Naples FL"
stays in Florida), into the places within 50 miles of it, nearest first, then its state's or
region's name; a US state's name alone (or several) into the state and its
largest metro areas (its biggest places, one per 25 miles, at most 8) (`places.suggest`, `POST /login/guest/places`, only for a
form with a live ticket), one a line, which the guest can edit before Start; anything else (a
state, a country) is kept as typed. Bare names, "St."/"Saint" and "Ft."/"Fort" both: places
are matched against a job's location only, so recall wins. The data is GeoNames' (CC BY 4.0,
credited on About): places of 5,000 people or more worldwide, countries' and regions' names,
and US ZIP code centres, in
`src/gnfj/personas/data/`; `uv run python tools/places_data.py` downloads and rebuilds it.

Preferences has the same Lookup under its places boxes (home, top choices, other places,
relocate; `POST /preferences/places`, signed in), from the same script (`ui/src/places.ts`).

To try it locally: `./try-guest.sh` runs the development server with guest access on and
prints a link to open (`gnfj guest-link` makes another, with the same `GNFJ_GUEST_KEY`).

Settings (environment):

Both are needed; with either unset, guest access is off (every guest link is refused) and the
server logs a warning at start if only one is set.

- `GNFJ_GUEST_KEY`: the secret shared with the linking site (there, e.g.
  `GNFJ_GUEST_SECRET`). Generate it with `openssl rand -base64 32` and use the string as is.
- `GNFJ_GUEST_RETURN_URL`: where the "link expired or not valid" page's Go back points: the
  linking site's page with the link.

## Analysis

Jupyter notebooks in `analysis/`, for exploring the data (clustering, outliers, checking the
scoring); the app itself stays rule-based. Their libraries are a separate dependency group,
not in the app or its image:

```sh
uv run --group analysis jupyter lab
```

`snapshot.ipynb` saves (from `GNFJ_APP_DATABASE_URL`, else `gnfj.db`) to `analysis/data/`
(gitignored), so analysis runs on fixed data: every job with its score; which search returned
which job; and score reviews: each sample with the rules it was drawn under (code version,
Profile), its jobs with their scores by those rules, and the reviews. Later notebooks read the
newest with `load_snapshot("jobs")`, `"hits"`, `"samples"`, `"sample_jobs"`, `"reviews"`.

Reviewing scores: `gnfj feature review on --user you` shows you the Review tab;
`gnfj sample --user you --size 100` draws a sample (spread over sources, their searches and
fetch days, and scores). A new draw, or a change to the rules (`classify.RULES_VERSION`) or
your Profile, ends the sample in use; it's kept, and a change carries its jobs on in a new one.

## Errors

Expected, user-fixable problems (missing API keys, no scoring rules yet) raise
`gnfj.errors.UserError`. The CLI prints one line and exits 1; the
web UI shows a red message.
