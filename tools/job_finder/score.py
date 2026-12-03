"""Turn a posting into a number out of 100, with the arithmetic exposed.

Every point awarded here is recorded in ``Breakdown.reasons`` so the HTML
report can show the calculation rather than asking the reader to trust it.
"""

from __future__ import annotations

import re
from datetime import date

from . import config as C
from .content import posting_language
from .language_requirements import required_other_languages
from .model import Breakdown, Keyword, Posting, Source, fold
from .seniority import detect

# --------------------------------------------------------------------------- #
# keyword matching, built once per run
# --------------------------------------------------------------------------- #

class KeywordIndex:
    """All keyword rows, compiled, split by weight for fast matching."""

    def __init__(self, keywords: list[Keyword]):
        self.by_weight: dict[int, list[tuple[Keyword, re.Pattern]]] = {
            3: [], 2: [], 1: []}
        seen: set[tuple[str, int]] = set()
        for kw in keywords:
            key = (fold(kw.text), kw.weight)
            if key in seen or not kw.text.strip():
                continue
            seen.add(key)
            self.by_weight.setdefault(kw.weight, []).append(
                (kw, kw.pattern))

    def match(self, posting: Posting) -> list[tuple[Keyword, int]]:
        """[(keyword, count)] for every keyword that occurs, best first."""
        body = fold(posting.description[:6000])
        title = fold(posting.title)
        hits: list[tuple[Keyword, int]] = []
        for weight in (3, 2, 1):
            for kw, pattern in self.by_weight.get(weight, []):
                in_title = len(pattern.findall(title))
                in_body = len(pattern.findall(body))
                count = in_body + in_title * 2
                if count:
                    hits.append((kw, count))
        return hits


def keyword_points(hits: list[tuple[Keyword, int]], title_hits: set[str]) -> tuple[float, list[dict]]:
    """Diminishing returns: each further hit of the same weight is worth 55%
    of the one before it, evaluated per weight class.

    A posting that names three different core concepts beats one that says
    "sustainability" eleven times, which is the behaviour we want.
    """
    total = 0.0
    detail: list[dict] = []
    for weight in (3, 2, 1):
        group = [(k, n) for k, n in hits if k.weight == weight]
        if not group:
            continue
        # strong keywords first inside a weight class
        group.sort(key=lambda kn: (-kn[1], -len(kn[0].text)))
        for i, (kw, n) in enumerate(group):
            base = C.KEYWORD_BASE[weight] * (C.KEYWORD_DECAY ** i)
            # more occurrences of the same phrase add a little, capped
            repeat = min(n - 1, 3) * 1.5
            bonus = C.TITLE_BONUS[weight] if kw.text in title_hits else 0.0
            pts = base + repeat + bonus
            total += pts
            detail.append({
                "keyword": kw.text,
                "theme": kw.theme,
                "weight": weight,
                "count": n,
                "in_title": kw.text in title_hits,
                "points": round(pts, 1),
            })

    has_core = any(k.weight >= 2 for k, _ in hits)
    cap = C.MAX_KEYWORD
    if not has_core:
        cap = C.MAX_KEYWORD * C.OFFTOPIC_ONLY_CAP
    capped = min(total, cap)
    detail.append({"_subtotal": round(total, 1), "_cap": cap,
                   "_applied": round(capped, 1)})
    return capped, detail


# --------------------------------------------------------------------------- #
# the other components
# --------------------------------------------------------------------------- #

def seniority_points(p: Posting) -> tuple[int, list[str]]:
    s = p.seniority
    pts = C.SENIORITY_POINTS.get(s.level, C.SENIORITY_POINTS["unspecified"])
    reasons = [f"level {s.level}: {s.evidence}"]
    if s.years is not None:
        if s.years > C.YEARS_OVER_REACH:
            pts = min(pts, -10)
            reasons.append(f"{s.years} years asked, out of reach")
        elif s.years > C.YEARS_TOLERATED:
            pts -= 4
            reasons.append(f"{s.years} years asked, a stretch")
    return pts, reasons


def geography_points(p: Posting, sector_remote: bool = False) -> tuple[int, list[str]]:
    loc_blob = fold(p.location + " " + p.title)
    if sector_remote or "remote" in loc_blob or "home based" in loc_blob:
        return C.REMOTE_POINTS, ["location is remote / home-based"]
    if not p.country:
        return C.COUNTRY_POINTS.get(C.ANCHOR_COUNTRY) - 4, ["country unknown"]
    if p.country in C.COUNTRY_POINTS:
        pts = C.COUNTRY_POINTS[p.country]
        note = "anchor country" if p.country == C.ANCHOR_COUNTRY else "in scope"
        return pts, [f"{p.country}: {note}"]
    if p.country == "EU":
        return 9, ["EU: European institution scope"]
    return C.OUTSIDE_POINTS, [f"{p.country} is outside the six target countries"]


