---
name: job-application
description: Prepare or refine an application for a job in gnfj or a posting the user pastes - a folder with the posting, a resume tailored to it (PDF) and a cover letter - drawing every claim from the user's resume, _Profile/ and what the user says. Use when the user gives a job or job description and asks for a resume, cover letter or application folder, or asks to change one.
---

# Prepare a job application

The rules are in `src/gnfj/applying/rules.md`: read them first; they override anything below,
and so do AGENTS.md's (Job applications).

Run the commands from the repo root; they need the apply extra (`uv sync --extra apply`).

## The folder

`<Company> - <Role>/` (older folders are `<Company>`), in `_Jobs/` (the user's Jobs
folder) or the repo root, with:

- `<Folder> Job Posting.txt`: the job's posting.
- `gnfj.json`: where the job came from, for a job in gnfj (leave it as it is).
- `notes.md`: the user's own words for this application: their motivation for the role
  (`## Motivation`, for the letter's Motivation paragraph) and what they say while drafting,
  so the claim check can quote it.
- `points.md`: the cover letter's salient points (at most 3), the user's to edit.
- `resume.json` and `<Name> Resume <Company>.pdf`.
- `Cover Letter <Company>.md` and `.pdf`.
- `claims.json`: every claim with its source and verbatim quote (shape in
  `src/gnfj/applying/claims.py`).
- `report.md`.

## Steps

1. **Start the folder.** For a job in gnfj: `./gnfj start-application <job id>` (`--name` for
   another folder name; it refuses if the folder exists), or the user downloads it from the
   job panel. For a pasted posting: make the folder and save the posting in it.
2. **Read the sources** (rules.md): the newest resume (the newest of `_Profile/*Resume*.pdf` and
   the Resumes page's; `pdftotext -layout` it), `_Profile/` (notes, `cv.yaml`), and the user's
   words. `_Profile/cv.yaml` is copied unchanged with `_Profile/facets.yaml` from the user's
   portfolio site's repo (`diff` them to see whether the copies are
   stale, and copy again by hand).
3. **Suggest the salient points** into `points.md` (shape in `src/gnfj/applying/points.py`),
   then stop for the user to edit them, and ask what motivates them about this role (into
   `notes.md` under `## Motivation`, their words).
4. **Draft the resume**: `uv run gnfj cv-draft --focus backend,ai _Profile/cv.yaml >
   "<Folder>/resume.json"` (`--full`: the full CV's detail too), then tailor it (rules.md),
   and render it: `uv run gnfj render-resume "<Folder>/resume.json" "<Folder>/<Name> Resume
   <Company>.pdf"` (2 pages; check the text with `pdftotext -layout`).
5. **Write the letter** from the points (rules.md) and render it after every change:
   `uv run gnfj render-letter "<Folder>/Cover Letter <Company>.md" "<Folder>/Cover Letter
   <Company>.pdf"` (1 page).
6. **Cite and check the claims**: write `claims.json`, then `uv run gnfj check-claims
   "<Folder>"`. Fix or drop what fails, in the draft too.
7. **Report** (`report.md`, and to the user): how the resume was tailored, the gaps, sources
   that disagree, and the claim check with its stretches.
8. **Refine** with the user: their edits, proofreading. Re-render and re-check after each
   change; put new facts the user states in `notes.md`.
9. **Save it to the database** when the user says to (again after each change they approve):
   `./gnfj save-application "<Folder>"` (for a pasted posting, `--from <job id or URL>`), or
   My Jobs' Save / Update. Each save is a new version of the job's My Jobs entry. Once sent,
   the user marks the entry Application sent there, and it gets no new versions.
