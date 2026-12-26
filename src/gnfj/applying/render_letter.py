"""Render a cover letter PDF from its Markdown (gnfj render-letter).

The letter is plain paragraphs separated by blank lines; a paragraph's own line breaks are
kept (the signature block). A Markdown bullet list ("- " items, blank lines between them or
not; an item's own lines wrapped into it) is drawn as an indented bulleted list. A blank
line's worth of extra space follows the date (a first paragraph like "December 21, 2026")
and precedes the signature; given a signature image, it is drawn there instead, above the
name. It matches the resume (render_resume): letter size, 0.7" margins, XCharter 10 pt,
justified. Typst lays it out. Needs the apply extra (Typst, RenderCV's fonts, pypdf).
"""

import re
import shutil
import tempfile
from pathlib import Path

import rendercv_fonts
import typst

from gnfj.applying.render_resume import URL, pages
from gnfj.errors import UserError

FONTS = Path(rendercv_fonts.__file__).parent / "XCharter"
PAGE = """#set document(title: {title}, author: {author})
#set page(paper: "us-letter", margin: 0.7in)
#set text(font: "XCharter", size: 10pt)
#set par(justify: true, leading: 0.6em, spacing: 1.1em)
"""
GAP = "#v(1.1em)"  # a blank line more than the paragraphs' spacing
SIGNATURE = "signature.png"  # the handwritten signature's image, in the profile folder
DATE = re.compile(r"[A-Z][a-z]+ \d{1,2}, \d{4}")
BULLET = re.compile(r"[-*+] ")
LIST = "#list(indent: 1em, body-indent: 0.6em, spacing: 0.8em, {items})"


def _string(s: str) -> str:
    """s as a Typst string literal."""
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _line(s: str) -> str:
    """A line as Typst: its text as strings (nothing in it is markup), URLs as links."""
    out, at = [], 0
    for m in URL.finditer(s):
        out += [f"#{_string(s[at:m.start()])}", f"#link({_string(m.group(0))})"]
        at = m.end()
    return "".join([*out, f"#{_string(s[at:])}"])


def _items(paragraph: list[str]) -> list[str]:
    """A list paragraph's items: each "- " line, with the lines after it that aren't items."""
    items: list[str] = []
    for line in paragraph:
        if BULLET.match(line):
            items.append(line[2:].strip())
        else:
            items[-1] += " " + line
    return items


def _blocks(paragraphs: list[list[str]]) -> list[str]:
    """The paragraphs as Typst blocks, a run of list paragraphs as one list."""
    blocks: list[str] = []
    items: list[str] = []
    for p in paragraphs:
        if BULLET.match(p[0]):
            items += _items(p)
            continue
        if items:
            blocks.append(LIST.format(items=", ".join(f"[{_line(i)}]" for i in items)))
            items = []
        blocks.append(" #linebreak(justify: false)\n".join(map(_line, p)))
    if items:
        blocks.append(LIST.format(items=", ".join(f"[{_line(i)}]" for i in items)))
    return blocks


def typst_source(markdown: str, signature: str | None = None) -> str:
    """The letter as Typst; `signature`: the signature image's path (relative to the source)."""
    paragraphs = [[line.strip() for line in p.strip().splitlines()]
                  for p in markdown.split("\n\n") if p.strip()]
    name = paragraphs[-1][0]  # the signature's first line
    blocks = _blocks(paragraphs)
    blocks.insert(-1, f'#image({_string(signature)}, height: 0.5in)' if signature else GAP)
    if len(paragraphs[0]) == 1 and DATE.fullmatch(paragraphs[0][0]):
        blocks.insert(1, GAP)  # after the date
    body = "\n\n".join(blocks)
    return PAGE.format(title=_string(f"{name} Cover Letter"), author=_string(name)) + "\n" + body


def render(markdown: str, dest: Path, signature: Path | None = None) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        if signature:
            shutil.copy(signature, Path(tmp) / SIGNATURE)  # Typst reads files under its root
        src = Path(tmp) / "letter.typ"
        src.write_text(typst_source(markdown, SIGNATURE if signature else None))
        try:
            typst.compile(src, output=dest, font_paths=[FONTS], ignore_system_fonts=True)
        except typst.TypstError as e:
            raise UserError(f"Typst can't lay out the letter: {e}") from e


def render_file(src: Path, dest: Path, signature: Path | None = None) -> int:
    """Render the letter at src to dest, signed with the image `signature` if given; its page
    count."""
    try:
        markdown = src.read_text()
    except OSError as e:
        raise UserError(f"can't read {src}: {e}") from e
    render(markdown, dest, signature)
    return pages(dest)