def language_points(p: Posting) -> tuple[int, list[str]]:
    lang = (p.language or "").lower()[:2]
    pts = C.LANGUAGE_POINTS.get(lang, C.LANGUAGE_POINTS[""])
    label = {"en": "English", "fr": "French", "nl": "Dutch", "de": "German"}.get(lang, "unknown")
    return pts, [f"posting language: {label}"]


def employer_points(source: Source | None, posting: Posting) -> tuple[int, list[str]]:
    sector = (source.sector if source else "") or ""
    if sector:
        pts = C.EMPLOYER_SECTOR_POINTS.get(sector, C.EMPLOYER_SECTOR_DEFAULT)
        reasons = [f"sector {sector}"]
        if source and source.is_employer:
            pts += C.REGISTRY_EMPLOYER_BONUS
            reasons.append("named employer in the registry")
        return min(pts, C.MAX_EMPLOYER), reasons

    # A posting found on a board: guess from the text.
    t = fold(posting.title + " " + posting.description[:800])
    if re.search(r"\bconsultanc|consulting|advisory\b", t):
        return C.EMPLOYER_SECTOR_POINTS["services"], ["looks like a consultancy"]
    if re.search(r"\b(ngo|non-profit|not for profit|charity|foundation)\b", t):
        return C.EMPLOYER_SECTOR_POINTS["ngo"], ["looks like an NGO"]
    if re.search(r"\b(university|institute|research centre|research center)\b", t):
        return C.EMPLOYER_SECTOR_POINTS["research"], ["looks like a research body"]
    if re.search(r"\b(commission|agency|ministry|authority|parliament)\b", t):
        return C.EMPLOYER_SECTOR_POINTS["public_body"], ["looks like a public body"]
    return C.EMPLOYER_SECTOR_DEFAULT, ["employer type inferred from text"]


def _freshness_curve(days: int) -> int:
    anchors = C.FRESHNESS_ANCHORS
    if days <= anchors[0][0]:
        return anchors[0][1]
    for (d0, v0), (d1, v1) in zip(anchors, anchors[1:]):
        if d0 <= days <= d1:
            span = d1 - d0 or 1
            return round(v0 + (v1 - v0) * (days - d0) / span)
    return anchors[-1][1]


def freshness_points(p: Posting, today: date) -> tuple[int, list[str]]:
    if not p.posted:
        return C.FRESHNESS_UNKNOWN, ["no posted date found"]
    days = (today - p.posted).days
    if days < 0:
        days = 0
    return _freshness_curve(days), [f"posted {days} days ago"]


# --------------------------------------------------------------------------- #
# penalties and exclusions
# --------------------------------------------------------------------------- #

_UNPAID = re.compile(r"\b(unpaid|no salary|not remunerated|non-remunerate|"
                     r"volunteer (position|role)|benevolat|sans remuneration)\b")
_COMMISSION = re.compile(r"\b(commission only|100% commission|"
                         r"self-employed|freelance only|commission-based)\b")
_AGENCY = re.compile(r"\b(recruitment agency|staffing agency|"
                     r"we are recruiting on behalf of|our client is)\b")

# --------------------------------------------------------------------------- #
# eligibility gates (hard exclusions, see config.EXCLUDE_IF)
#
# The applicant's standing rules: only English and/or French postings, no
# PhDs, no obligatory Dutch, and no academic internships that require
# university enrolment. These are gates, not penalties: a posting that
# trips one is excluded from the main list (visible only under the report's
# "Show excluded" toggle, with the reason printed).
#
# All patterns run on folded text (lowercase, accents stripped, punctuation
# collapsed to spaces), so "Ph.D." arrives as "ph d", "étudiant" as
# "etudiant" and "fließend" as "flie end". Requirement words are matched in
# both orders ("Dutch required" and "vloeiend Nederlands"). Each gate has
# an explicit negation guard, so "Dutch is not required" and "no PhD
# required" do not exclude, while "PhD preferred" never matches in the
# first place (no requirement word nearby).
# --------------------------------------------------------------------------- #

