"""The claim check: each claim in a draft names its source and quotes it; the quote must be in
that source, word for word (ignoring case, spacing, line breaks and typographic quotes and
dashes). Deterministic: no model judges it.

claims.json, in the application's folder:
  [{"claim": "...", "source": "resume", "quote": "...", "stretch": "" }]
`stretch`: how the claim's wording goes beyond the quote ("" if it doesn't)."""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from gnfj.errors import UserError

CLAIMS = "claims.json"
_SAME = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"',
                       "–": "-", "—": "-", "−": "-", " ": " "})
_INVISIBLE = re.compile(r"[​-‍⁠﻿­]")
_BULLETS = re.compile(r"[●•○▪◦]")


@dataclass
class Claim:
    claim: str
    source: str
    quote: str
    stretch: str = ""


@dataclass
class Result:
    claim: Claim
    problem: str  # "" when the quote is in its source


def normalize(s: str) -> str:
    s = unicodedata.normalize("NFKC", s).translate(_SAME)
    s = _BULLETS.sub(" ", _INVISIBLE.sub("", s))
    s = re.sub(r"-\s*\n\s*", "-", s)  # a hyphenated word broken across lines
    return re.sub(r"\s+", " ", s).strip().casefold()


def check(claims: list[Claim], sources: dict[str, str]) -> list[Result]:
    texts = {name: normalize(t) for name, t in sources.items()}
    out = []
    for c in claims:
        if c.source not in texts:
            problem = f"unknown source {c.source!r}"
        elif not normalize(c.quote):
            problem = "no quote"
        elif normalize(c.quote) not in texts[c.source]:
            problem = f"quote not found in {c.source}"
        else:
            problem = ""
        out.append(Result(c, problem))
    return out


def parse(text: str) -> list[Claim]:
    """claims.json's claims; UserError if it isn't a list of them."""
    try:
        raw = json.loads(text)
        return [Claim(str(c["claim"]), str(c["source"]), str(c["quote"]),
                      str(c.get("stretch") or "")) for c in raw]
    except (ValueError, TypeError, KeyError) as e:
        raise UserError(f"{CLAIMS}: not a list of claims (claim, source, quote): {e}") from e


def load(folder: Path) -> list[Claim]:
    f = folder / CLAIMS
    if not f.is_file():
        raise UserError(f"no {CLAIMS} in {folder}")
    return parse(f.read_text())


def report(results: list[Result]) -> str:
    """The check as Markdown: what failed, then the stretches."""
    bad = [r for r in results if r.problem]
    lines = ["## Claim check", "",
             f"{len(results) - len(bad)} of {len(results)} claims quote their source."]
    if bad:
        lines += ["", "Not verified:"]
        lines += [f"- {r.claim.claim} — {r.problem}" for r in bad]
    stretches = [r.claim for r in results if r.claim.stretch]
    if stretches:
        lines += ["", "Stretches (wording beyond the source):"]
        lines += [f"- {c.claim} — {c.stretch} (source: {c.source}: \"{c.quote}\")"
                  for c in stretches]
    return "\n".join(lines) + "\n"
