"""What an application may say, by name: the posting, the newest resume, _Profile/'s notes
and CV, and the user's own words in the folder (notes.md, points.md).

Every claim in a draft cites one of these by name ("resume", "_Profile/skills.md", "notes.md",
...) with a verbatim quote (claims.py checks it)."""

from __future__ import annotations

import io
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from gnfj.errors import UserError

NOTES, POINTS = "notes.md", "points.md"  # the user's own words, in the application's folder
POSTING_SUFFIXES = (" Job Posting.txt", " Job Posting")


@dataclass
class Resume:
    """A resume PDF and where it came from (a file, or the Resumes page)."""
    origin: str
    when: datetime
    data: bytes


def newest_resume(profile: Path, uploaded: Resume | None) -> Resume:
    """The newest of the profile folder's (_Profile/) resume PDFs (by modification time)
    and `uploaded` (the newest on the Resumes page)."""
    files = [Resume(str(p), datetime.fromtimestamp(p.stat().st_mtime, UTC), p.read_bytes())
             for p in profile.glob("*Resume*.pdf")]
    candidates = files + ([uploaded] if uploaded else [])
    if not candidates:
        raise UserError(f"no resume: none in {profile}/ (*Resume*.pdf) or on the Resumes page")
    return max(candidates, key=lambda r: r.when if r.when.tzinfo else r.when.replace(tzinfo=UTC))


def pdf_text(data: bytes) -> str:
    from pypdf import PdfReader

    return "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(data)).pages)


def posting(folder: Path) -> str:
    for f in sorted(folder.iterdir()):
        if f.is_file() and f.name.endswith(POSTING_SUFFIXES):
            return f.read_text()
    raise UserError(f"no job posting in {folder} (a file named '<Folder> Job Posting.txt')")


def gather(folder: Path, profile: Path, resume: Resume) -> dict[str, str]:
    """Every source by name. The profile folder's files are named <its name>/<path>
    (_Profile/skills.md)."""
    out = {"posting": posting(folder), "resume": pdf_text(resume.data)}
    for f in sorted(profile.rglob("*")):
        if f.is_file() and f.suffix in (".md", ".yaml"):
            out[f"{profile.name}/{f.relative_to(profile).as_posix()}"] = f.read_text()
    for name in (NOTES, POINTS):
        if (folder / name).is_file():
            out[name] = (folder / name).read_text()
    return out
