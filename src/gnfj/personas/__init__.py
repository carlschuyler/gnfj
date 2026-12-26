"""Personas: a role and a career point that steer scoring (classify) for users who pick one
on Preferences, and seed a guest's preferences. A user with no persona is scored by classify's
own rules, unchanged.

Role: which titles earn points, which subject areas earn a domain bonus, whether technologies
missing from the skills cost points, and whether contract work earns a bonus. Career point: the
experience level wanted (classify.LEVELS) and title words that earn extra points.
"""

from dataclasses import dataclass, field

WRITING = ("writing / editing", 10, r"writer|editor|reporter|correspondent|journalist")


@dataclass(frozen=True)
class Role:
    label: str  # as the guest form and Preferences show it
    kinds: list[tuple[str, int, str]]  # (name, points, title regex): first match wins
    domain: str = ""  # regex: subject areas worth +5 each, up to +15; "" for none
    tech_penalty: bool = False  # technologies not among the skills cost points
    contract_bonus: bool = False  # contract / part-time / freelance: +5
    skills: list[str] = field(default_factory=list)  # seeded
    avoid: list[str] = field(default_factory=list)  # seeded


@dataclass(frozen=True)
class Career:
    label: str
    level: str  # one of classify.LEVELS: the one wanted
    title: str = ""  # regex: title words worth TITLE_POINTS
    title_name: str = ""  # what the pro says they are


ROLES = {
    "programmer": Role(
        "Programmer",
        kinds=[("software engineering", 25, r"engineer|developer|architect|programmer|\bSRE\b"),
               ("technical", 10, r"devops|data scien\w*|technical")],
        tech_penalty=True,
        skills=["Python", "Java", "JavaScript", "TypeScript", "SQL", "PostgreSQL", "Git",
                "Linux", "Docker", "Kubernetes", "AWS", "REST", "React", "CI/CD"]),
    "manager": Role(
        "Manager in tech (software)",
        kinds=[("engineering management", 25,
                r"(engineering|software|development|technical|technology|IT) "
                r"(manager|director|lead)|"
                r"(head|director|VP|vice president) of (engineering|software|technology|"
                r"product|platform|development)|\bCTO\b|\bCIO\b|"
                r"chief (technology|technical|information|product) officer"),
               ("product / program management", 25,
                r"product manager|program manager|project manager|delivery manager|"
                r"product owner|\bTPM\b"),
               ("management", 15, r"\bmanager\b|\bdirector\b|\bhead of\b"),
               ("individual contributor", 5, r"engineer|developer|architect|programmer")],
        skills=["people management", "hiring", "mentoring", "coaching", "roadmap",
                "Agile", "Scrum", "stakeholders", "cross-functional", "OKRs", "budget",
                "software delivery"]),
    "analyst": Role(
        "Geopolitical analyst",
        kinds=[("geopolitical / policy analysis", 25,
                r"(policy|political|geopolitical|risk|intelligence|country|regional|security|"
                r"threat|research|foreign affairs|OSINT|open[- ]source) analyst|\bOSINT\b|"
                r"geopolitic"),
               ("research", 20, r"researcher|research|\bfellow\b"),
               ("analysis", 10, r"\banalyst\b"),
               WRITING],
        domain=r"\b(geopolitic\w*|foreign (policy|affairs)|international (relations|affairs|"
               r"development)|national security|diplomac\w*|sanctions|political risk|"
               r"country risk|security studies|conflict|humanitarian|"
               r"open[- ]source intelligence|OSINT|elections?|democracy)\b",
        skills=["research", "analysis", "writing", "policy", "OSINT", "sanctions",
                "risk assessment", "political risk", "foreign policy",
                "international relations", "Excel", "Tableau"]),
    "translator": Role(
        "Translator",
        kinds=[("language work", 25, r"linguist|translat|locali[sz]|interpret|"
                                     r"language specialist|bilingual|transcri|annotat"),
               WRITING],
        contract_bonus=True,
        skills=["translation", "localization", "proofreading", "editing", "transcription",
                "subtitling", "interpreting", "terminology", "CAT tools", "Trados", "memoQ"]),
}

CAREERS = {
    "intern": Career("Intern", "new-hire", r"\bintern(ship)?s?\b", "internship"),
    "grad": Career("Recent grad", "new-hire",
                   r"\bnew[- ]grad(uate)?s?\b|entry[- ]level|early[- ]career|"
                   r"graduate program|recent grad(uate)?s?\b", "entry level"),
    "junior": Career("Junior", "junior"),
    "senior": Career("Senior", "senior"),
    "executive": Career("Executive", "super-senior",
                        r"\b(director|head of|VP|vice president|chief|principal|staff|"
                        r"distinguished)\b", "leadership title"),
}

TITLE_POINTS = 10  # a career point's title words
LEVEL_MATCH, LEVEL_FAR = 10, -20  # the job's level is the one wanted; two or more off


def seed(role: str, career: str, location: str = "",
         languages: list[str] | None = None, relocate: str = "") -> dict[str, str]:
    """A new guest's preferences (userprefs.PREFERENCE_FIELDS' texts) for a persona: its skills
    and avoid terms, the places given (home and acceptable; and to relocate to), and the
    languages, fluent."""
    r = ROLES[role]
    place = location.strip()
    return {"persona_role": role, "persona_career": career,
            "skills": "\n".join(r.skills), "avoid": "\n".join(r.avoid),
            "home": place, "locations": place, "relocate": relocate.strip(),
            "languages": "\n".join(f"{lang}: fluent" for lang in languages or [])}