# A negation word near the language/degree word cancels the requirement
# reading ("Dutch is not required", "no PhD required", "geen PhD vereist").
# The window is tight (20 chars) and "no prior/previous/experience" does not
# count, so "No prior experience. Dutch required." still excludes.
_NEG_WORD = r"(?:not|no (?!prior|previous|experience)|without|geen|pas|kein|nicht|sans)"


def _negated(word: str) -> re.Pattern:
    return re.compile(
        rf"\b({word})[^.]{{0,20}}\b{_NEG_WORD}\b"
        rf"|\b{_NEG_WORD}\b[^.]{{0,20}}\b({word})\b")


# An "or" linking an ACCEPTED language (or a lower degree, for the PhD
# gate) makes the match an ALTERNATIVE, not a requirement: "fluent in
# English and French or Dutch" is satisfiable without Dutch, and "Master's
# or PhD required" without a PhD, so neither may exclude. The window is
# the match plus 14 folded characters before it, which catches
# "English or Dutch required" without leaking into the previous sentence
# ("… is a plus. Dutch required." still excludes).
_ALT_LANG = re.compile(r"\b(english|eng|french|francais|anglais)\b")
_ALT_DEGREE = re.compile(r"\b(masters?|master s|msc|m sc|bachelor s?|bsc|ba|ma)\b")


def _requires(pattern: re.Pattern, blob: str,
              alt: re.Pattern | None = None) -> bool:
    for m in pattern.finditer(blob):
        if alt is not None:
            window = blob[max(0, m.start() - 14):m.end()]
            if " or " in window and alt.search(window):
                continue        # an accepted alternative, not a requirement
        return True
    return False


_DUTCH_NEG = _negated(r"dutch|nederlands")
_GERMAN_NEG = _negated(r"german|deutsch")
_PHD_NEG = _negated(r"phd|ph d|doctorate|doctorat")

# "Dutch required" (language first) and "vloeiend Nederlands" (adjective
# first), plus CEFR levels ("Dutch (C1)", "C1 Nederlands") and the
# standalone "Nederlandstalig" (Dutch-speaking) adjective.
_DUTCH_FWD = re.compile(
    r"\b(dutch|nederlands|nederlandstalig\w*|nederlandse)\b[^.]{0,60}"
    r"\b(fluent|native|required|mandatory|essential|mother tongue|must|"
    r"necessary|needed|excellent|uitstekend|vloeiend|perfect|c1|c2|b2|"
    r"speaker|speaking)\b")
_DUTCH_REV = re.compile(
    r"\b(fluent|native|excellent|uitstekend|vloeiend|perfect|mother tongue|"
    r"moedertaal|c1|c2)\b[^.]{0,30}\b(dutch|nederlands)\b")
_DUTCH_ALONE = re.compile(r"\bnederlandstalig\w*\b")

_GERMAN_FWD = re.compile(
    r"\b(german|deutsch\w*)\b[^.]{0,60}"
    r"\b(fluent|native|required|mandatory|essential|mother tongue|must|"
    r"necessary|needed|excellent|flie end|fliessend|perfect|c1|c2|b2|"
    r"speaker|speaking|erforderlich|vorausgesetzt)\b")
_GERMAN_REV = re.compile(
    r"\b(fluent|native|excellent|flie end|fliessend|perfect|mother tongue|"
    r"muttersprache|c1|c2)\b[^.]{0,30}\b(german|deutsch)\b")

# PhD / doctoral roles. The title patterns fire on their own; the body
# patterns need a requirement word nearby, so "PhD preferred" or "PhD an
# asset" does not exclude, while "PhD required", "must hold a PhD" and
# "PhD candidates" do. "Holders" is deliberately absent: "PhD holders
# preferred" is not a requirement.
_PHD_TITLE = re.compile(
    r"\b(phd|ph d|doctoral|doctorant\w*|postdoc\w*|post doctoral|"
    r"postdoctoral|promovendus|promovenda|doktorand\w*|phd in)\b")
_PHD_BODY = re.compile(
    r"\b(phd|ph d|doctorate|doctoral degree|doctorat|these de doctorat)\b"
    r"[^.]{0,60}\b(required|mandatory|essential|must|minimum|candidates?|"
    r"students?|researchers?|positions?|fellows?|programme|program|"
    r"enrolled|enrolment|enrollment)\b")
_PHD_BODY_REV = re.compile(
    r"\b(required|must hold|must have|minimum)\b[^.]{0,40}"
    r"\b(phd|ph d|doctorate|doctoral)\b")
_PHD_ROLE = re.compile(
    r"\b(doctoral researcher|phd researcher|phd candidate|phd student|"
    r"phd fellow|doctoral fellow|doctorant\w*|these de doctorat)\b")

