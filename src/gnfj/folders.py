"""A job's application folder, as gnfj starts it: its name ("Company - Role") and its files,
the posting as text (the title, company and link at the top, then the description) and where
it came from (PROVENANCE_FILE, which save-application reads). For `gnfj start-application`
(written here) and the job panel's Download to Jobs Folder (as a .zip). And the other way: a
folder of a job not in gnfj, saved to My Jobs, adds the job (job_for)."""

import io
import json
import re
import zipfile
from urllib.parse import urlsplit, urlunsplit

from gnfj.db import DB, PROVENANCE_FILE
from gnfj.models import Job, Listing, job_name
from gnfj.scoring import score_unscored

MANUAL_SOURCE = "manual"  # jobs added from a folder (job_for), not fetched
_URL = re.compile(r"https?://[^\s<>\"']+")
_LOCATION = re.compile(r"^\s*location\s*:\s*(.+?)\s*$", re.IGNORECASE | re.MULTILINE)


def job_folder(job: Job, name: str | None = None) -> tuple[str, dict[str, str]]:
    """The folder's name (`name` if given, else "Company - Role") and its files, by name."""
    name = name or job_name(job.company, job.title)
    # no characters a file name can't have (on Windows too: / \ : * ? " < > |)
    name = re.sub(r'[/\\:*?"<>|]', "-", name).strip() or f"Job {job.id}"
    posting = (f"{job.title} — {job.company}\n{job.url}\n"
               + (f"{job.location}\n" if job.location else "")
               + f"\n{job.description.strip()}\n")
    provenance = json.dumps({"job_source": job.source, "job_external_id": job.external_id})
    return name, {f"{name} Job Posting.txt": posting, PROVENANCE_FILE: provenance + "\n"}


def zipped(name: str, files: dict[str, str]) -> bytes:
    """The folder as a .zip: its files inside a folder of its name."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for filename, text in files.items():
            z.writestr(f"{name}/{filename}", text)
    return out.getvalue()


def listing_from_files(name: str, files: list[tuple[str, str, bytes]],
                       url: str | None = None) -> Listing | None:
    """A job worked out from a folder's files, for one not in gnfj: company and role from
    its name ("Company - Role"; a name without " - " is the role); the description, its
    posting (a .txt file named "... Job Posting.txt"), else all its .txt files, by name; the
    URL, `url`, else the first in its .txt files (those named for a URL or link first),
    without its query or fragment (tracking); the location, a "Location:" line's. Its id is
    its URL, else its name. None if it has neither a URL nor a .txt file: nothing says
    it's a posting."""
    texts = sorted((f, data.decode("utf-8", "replace")) for f, _, data in files
                   if f.lower().endswith(".txt"))
    postings = [t for t in texts if t[0].lower().endswith("job posting.txt")]
    description = "\n\n".join(text.strip() for _, text in postings or texts)
    if not url:
        linked = sorted(texts, key=lambda t: not re.search(r"url|link", t[0], re.IGNORECASE))
        url = next((m[0] for _, text in linked if (m := _URL.search(text))), "")
    if url:
        url = urlunsplit(urlsplit(url)._replace(query="", fragment=""))
    if not url and not texts:
        return None
    company, _, title = name.partition(" - ")
    if not title:
        company, title = "", name
    location = m[1] if (m := _LOCATION.search(description)) else ""
    return Listing(source=MANUAL_SOURCE, external_id=url or name, company=company.strip(),
                   title=title.strip(), url=url, description=description, location=location)


def job_for(db: DB, user: str, name: str | None, files: list[tuple[str, str, bytes]],
            came_from: tuple[str | None, str | None, str | None] | None
            ) -> tuple[str | None, str | None, str | None] | None:
    """Where an application being saved came from: came_from if it's a job in gnfj, or if
    the user's entry named `name` has one; else a job made from its files
    (listing_from_files; its URL came_from's, if given), added to gnfj and scored, as every
    job is; else came_from."""
    if (came_from and came_from[0]) or not name or db.entry_job(user, name):
        return came_from
    listing = listing_from_files(name, files, came_from[2] if came_from else None)
    if not listing:
        return came_from
    db.upsert_jobs([listing])
    score_unscored(db)
    return listing.source, listing.external_id, listing.url
