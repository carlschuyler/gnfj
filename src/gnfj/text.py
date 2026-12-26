import html
import mimetypes
import re
from datetime import UTC, datetime

_BLOCK = re.compile(r"<\s*(br|/p|/li|/h\d|/div|p)\b[^>]*>", re.I)
_TAG = re.compile(r"<[^>]+>")
_BLANKS = re.compile(r"\n\s*\n\s*\n+")


def html_to_text(s: str | None) -> str:
    """Crude HTML -> plain text, good enough for matching and display."""
    if not s:
        return ""
    s = html.unescape(s)  # Greenhouse double-escapes; unescape before stripping
    s = _BLOCK.sub("\n", s)
    s = _TAG.sub("", s)
    s = html.unescape(s)
    return _BLANKS.sub("\n\n", s).strip()


def parse_ts(v: str | int | float | None) -> datetime | None:
    """ISO-8601 string, or epoch seconds/milliseconds."""
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(v / 1000 if v > 1e11 else v, UTC)
    dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def ago(dt: datetime | None, now: datetime | None = None) -> str:
    """"23h 4m ago" or "4m ago" under a day, then "3 days ago", "1 week ago", "2 months ago";
    "" for no date."""
    if dt is None:
        return ""
    age = (now or datetime.now(UTC)) - dt
    days = age.days
    for size, unit in ((365, "year"), (30, "month"), (7, "week"), (1, "day")):
        if days >= size:
            n = days // size
            return f"{n} {unit}{'s' if n > 1 else ''} ago"
    minutes = max(0, int(age.total_seconds()) // 60)  # a date in the future counts as now
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes}m ago" if hours else f"{minutes}m ago"


def media_type(filename: str, data: bytes) -> str:
    """A file's media type; text/plain for other text (a posting saved without an extension)."""
    if filename.lower().endswith(".md"):
        return "text/markdown"
    if kind := mimetypes.guess_type(filename)[0]:
        return kind
    try:
        data.decode("utf-8")
        return "text/plain"
    except UnicodeDecodeError:
        return "application/octet-stream"