# Academic internships: an internship that requires university enrolment.
# The applicant cannot take these, so they are excluded. "Students welcome"
# or "recent graduates welcome" is not a requirement and does not exclude.
# The title patterns (academic internship, afstudeerstage, stage obligatoire,
# Pflichtpraktikum, thesis internship, student job) fire on their own; the
# body patterns need an enrolment word near an internship word.
_ACADEMIC_TITLE = re.compile(
    r"\b(academic internship|internship academic|academische stage|"
    r"stage academique|afstudeerstage|afstudeer stage|stage obligatoire|"
    r"verplichte stage|pflichtpraktikum|thesis internship|"
    r"internship thesis|graduation internship|student job|jobstudent|"
    r"werkstudent|job etudiant)\b")
_INTERN_WORD = (r"intern\w*|trainee\w*|stage|stagiaire|stagiair|praktikum|"
                r"apprentice\w*|student job|jobstudent|werkstudent")
_ENROL_WORD = (r"enrolled|enrolment|enrollment|registered student|currently studying|"
               r"current student|must be a student|studying at|ects|"
               r"for credit|academic credit|credit bearing|mandatory|"
               r"obligatory|compulsory|final year|last year|inscrit|"
               r"etudiant|etudiante|ingeschreven|student aan|afstudeer\w*|"
               r"eingeschrieben|immatrikuliert|thesis|memoire")
_ACADEMIC_FWD = re.compile(
    rf"\b({_INTERN_WORD})\b[^.]{{0,80}}\b({_ENROL_WORD})\b")
_ACADEMIC_REV = re.compile(
    rf"\b({_ENROL_WORD})\b[^.]{{0,80}}\b({_INTERN_WORD})\b")
# "No enrolment required" / "open to graduates" cancels the enrolment
# reading; the title patterns above still exclude on their own.
_NO_ENROLMENT = re.compile(
    r"\b(no (enrolment|enrollment|need to be enrolled)|not.*enrolled|"
    r"open to (recent )?graduates|recent graduates (welcome|encouraged|"
    r"eligible))\b")


def _requires_dutch(blob: str) -> bool:
    if _DUTCH_ALONE.search(blob):
        return True
    if _DUTCH_NEG.search(blob):
        return False
    return (_requires(_DUTCH_FWD, blob, _ALT_LANG)
            or _requires(_DUTCH_REV, blob, _ALT_LANG))


def _requires_german(blob: str) -> bool:
    if _GERMAN_NEG.search(blob):
        return False
    return (_requires(_GERMAN_FWD, blob, _ALT_LANG)
            or _requires(_GERMAN_REV, blob, _ALT_LANG))


def _is_phd(title: str, blob: str) -> bool:
    if _PHD_TITLE.search(title):
        return True
    if _PHD_ROLE.search(blob):
        return True
    if _PHD_NEG.search(blob):
        return False
    return (_requires(_PHD_BODY, blob, _ALT_DEGREE)
            or _requires(_PHD_BODY_REV, blob, _ALT_DEGREE))


def _is_academic_intern(title: str, blob: str) -> bool:
    if _ACADEMIC_TITLE.search(title):
        return True
    if _NO_ENROLMENT.search(blob):
        return False
    return bool(_ACADEMIC_FWD.search(blob) or _ACADEMIC_REV.search(blob))


