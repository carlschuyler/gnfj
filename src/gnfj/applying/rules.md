# Rules for a job application

The rules for drafting a job application's resume and cover letter, whoever drafts it (e.g.
an assistant following skills/job-application/SKILL.md).

## Hard rules

- **Never fabricate.** Every claim must be stated explicitly in a source: the newest resume
  ("resume"), _Profile/'s notes and CV ("_Profile/..."), or the user's own words ("notes.md",
  "points.md", or what the user says while drafting). Nothing inferred, embellished or
  invented: no reactions ("X stuck with me"), lessons learned, motives, workflows or details
  the sources don't state. If something would help and isn't there, say so in the report;
  don't write it.
- **Other applications are not sources.** Earlier applications' letters and resumes may hold
  claims nobody checked.
- **Sent applications**: the version sent stays as it was in My Jobs; changes after sending
  are saved as new versions, marked after sending.
- **When sources disagree**, the user's own words win, then the resume, then _Profile/ (its
  notes can be out of date). Say so in the report, so _Profile/ can be fixed.
- **Every claim cites its source** in claims.json: the claim, the source's name, a quote from
  that source word for word, and the stretch, if its wording goes beyond the quote (how).
  The claim check confirms each quote is in its source; a claim that fails it is fixed or
  dropped.
- _Profile/cv.yaml's items tagged only `aspirations` are interests, never claims of skill.
- Skills under _Profile/skills.md's "Deprecated skills" don't go in the summary, skills or
  letter (the history keeps them where the resume names them).

## The resume (resume.json)

Plain text throughout: the renderer escapes it and turns URLs into links.

```json
{
  "updated": "November 23, 2026",
  "contact": {"name": "", "website": "", "email": "", "phone": "", "linkedin": "", "github": ""},
  "summary": ["paragraph", "..."],
  "skills": [["Label", "items"], "..."],
  "projects": [["Name (year)", "what and with what"], "..."],
  "experience": [
    {"title": "Role | Company", "when": "2024 – 2025",
     "bullets": ["plain bullet", ["Label", "labelled bullet"]]}
  ],
  "certifications": ["..."],
  "education": [{"degree": "", "note": ""}]
}
```

- Start from the CV draft for the facets that answer the posting (never `aspirations`;
  `languages` only when the posting asks for a human language). Fill in what it leaves empty
  (the phone, from the resume).
- Tailor the summary, skills and projects by choosing, ordering and grouping facts the
  sources state, not by adding any.
- The experience bullets keep the CV's wording (but for the posting's words, below); a fact
  there that the resume doesn't state is a stretch, its source _Profile/cv.yaml. Keep the
  roles' titles and dates, the certifications and education as the resume words and orders
  them. A nested list can't be drawn: join its items into the parent bullet with semicolons.
- **The posting's words**, anywhere in the resume (bullets too): where a source names a skill,
  tool or practice by another name for the same thing the posting names (Postgres for
  PostgreSQL, k8s for Kubernetes, JS for JavaScript), use the posting's name. Only the same
  thing under another name: never a broader, narrower or related one (Docker isn't
  Kubernetes; CI isn't CI/CD), and never to claim a skill no source states. Each swap is a
  stretch ("<source's term> → <posting's term>"), the quote still word for word from the
  source.
- Set `updated` to today's date. It runs to 2 pages.

## The cover letter

- Markdown, plain paragraphs. First the date ("December 21, 2026": the day it's drafted,
  updated when it's revised). Addressed "Hello <Company> team," (or the team the posting
  names); closing "I'd welcome a conversation. With best regards," then the signature, on
  three lines: the name; the user's location as _Profile/criteria.md's Home line gives it,
  without the ZIP ("City, State (where it is)": no street); email · phone · website.
- Built from the salient points (points.md): an opening (who the user is, and the posting's
  door they come in by), then a paragraph for each point, in order, showing from the sources
  how the user meets that requirement, then a Motivation paragraph, then the closing.
- Motivation: what draws the user to this role, in the user's own words only (notes.md's
  Motivation, asked for each application); never a motive the user hasn't stated.
- First person, plain and direct; facts and the user's own words only; no opinions about the
  company or reactions to the posting beyond the user's stated motivation.
- Say where the user doesn't meet a stated requirement only if the user's words say to; never
  claim a skill to cover a gap.
- On working with AI, the user's framing: an LLM isn't a partner in the usual sense. It's
  extremely proficient (even superhuman) at some parts of creation and woefully inadequate at
  others; the user leans on the former and hones, validates, reshapes or redirects where it
  falls flat, talks itself into a corner, or misses something. Among its biggest gains: very
  quick testing and experimentation, because code is cheap and experiments need code.
- One page.

## Salient points (points.md)

At most 3: the posting's most salient requirements (what the role is about, not necessarily
technologies or past work that match), each with the posting's words it stands for
(`answers`). The user edits them before the letter is drafted.

## The report (report.md)

How the resume was tailored; the gaps the posting exposes (a requirement no source shows the
user meets); sources that disagree. The claim check and its stretches are added to it.
