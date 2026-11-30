"""Work out what level a posting is asking for, and why.

Kept separate from scoring because it is the part most likely to be wrong, and
the report shows the evidence next to the score so mistakes are visible.

Includes explicit support for European Union Staff Regulations grades
(AD 5–AD 16, AST 1–AST 11, AST/SC, FG I–FG IV, Blue Book / Schuman traineeships)
and United Nations Common System grades (I-1, P-1–P-5, D-1–D-2, NO-A–NO-D,
G-1–G-7, IPSA/NPSA, JPO, YPP, UNV).
"""

from __future__ import annotations

import re

from .model import Seniority, fold

# EU & UN civil-service grade patterns (evaluated against title + body).
# Note: fold() strips hyphens/slashes into spaces ("P-2" -> "p 2", "I-1" -> "i 1").
_GRADE_RULES = [
    ("exec", r"\b(ad\s*1[2-6]|d\s*[12]|asg|usg|under\s+secretary\s+general|"
             r"assistant\s+secretary\s+general|deputy\s+director\s+general|"
             r"director\s+general)\b"),
    ("senior", r"\b(ad\s*(?:[89]|1[01])|p\s*[45]|no\s*d|ipsa\s*1[12])\b"),
    ("mid", r"\b(ad\s*[67]|p\s*3|no\s*c|ipsa\s*(?:9|10))\b"),
    ("intern", r"\b(i\s*1|blue\s+book|schuman\s+trainee(?:ship)?)\b"),
    ("graduate", r"\b(ad\s*5|fg\s*iv|fgiv|ast\s*sc\s*[12]|ast\s*[1-3]|"
                 r"p\s*[12]|jpo|junior\s+professional\s+officer|ypp|"
                 r"young\s+professionals?\s+programme|no\s*[ab12]|"
                 r"ipsa\s*[678]|npsa\s*[567]|un\s+volunteer)\b"),
]

# Ordered: the first pattern that matches the title wins. Order matters,
# "Senior Sustainability Intern" is a senior trap, not an internship, while
# "Junior Expert" is entry-level rather than senior.
_TITLE_RULES = [
    ("exec", r"\b(head|director|chief|vp|vice president|managing partner|"
             r"principal|partner|general manager|ceo|cto|cfo|founder)\b"),
    ("intern", r"\b(intern|internship|trainee|traineeship|stagiaire|stage|"
               r"stagiair|apprentice|student\s+job|job\s+etudiant)\b"),
    ("graduate", r"\b(junior\s+expert|young\s+graduate|young\s+professional)\b"),
    ("senior", r"\b(senior|sr\.?|lead|manager|team leader|experienced|"
               r"expert|specialist iii|consultant ii|advisor iii)\b"),
    ("graduate", r"\b(junior|graduate|entry level|assistant|analyst i|"
                 r"officer i|associate i|associate\s+[a-z]+\s+officer|starter)\b"),
]

_YEARS = [
    re.compile(r"(?<![0-9])([0-9]{1,2})\s*(?:\+|plus)?\s*(?:to|-|–)?\s*"
               r"(?:[0-9]{1,2})?\s*\+?\s*years?"),
    re.compile(r"minimum\s+of\s+([0-9]{1,2})\s*years?"),
    re.compile(r"at least\s+([0-9]{1,2})\s*years?"),
]

# "0-2 years" means 0 is acceptable, so the minimum is what counts.
_RANGE = re.compile(r"([0-9]{1,2})\s*(?:to|-|–)\s*([0-9]{1,2})\s*\+?\s*years?")

_NEGATIVE = re.compile(r"\b(no|without|not)\b")
_RAW_GRADE_CHECK = re.compile(
    r"\b(?:AD\s*-?\s*(?:[5-9]|1[0-6])|FG\s*-?\s*IV|FGIV|AST(?:/SC)?\s*-?\s*[1-4]|"
    r"P-[1-5]|D-[12]|I-1|NO-[ABCD12]|IPSA-(?:[6-9]|1[0-2])|NPSA-[5-7]|JPO|YPP|"
    r"Blue\s+Book|Schuman\s+trainee)",
    re.I,
)


def min_years(text: str) -> int | None:
    """The smallest number of years of experience a posting demands.

    Careful about the two traps: "0-2 years" asks for nothing, and
    "no prior experience required" contains a year-like phrase that must not
    be read as a requirement.
    """
    t = fold(text)
    if re.search(r"\b(no|without|not)\b[^.]{0,40}years?", t):
        return 0
    if re.search(r"\bno (prior |previous )?(professional )?experience\b", t):
        return 0
    if re.search(r"\b(0|zero)[- ]to[- ]([0-2])[- ]years?\b", t):
        return 0

    found: list[int] = []
    for m in _RANGE.finditer(t):
        found.append(int(m.group(1)))
    for m in _YEARS:
        for g in m.finditer(t):
            if g.group(1).isdigit():
                found.append(int(g.group(1)))
    real = [f for f in found if f <= 30]
    if not real:
        return None
    return min(real)


def _detect_institution_grade(raw_title: str, raw_desc: str) -> tuple[str, str]:
    """Detect explicit EU/UN grade codes when formatted as grades (e.g. P-2, AD 5, FG IV)."""
    for source_label, raw in (("title", raw_title), ("notice", raw_desc[:1200])):
        if not raw or not _RAW_GRADE_CHECK.search(raw):
            continue
        folded = fold(raw)
        for level, pattern in _GRADE_RULES:
            m = re.search(pattern, folded)
            if m and m.group(0).strip():
                token = m.group(0).strip().upper()
                return level, f'{source_label} grade "{token}"'
    return "", ""


def detect(title: str, description: str = "") -> Seniority:
    # Senior trap check ("Senior Sustainability Intern") still wins first on title
    t = fold(title)
    d = fold(description)
    years = min_years(description) if description else None

    if re.search(r"\b(senior|sr\.?|chief|head|director|vp)\b", t) and re.search(
        r"\b(intern|internship|trainee|stagiaire)\b", t
    ):
        return Seniority(level="senior", years=years, evidence='title says "senior"')

    grade_level, grade_ev = _detect_institution_grade(title, description)

    level, evidence = "", ""
    for name, pattern in _TITLE_RULES:
        m = re.search(pattern, t)
        if m and m.group(0).strip():
            level, evidence = name, f'title says "{m.group(0).strip()}"'
            break

    # Explicit EU/UN civil-service grade overrides generic "Expert"/"Officer"
    # or fills in unspecified titles ("Administrator (AD 5)", "Expert (FG IV)").
    if grade_level and (not level or level == "unspecified" or "expert" in evidence):
        level, evidence = grade_level, grade_ev

    if not level:
        # The body sometimes states the level when the title does not.
        if re.search(r"\b(junior|graduate scheme|entry level|"
                     r"0 to 2 years|first experience)\b", d):
            level, evidence = "graduate", "body says junior or entry level"
        elif re.search(r"\b(senior|5\+ years|seven years|eight years)\b", d):
            level, evidence = "senior", "body asks for senior experience"
        else:
            level, evidence = "unspecified", "no explicit level"

    # Years trump the title: "Senior Analyst, 0-2 years" is a junior role with
    # an inflated name, and vice versa.
    if years is not None:
        if years <= 2 and level != "intern":
            level = "graduate"
            evidence = f"{years} years or fewer asked"
        elif years >= 6 and level in {"graduate", "unspecified", "intern"}:
            level = "senior"
            evidence = f"{years} years asked"

    return Seniority(level=level, years=years, evidence=evidence)