def penalties_for(p: Posting, breakdown_level: str) -> tuple[int, list[str], list[str]]:
    """(points, reasons, exclusion reasons)."""
    blob = fold(p.title + " " + p.description[:4000])
    points = 0
    reasons: list[str] = []
    excluded: list[str] = []

    def hit(name: str, why: str, exclude_key: str | None = None) -> None:
        nonlocal points
        points += C.PENALTY[name]
        reasons.append(f"{why} ({C.PENALTY[name]:+d})")
        if exclude_key and C.EXCLUDE_IF.get(exclude_key):
            excluded.append(why)

    if _UNPAID.search(blob):
        hit("unpaid", "unpaid position")
    if _COMMISSION.search(blob):
        hit("commission_only", "commission-only or freelance-only", "commission_only")
    required_languages = required_other_languages(p.title, p.description)
    if _requires_dutch(blob) or "Dutch" in required_languages:
        hit("dutch_required", "Dutch required (only English/French accepted)",
            "dutch_required")
    if _requires_german(blob) or "German" in required_languages:
        hit("german_required", "German required (only English/French accepted)",
            "german_required")
    for language in required_languages:
        if language not in {"Dutch", "German"}:  # handled by the original gates
            hit("other_language_required",
                f"{language} required (only English/French accepted)",
                "other_language_required")
    if _is_phd(fold(p.title), blob):
        hit("phd", "PhD / doctoral role", "phd")
    if _is_academic_intern(fold(p.title), blob):
        hit("academic_internship",
            "academic internship requiring university enrolment",
            "academic_internship")
    lang = (p.language or "").lower()[:2]
    if lang and lang not in ("en", "fr"):
        label = {"nl": "Dutch", "de": "German"}.get(lang, lang.upper())
        points += C.PENALTY["non_en_fr"]
        reasons.append(f"posting is in {label}, only English/French accepted "
                       f"({C.PENALTY['non_en_fr']:+d})")
        if C.EXCLUDE_IF.get("non_en_fr"):
            excluded.append(f"posting is in {label} (only English/French accepted)")
    if _AGENCY.search(blob):
        hit("staffing_agency", "posting is written by a recruiter on behalf of a client")

    if p.seniority.level == "exec":
        excluded.append("executive role (head, director or partner)")
        if C.EXCLUDE_IF.get("seniority_exec"):
            reasons.append("executive title")
    elif re.search(r"\b(senior|lead|head|principal)\b", fold(p.title)):
        hit("senior_title", "senior wording in the title")

    if p.seniority.years is not None and p.seniority.years > C.YEARS_OVER_REACH:
        points += C.PENALTY["years_over_reach"]
        reasons.append(f"{p.seniority.years} years of experience asked "
                       f"({C.PENALTY['years_over_reach']:+d})")
        if C.EXCLUDE_IF.get("years_over_reach"):
            excluded.append(f"{p.seniority.years} years of experience asked")

    if p.deadline and p.deadline < date.today():
        hit("deadline_passed", "deadline has passed", "deadline_passed")

    return points, reasons, excluded


# --------------------------------------------------------------------------- #
# assemble
# --------------------------------------------------------------------------- #

def band_for(total: int) -> str:
    for name, floor, _ in C.BANDS:
        if total >= floor:
            return name
    return C.BANDS[-1][0]


def score(posting: Posting, source: Source | None, index: KeywordIndex,
          today: date) -> Breakdown:
    # always re-detect: an adapter may have run before the description was
    # filled in, and seniority is what decides the exclusions
    posting.seniority = detect(posting.title, posting.description)
    posting.language = posting_language(posting.description, posting.language)

    b = Breakdown()
    hits = index.match(posting)
    title_hits = {kw.text for kw, _ in hits
                  if kw.pattern.search(fold(posting.title))}

    kw_raw, detail = keyword_points(hits, title_hits)
    b.keyword = int(round(kw_raw))
    b.matched = detail

    b.seniority, sr = seniority_points(posting)
    b.geography, gr = geography_points(posting)
    b.language, lr = language_points(posting)
    b.employer, er = employer_points(source, posting)
    b.freshness, fr = freshness_points(posting, today)

    pen, pr, excl = penalties_for(posting, posting.seniority.level)
    if source and source.verified == "no":
        pen += C.PENALTY["unverified_source"]
        pr.append("registry row was inferred, domain unconfirmed "
                  f"({C.PENALTY['unverified_source']:+d})")
    b.penalties = pen

    raw = (b.keyword + b.seniority + b.geography + b.language +
           b.employer + b.freshness + b.penalties)
    b.total = max(0, min(100, raw))
    b.band = band_for(b.total)

    if excl:
        b.excluded = True
        b.exclude_reason = "; ".join(dict.fromkeys(excl))

    b.reasons = (
        [f"keyword relevance {b.keyword}/35"] +
        [f"  + {d['points']:g} {d['keyword']} (weight {d['weight']}"
         f"{', in title' if d.get('in_title') else ''})"
         for d in [x for x in detail if "keyword" in x][:6]] +
        (["  " + f"raw subtotal {detail[-1]['_subtotal']:g}, capped at "
                  f"{detail[-1]['_cap']:g}"] if detail and "_subtotal" in detail[-1]
         else []) +
        [f"seniority {b.seniority:+d}"] + [f"  {r}" for r in sr] +
        [f"location {b.geography:+d}"] + [f"  {r}" for r in gr] +
        [f"language {b.language:+d}"] + [f"  {r}" for r in lr] +
        [f"employer {b.employer:+d}"] + [f"  {r}" for r in er] +
        [f"freshness {b.freshness:+d}"] + [f"  {r}" for r in fr] +
        [f"penalties {b.penalties:+d}"] + [f"  {r}" for r in pr]
    )
    return b
