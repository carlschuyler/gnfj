"""The application tools (gnfj.applying): the CV draft, the claim check, the salient points."""

import datetime as dt
import json
from importlib.resources import files

import pytest

from gnfj.applying import claims, cv_draft, points
from gnfj.errors import UserError

FACETS = {"backend": "", "ai": "", "frontend": "", "aspirations": ""}
TODAY = dt.date(2026, 12, 2)


def cv():
    return {
        "title": "Pat Doe", "email": "pat@example.com", "homepage": "https://pat.example/",
        "linkedin": "https://linkedin.com/in/pat", "github": "https://github.com/pat",
        "opt_in_facets": ["aspirations"],
        "about": ["I build **backends**.[[full: Since 1990.]]",
                  {"text": "Curious about AI.", "facets": ["aspirations"]},
                  {"text": "Taught courses.", "detail": True}],
        "skills": [{"label": "Languages", "text": "Java", "facets": ["backend"]},
                   {"label": "UI", "text": "React", "facets": ["frontend"]}],
        "roles": [
            {"org": "Acme", "title": "Engineer", "dates": "2024 – 2025", "facets": ["backend"],
             "blocks": ["Built services.",
                        {"bullets": ["Inherits backend.",
                                     {"text": "An \\*AI\\* bullet.", "facets": ["ai"]},
                                     {"text": "Hidden detail.", "detail": True}]}]},
            {"org": "Web Co", "title": "Dev", "dates": "2020", "facets": ["frontend"],
             "blocks": ["Made pages."]},
            {"org": "Old Co", "title": "Intern", "dates": "1991", "detail": True,
             "blocks": ["Fortran."]},
        ],
        "projects": [{"text": "**Thing** (Acme) - 2025: Java, Kafka.", "facets": ["backend"]},
                     {"text": "**Site** - 2020: React.", "facets": ["frontend"]}],
        "certifications": [{"text": "CKAD (2021)", "facets": ["backend"]}],
        "education": [{"school": "Tufts", "dates": "1991", "degree": "B.S. CS."}],
    }


def test_focus_narrows_and_inherits():
    r = cv_draft.draft(cv(), FACETS, ["backend"], today=TODAY)
    assert r["summary"] == ["I build backends."]
    assert r["skills"] == [["Languages", "Java"]]
    acme, web = r["experience"]
    assert acme == {"title": "Engineer | Acme", "when": "2024 – 2025",
                    "bullets": ["Built services.", "Inherits backend."]}
    assert web == {"title": "Dev | Web Co", "when": "2020", "bullets": []}  # title kept
    assert r["projects"] == [["Thing (Acme) - 2025", "Java, Kafka."]]
    assert r["certifications"] == ["CKAD (2021)"]
    assert r["education"] == [{"degree": "Tufts", "note": "B.S. CS."}]
    assert r["updated"] == "December 2, 2026"
    assert "cv" not in r["contact"]


def test_every_regular_facet_shows_all_but_opt_in():
    r = cv_draft.draft(cv(), FACETS, ["backend", "ai", "frontend"], today=TODAY)
    assert r["summary"] == ["I build backends."]
    assert r["experience"][0]["bullets"] == ["Built services.", "Inherits backend.",
                                             "An *AI* bullet."]
    assert r["experience"][1]["bullets"] == ["Made pages."]


def test_opt_in_only_when_named():
    r = cv_draft.draft(cv(), FACETS, ["backend", "aspirations"], today=TODAY)
    assert r["summary"] == ["I build backends.", "Curious about AI."]


def test_full_keeps_detail():
    r = cv_draft.draft(cv(), FACETS, ["backend"], full=True, today=TODAY)
    assert r["summary"] == ["I build backends.Since 1990.", "Taught courses."]
    assert "Hidden detail." in r["experience"][0]["bullets"]
    assert [e["title"] for e in r["experience"]][-1] == "Intern | Old Co"


def test_unknown_facet():
    with pytest.raises(cv_draft.DraftError, match="unknown facet.*nope.*backend"):
        cv_draft.draft(cv(), FACETS, ["nope"], today=TODAY)


# The claim check

SOURCES = {
    "resume": "Built search for RB Global​'s asset\nplatform (2025).\n● Kafka, Redis",
    "notes.md": "I'm willing and able to learn quickly.",
}


def test_quotes_found_across_pdf_artifacts():
    cs = [claims.Claim("Built search at RB Global", "resume",
                       "built search for RB Global's asset platform"),
          claims.Claim("Learns fast", "notes.md", "willing and able to learn quickly")]
    assert [r.problem for r in claims.check(cs, SOURCES)] == ["", ""]


def test_quotes_not_found():
    cs = [claims.Claim("Rust expert", "resume", "Rust"),
          claims.Claim("x", "_Profile/nope.md", "anything"),
          claims.Claim("y", "resume", "  ")]
    assert [r.problem for r in claims.check(cs, SOURCES)] == [
        "quote not found in resume", "unknown source '_Profile/nope.md'", "no quote"]


def test_report_lists_failures_and_stretches():
    cs = [claims.Claim("Kafka at scale", "resume", "Kafka", "\"at scale\" isn't stated"),
          claims.Claim("Rust", "resume", "Rust")]
    out = claims.report(claims.check(cs, SOURCES))
    assert "1 of 2 claims quote their source." in out
    assert "- Rust — quote not found in resume" in out
    assert "- Kafka at scale — \"at scale\" isn't stated (source: resume: \"Kafka\")" in out


def test_claims_file_must_be_claims():
    with pytest.raises(UserError, match="not a list of claims"):
        claims.parse('[{"claim": "no source"}]')


