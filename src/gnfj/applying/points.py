"""The letter's salient points (points.md): suggested up to MAX, then the user's to edit. The
file is used as the user leaves it; a point's sub-bullets are optional.

  - <the point>
    - answers: <what in the posting it answers>
    - source: <source name>: "<quote>"
"""

from __future__ import annotations

import re
from dataclasses import dataclass

MAX = 3
_SOURCE = re.compile(r'^(?P<source>[^:]+):\s*"(?P<quote>.*)"\s*$')


@dataclass
class Point:
    text: str
    answers: str = ""
    source: str = ""  # "": the user's own words
    quote: str = ""


def render(points: list[Point]) -> str:
    lines = ["# Salient points", "",
             "The cover letter is built from these, a paragraph each. Edit freely: reorder, "
             "reword, delete, or write your own (a point without a source is your own words).",
             ""]
    for p in points:
        lines.append(f"- {p.text}")
        if p.answers:
            lines.append(f"  - answers: {p.answers}")
        if p.source:
            lines.append(f'  - source: {p.source}: "{" ".join(p.quote.split())}"')  # one line
    return "\n".join(lines) + "\n"


def parse(text: str) -> list[Point]:
    points: list[Point] = []
    for line in text.splitlines():
        if line.startswith("- "):
            points.append(Point(line[2:].strip()))
        elif points and (m := re.match(r"^\s+- (answers|source):\s*(.*)$", line)):
            key, value = m.groups()
            if key == "answers":
                points[-1].answers = value.strip()
            elif s := _SOURCE.match(value):
                points[-1].source, points[-1].quote = s["source"].strip(), s["quote"]
        elif points and line.startswith("  ") and line.strip():
            points[-1].text += " " + line.strip()  # a point's text wrapped onto more lines
    return points
