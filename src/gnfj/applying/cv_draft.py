"""Draft a resume.json from the faceted CV (gnfj cv-draft --focus ai,backend [--full] <cv.yaml>).

The CV (_Profile/cv.yaml, a copy of the portfolio site's) tags its items with facets (keys of
facets.yaml beside it). The draft keeps what the site's focused CV shows for the same facets:
- an item on a named facet shows; one with only opt-in facets (aspirations, languages) shows only
  when one of those is named;
- with every regular facet named, everything but the opt-in items shows;
- bullets take their block's facets, then their role's, when they have none;
- a role with nothing in focus keeps its title and dates, with no bullets.
Without --full, items marked detail and [[full: ...]] text are left out. Markdown becomes plain
text. Needs PyYAML (the apply extra).
"""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

from gnfj.errors import UserError

FULL_MARK = re.compile(r"\[\[full:\s?(.*?)\]\]", re.DOTALL)


class DraftError(Exception):
    pass


def plain(s: str, full: bool) -> str:
    """CV Markdown as plain text, its [[full: ...]] kept (full) or dropped."""
    s = FULL_MARK.sub(r"\1" if full else "", s)
    s = re.sub(r"\*\*(.+?)\*\*", r"\1", s)
    s = re.sub(r"\\([*_\\])", r"\1", s)
    return re.sub(r"\s+", " ", s).strip()


def item(x) -> dict:
    return {"text": x, "detail": False, "facets": []} if isinstance(x, str) else \
        {"detail": False, "facets": [], **x}


def used_facets(cv: dict) -> set[str]:
    out = set(cv.get("opt_in_facets", []))
    for key in ("about", "skills", "directions", "projects", "certifications", "languages"):
        for x in cv.get(key, []):
            out.update(item(x)["facets"])
    for r in cv["roles"]:
        out.update(r.get("facets", []))
        for b in r.get("blocks", []):
            if isinstance(b, dict):
                out.update(b.get("facets", []))
                for x in b.get("bullets", []):
                    out.update(item(x)["facets"])
    return out


def draft(cv: dict, valid: dict, focus: list[str], full: bool = False,
          today: dt.date | None = None) -> dict:
    unknown = [f for f in focus if f not in valid]
    if unknown:
        raise DraftError(f"unknown facet(s) {', '.join(unknown)}; "
                         f"use any of: {', '.join(valid)}")
    opt_in = set(cv.get("opt_in_facets", []))
    regular = used_facets(cv) - opt_in
    narrowing = {f for f in focus if f not in opt_in}
    everything = regular <= narrowing

    def match(facets: list[str], unfaceted_always: bool = False) -> bool:
        if not facets:
            return unfaceted_always or everything
        if all(f in opt_in for f in facets):
            return any(f in focus for f in facets)
        return everything or any(f in narrowing for f in facets)

    def keep(x: dict) -> bool:
        return full or not x["detail"]

    def texts(xs, unfaceted_always=False) -> list[str]:
        return [plain(x["text"], full) for x in map(item, xs)
                if keep(x) and match(x["facets"], unfaceted_always)]

    projects = []
    for p in texts(cv.get("projects", [])):
        label, sep, rest = p.partition(": ")
        projects.append([label, rest] if sep else [p, ""])

    experience = []
    for r in cv["roles"]:
        if r.get("detail") and not full:
            continue
        bullets = []
        for b in r.get("blocks", []):
            if isinstance(b, dict) and "bullets" in b:
                if b.get("detail") and not full:
                    continue
                for x in map(item, b["bullets"]):
                    fs = x["facets"] or b.get("facets") or r.get("facets", [])
                    if keep(x) and match(fs):
                        bullets.append(plain(x["text"], full))
            else:
                x = item(b)
                if keep(x) and match(x["facets"] or r.get("facets", [])):
                    bullets.append(plain(x["text"], full))
        experience.append({"title": f"{r['title']} | {r['org']}", "when": r["dates"],
                           "bullets": [b for b in bullets if b]})

    homepage = cv.get("homepage", "").rstrip("/")
    return {
        "updated": _human(today or dt.date.today()),
        "contact": {"name": cv["title"], "website": homepage, "email": cv["email"], "phone": "",
                    "linkedin": cv.get("linkedin", ""), "github": cv.get("github", "")},
        "summary": [t for t in texts(cv.get("about", []), unfaceted_always=True) if t],
        "skills": [[g["label"], plain(g["text"], full)] for g in cv.get("skills", [])
                   if match(g.get("facets", []))],
        "projects": projects,
        "experience": experience,
        "certifications": texts(cv.get("certifications", [])),
        "education": [{"degree": e["school"], "note": plain(e["degree"], full)}
                      for e in cv["education"]],
    }


def _human(d: dt.date) -> str:
    return f"{d.strftime('%B')} {d.day}, {d.year}"


def draft_file(cv_path: Path, focus: list[str], full: bool = False,
               facets_path: Path | None = None) -> dict:
    """The draft from a cv.yaml and its facets.yaml (default: beside it)."""
    import yaml

    facets_path = facets_path or cv_path.with_name("facets.yaml")
    try:
        cv = yaml.safe_load(cv_path.read_text(encoding="utf-8"))
        valid = yaml.safe_load(facets_path.read_text(encoding="utf-8"))
        return draft(cv, valid, focus, full=full)
    except (OSError, yaml.YAMLError, DraftError) as e:
        raise UserError(f"cv-draft: {e}") from e