# Salient points

def test_points_quote_on_one_line():
    text = points.render([points.Point("AI", "", "_Profile/skills.md", "Claude; MCP,\n  agentic")])
    assert points.parse(text)[0].quote == "Claude; MCP, agentic"


def test_points_round_trip_and_users_own():
    ps = [points.Point("Built search", "search experience", "resume", "Built search")]
    text = points.render(ps) + "- My own point,\n  wrapped onto two lines\n"
    assert points.parse(text) == [*ps, points.Point("My own point, wrapped onto two lines")]


def test_rules_ship_with_the_package():
    assert "Never fabricate" in files("gnfj.applying").joinpath("rules.md").read_text()


def resume():
    return {
        "updated": "December 3, 2026",
        "contact": {"name": "Pat Doe", "website": "https://pat.example", "email": "pat@example.com",
                    "phone": "", "linkedin": "https://linkedin.com/in/pat",
                    "github": "https://github.com/pat"},
        "summary": ["Backend *engineer* with snake_case [notes], see https://pat.example/x."],
        "skills": [["Languages", "Java, C++"]],
        "projects": [["Search (2026)", "Python"]],
        "experience": [
            {"title": "Sabbatical: Building (https://pat.example/p)", "when": "2025 – present",
             "bullets": ["Built an app."]},
            {"title": "Engineer | Acme", "when": "2024 – 2025",
             "bullets": ["Built services.", ["Search", "relevance tuning"]]}],
        "certifications": ["CKAD (2021)"],
        "education": [{"degree": "B.S. Computer Science | Tufts", "note": "Dual degree."}],
    }


def test_resume_as_rendercv_input():
    from gnfj.applying import render_resume

    r = render_resume.rendercv_input(resume())
    cv = r["cv"]
    assert "phone" not in cv and r["design"]["theme"] == "engineeringresumes"
    assert r["design"]["typography"]["alignment"] == "justified-with-no-hyphenation"
    assert r["settings"]["current_date"] == "2026-12-03"
    assert cv["social_networks"] == [{"network": "LinkedIn", "username": "pat"},
                                     {"network": "GitHub", "username": "pat"}]
    s = cv["sections"]
    # plain text: Markdown's special characters escaped, URLs linked
    assert s["Summary"] == [r"Backend \*engineer\* with snake\_case \[notes\], see "
                            "[https://pat.example/x](https://pat.example/x)."]
    sabbatical, acme = s["Professional Experience"]
    assert (sabbatical["position"], acme["position"], acme["company"]) == (
        "Sabbatical", "Engineer", "Acme")
    assert acme["highlights"] == ["Built services.", "**Search:** relevance tuning"]
    assert s["Selected Projects"] == [{"bullet": "**Search (2026):** Python"}]
    with pytest.raises(UserError, match="updated"):
        render_resume.rendercv_input({**resume(), "updated": "2026-12-03"})


def test_letter_gaps_after_date_and_before_signature():
    from gnfj.applying.render_letter import GAP, typst_source

    dated = typst_source("December 21, 2026\n\nHello team,\n\nBody.\n\nPat Doe\npat@example.com\n")
    assert dated.count(GAP) == 2
    assert dated.index('"December 21, 2026"') < dated.index(GAP) < dated.index('"Hello team,"')
    assert dated.rindex(GAP) < dated.index('#"Pat Doe"')
    undated = typst_source("Hello team,\n\nBody.\n\nPat Doe\npat@example.com\n")
    assert undated.count(GAP) == 1 and undated.index(GAP) > undated.index('"Body."')
    signed = typst_source("Hello team,\n\nBody.\n\nPat Doe\npat@example.com\n", "sig.png")
    assert GAP not in signed
    assert signed.index('"Body."') < signed.index('#image("sig.png"') < signed.index('#"Pat Doe"')


def test_letter_bullet_list():
    from gnfj.applying.render_letter import typst_source

    src = typst_source("Hello team,\n\nRoles:\n\n- At A, one\nwrapped.\n\n- At B, two.\n- At C.\n\n"
                       "Thanks.\n\nPat Doe\n")
    assert src.count("#list(") == 1
    assert '[#"At A, one wrapped."], [#"At B, two."], [#"At C."])' in src
    assert src.index('"Roles:"') < src.index("#list(") < src.index('"Thanks."')
    assert '"- ' not in src


def test_render_resume_and_letter(tmp_path):
    from pypdf import PdfReader

    from gnfj.applying import render_letter, render_resume

    (tmp_path / "resume.json").write_text(json.dumps(resume()))
    assert render_resume.render_file(tmp_path / "resume.json", tmp_path / "r.pdf") == 1
    # RenderCV follows "*" with U+FE0E (shown as text, not an emoji)
    page = PdfReader(tmp_path / "r.pdf").pages[0].extract_text().replace("\ufe0e", "")
    assert "Backend *engineer* with snake_case [notes]" in page and "\\" not in page
    assert page.rstrip().endswith("Page 1 of 1")
    (tmp_path / "l.md").write_text('Hello "Acme" team,\n\nA #tag, $5 and a \\ at '
                                   "https://pat.example.\n\n- An item\n\n"
                                   "Pat Doe  \npat@example.com\n")
    assert render_letter.render_file(tmp_path / "l.md", tmp_path / "l.pdf") == 1
    letter = PdfReader(tmp_path / "l.pdf")
    assert 'A #tag, $5 and a \\ at https://pat.example.' in letter.pages[0].extract_text()
    assert letter.metadata.title == "Pat Doe Cover Letter"
    assert "• An item" in letter.pages[0].extract_text()
