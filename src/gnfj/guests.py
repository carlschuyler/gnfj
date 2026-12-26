"""Guest accounts: a visitor arrives with a signed one-time link from another site (the
portfolio's "Try it as a guest"), names themself and picks a persona, and gets an account of
their own for a day.

The link is `/login/guest?t=<payload>.<sig>`: payload is base64url of the JSON
{"exp": <unix seconds>, "nonce": "<random>"}, sig is base64url of HMAC-SHA256 over the payload's
ASCII, keyed with the UTF-8 bytes of the shared secret ($GNFJ_GUEST_KEY); base64url without
padding. Each nonce works once.
"""

import base64
import binascii
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from collections.abc import Callable
from typing import NamedTuple

from gnfj import accounts, personas, scoring
from gnfj.classify import classify
from gnfj.db import DB
from gnfj.errors import UserError

log = logging.getLogger(__name__)

KEY_ENV = "GNFJ_GUEST_KEY"  # the shared secret
RETURN_URL_ENV = "GNFJ_GUEST_RETURN_URL"  # where a refused link's page sends the visitor back
SKEW = 10  # seconds of clock difference allowed
TICKET_TTL = 10 * 60  # the name form's time to be filled in
GUEST_TTL = 86400  # a guest account's and its session's life
MAX_NAME = 100
FIRST_JOBS = 300  # scored at sign-in, newest first, to use while the rest are


class Link(NamedTuple):
    exp: int
    nonce: str


def _b64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def _unpadded(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def sign(key: str, exp: int, nonce: str) -> str:
    """A guest link's token, as the linking site makes it (verify checks it)."""
    payload = _unpadded(json.dumps({"exp": exp, "nonce": nonce},
                                   separators=(",", ":")).encode())
    sig = hmac.new(key.encode(), payload.encode(), hashlib.sha256).digest()
    return f"{payload}.{_unpadded(sig)}"


def link(base: str, minutes: int = 5) -> str:
    """A one-time guest link into the gnfj at `base` (gnfj guest-link), good for `minutes`,
    signed with this environment's key (the server's must be the same)."""
    key = os.environ.get(KEY_ENV, "")
    if not key:
        raise UserError(f"set {KEY_ENV} (and {RETURN_URL_ENV}; the server needs both, with the "
                        "same key) to make a guest link")
    token = sign(key, int(time.time()) + minutes * 60, secrets.token_urlsafe(16))
    return f"{base.rstrip('/')}/login/guest?t={token}"


def verify(token: str, key: str, now: int) -> Link | None:
    """The link's expiry and nonce if `token` is signed with `key` and not expired, else None
    (a malformed token too). Doesn't check the nonce's been used: DB.use_guest_nonce does."""
    if not key:
        return None
    payload, _, sig = token.partition(".")
    try:
        want = hmac.new(key.encode(), payload.encode("ascii"), hashlib.sha256).digest()
        # As text: decoding would ignore the spare bits of sig's last character
        if not hmac.compare_digest(base64.urlsafe_b64encode(want).rstrip(b"=").decode(),
                                   sig):
            return None
        data = json.loads(_b64(payload))
        exp, nonce = data["exp"], data["nonce"]
    except (ValueError, UnicodeError, binascii.Error, KeyError, TypeError):
        return None
    if not (isinstance(exp, int) and isinstance(nonce, str) and nonce) or exp + SKEW < now:
        return None
    return Link(exp, nonce)


def settings() -> tuple[str, str]:
    """The shared secret and the return URL; ("", "") unless both are set: guest access is
    off without either."""
    key, back = os.environ.get(KEY_ENV, ""), os.environ.get(RETURN_URL_ENV, "").strip()
    return (key, back) if key and back else ("", "")


def check_settings() -> None:
    """Log why guest access is off when only one of its settings is set."""
    if bool(os.environ.get(KEY_ENV)) != bool(os.environ.get(RETURN_URL_ENV, "").strip()):
        log.warning("guest access is off: set both %s and %s", KEY_ENV, RETURN_URL_ENV)


def open_link(db: DB, token: str, now: int | None = None) -> str | None:
    """A ticket for the guest form if `token` is a good link not used before (using it up),
    else None."""
    now = int(time.time()) if now is None else now
    link = verify(token, settings()[0], now)
    if not link or not db.use_guest_nonce(link.nonce, link.exp + SKEW, now):
        return None
    ticket = accounts.new_token()
    db.add_guest_ticket(accounts.digest(ticket), now + TICKET_TTL)
    return ticket


def sweep(db: DB, now: int | None = None) -> None:
    """Delete the guest accounts past their day."""
    for email in db.expired_guests(int(time.time()) if now is None else now):
        db.delete_user(email)


# progress(step, of, text, done, total): which stage of how many, and how far through it
Progress = Callable[[int, int, str, int, int], None]


def create(db: DB, name: str, role: str, career: str, location: str,
           languages: list[str], progress: Progress | None = None, *,
           relocate: str = "") -> str:
    """A new guest account with the persona's preferences; returns its user name. The caller
    has checked the ticket and the form, and sweeps expired guests afterwards. Every job is
    meant to be scored for it: first copied from another user with fits under exactly the same
    rules (DB.twin), if any; then here the newest FIRST_JOBS of the rest (seconds), and if more,
    a request for the rest (pipeline.Pipeline: this server's own in the background, or in
    production the fetching machine's `gnfj worker`); the job list shows only
    scored jobs until the request is gone (DB.score_requested)."""
    say = progress or (lambda *_: None)
    say(1, 3, "Making your account", 0, 0)
    email = f"guest-{secrets.token_hex(6)}"
    db.add_guest(email, accounts.hash_password(secrets.token_urlsafe(24)), name,
                 int(time.time()) + GUEST_TTL)
    db.save_preferences(personas.seed(role, career, location, languages, relocate), email)
    if (twin := db.twin(email)) is not None:  # the same choices as another: their fits
        say(2, 3, "Using scores already worked out for the same choices", 0, 0)
        db.copy_fits(twin, email)
    say(2, 3, "Finding the newest jobs", 0, 0)
    rules = db.match(email)
    first = db.newest_unscored(email, FIRST_JOBS)  # those the copy didn't have
    fits = []
    for n, job in enumerate(first, 1):
        fits.append((job.id, classify(job, rules)))
        say(3, 3, "Scoring them for you", n, len(first))
    db.save_fits(email, fits, scoring.MODEL, rules)
    if len(first) == FIRST_JOBS:  # perhaps more
        db.add_score_request(email)
    db.log_guest_login(name, role, career, location.strip(), email)
    return email
