"""Render a resume PDF from its content (resume.json; gnfj render-resume).

RenderCV lays it out, in its engineeringresumes theme (letter size, XCharter, one column, the
contact details on one line, "Last updated in <month year>" at the top, "Page n of m"
centered at the bottom; justified, words never hyphenated). Everything said comes from the
JSON, as plain text: it's escaped here for RenderCV's Markdown, and URLs become links. The
file's shape: src/gnfj/applying/rules.md. Needs the apply extra (rendercv, its fonts and
Typst, and pypdf).
"""

import datetime as dt
import json
import re
import tempfile
from pathlib import Path

import yaml
from pypdf import PdfReader
from rendercv.exception import RenderCVUserError, RenderCVUserValidationError
from rendercv.renderer.pdf_png import generate_pdf
from rendercv.renderer.typst import generate_typst
from rendercv.schema.rendercv_model_builder import build_rendercv_dictionary_and_model

from gnfj.errors import UserError

THEME = "engineeringresumes"
URL = re.compile(r"https?://\S+[^\s.,;)]")
_MARKDOWN = re.compile(r"([\\`*_\[\]])")


def text(s: str) -> str:
    """Plain text as RenderCV Markdown: its special characters escaped, URLs linked."""
    out, at = [], 0
    for m in URL.finditer(s):
        out += [_MARKDOWN.sub(r"\\\1", s[at:m.start()]), f"[{m.group(0)}]({m.group(0)})"]
        at = m.end()
    return "".join([*out, _MARKDOWN.sub(r"\\\1", s[at:])])


def labelled(item: str | list[str]) -> str:
    """A plain bullet, or a [label, text] one with its label in bold."""
    if isinstance(item, list):
        return f"**{text(item[0])}:** {text(item[1])}"
    return text(item)


def _username(url: str) -> str:
    return url.rstrip("/").rsplit("/", 1)[-1]


def _position(title: str) -> dict[str, str]:
    """A role's "Role | Company" (or "Role: what", as a sabbatical's) as RenderCV's fields."""
    sep = " | " if " | " in title else ": "
    position, _, company = title.partition(sep)
    return {"position": text(position), "company": text(company)}


def _updated(s: str) -> str:
    try:
        return dt.datetime.strptime(s, "%B %d, %Y").date().isoformat()
    except ValueError as e:
        raise UserError(f'resume.json\'s "updated" should be like "November 23, 2026": {s}') \
            from e


def rendercv_input(r: dict) -> dict:
    """resume.json as RenderCV's input."""
    c = r["contact"]
    sections: dict[str, list] = {
        "Summary": [text(p) for p in r["summary"]],
        "Technical Skills": [{"label": text(label), "details": text(s)}
                             for label, s in r["skills"]],
    }
    if r.get("projects"):
        sections["Selected Projects"] = [{"bullet": labelled(p)} for p in r["projects"]]
    sections["Professional Experience"] = [
        {**_position(job["title"]), "date": job["when"],
         "highlights": [labelled(b) for b in job["bullets"]]} for job in r["experience"]]
    sections["Certifications"] = [{"bullet": text(s)} for s in r["certifications"]]
    sections["Education"] = [{"name": text(e["degree"]), "summary": text(e["note"])}
                             for e in r["education"]]
    cv = {"name": c["name"], "email": c["email"] or None, "phone": c["phone"] or None,
          "website": c["website"] or None,
          "social_networks": [{"network": n, "username": _username(c[k])}
                              for n, k in (("LinkedIn", "linkedin"), ("GitHub", "github"))
                              if c.get(k)],
          "sections": sections}
    return {"cv": {k: v for k, v in cv.items() if v is not None},
            "design": {"theme": THEME, "page": {"show_footer": True},
                       "typography": {"alignment": "justified-with-no-hyphenation"},
                       "templates": {"footer": "Page PAGE_NUMBER of TOTAL_PAGES"}},
            "settings": {"current_date": _updated(r["updated"]),
                         "pdf_title": f"{c['name']} Resume"}}


def render(resume: dict, dest: Path) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "resume.yaml"
        try:
            _, model = build_rendercv_dictionary_and_model(
                yaml.safe_dump(rendercv_input(resume), sort_keys=False, allow_unicode=True),
                input_file_path=src, typst_path=Path(tmp) / "resume.typ",
                pdf_path=dest.resolve(), dont_generate_png=True, dont_generate_markdown=True,
                dont_generate_html=True)
            generate_pdf(model, generate_typst(model))
        except RenderCVUserValidationError as e:
            problems = "; ".join(f"{'.'.join(map(str, v.schema_location or ()))}: {v.message}"
                                 for v in e.validation_errors)
            raise UserError(f"RenderCV can't take this resume: {problems}") from e
        except RenderCVUserError as e:
            raise UserError(f"RenderCV: {e.message}") from e


def pages(pdf: Path) -> int:
    return len(PdfReader(str(pdf)).pages)


def render_file(src: Path, dest: Path) -> int:
    """Render resume.json at src to dest; its page count."""
    try:
        resume = json.loads(src.read_text())
    except (OSError, ValueError) as e:
        raise UserError(f"can't read {src}: {e}") from e
    render(resume, dest)
    return pages(dest)
