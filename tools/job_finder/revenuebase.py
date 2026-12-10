"""RevenueBase v2 client, stdlib only.

Verified against https://docs.revenuebase.ai on 2026-11-16:

* base URL ``https://api.revenuebase.ai``
* authentication header is ``X-Key`` (not ``Authorization``, not ``x-api-key``)
* ``POST /v2/contact/count``  free, returns audience size and how many have email
* ``POST /v2/contact/view``   free, up to 100 *masked* rows per call
* ``POST /v2/contact/preview`` paid, returns real values up to 50k rows
* ``POST /v2/organization/resolve`` semantic company match

Filters are ``{"type": "group", "op": "AND", "children": [...]}`` with leaves as
``{"type": "condition", "operator": ..., "column": ..., "value": ...}``.

Every email in the dataset is already verified valid, so there is deliberately
no ``EMAIL_STATUS`` filter anywhere in this module: filtering on it is a no-op
that looks meaningful. What matters is whether a row *has* an email at all,
which ``hasEmail`` reports.

Nothing here talks to a socket on import, and ``transport`` can be replaced, so
the CLI is testable offline.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional, Sequence

BASE_URL = "https://api.revenuebase.ai"

# Columns asked for on a paid preview. Everything here maps to a field in the
# Person table; LINKEDIN_URL and EMAIL_ADDRESS are the two the user asked for.
PREVIEW_COLUMNS: tuple[str, ...] = (
    "FULL_NAME_PER",
    "JOB_TITLE_PER",
    "JOB_LEVEL_PER",
    "JOB_FUNCTION_PER",
    "COMPANY_NAME_ORG",
    "LINKEDIN_URL_PER",
    "EMAIL_ADDRESS_PER",
    "CITY_PER",
    "COUNTRY_NAME_PER",
    "hasEmail",
    "hasMobile",
)

# Columns available for free on /view. Only the ones that identify a person:
# RevenueBase masks email and LinkedIn there, so asking for them wastes nothing
# but returns placeholders.
VIEW_COLUMNS: tuple[str, ...] = (
    "FULL_NAME_PER",
    "JOB_TITLE_PER",
    "JOB_LEVEL_PER",
    "COMPANY_NAME_ORG",
    "CITY_PER",
    "COUNTRY_NAME_PER",
    "hasEmail",
    "hasMobile",
)


class RevenueBaseError(RuntimeError):
    """Any non-2xx answer from the API, with the body kept for diagnosis."""

    def __init__(self, status: int, body: str):
        self.status = status
        self.body = body
        super().__init__(f"RevenueBase returned HTTP {status}: {body[:300]}")


class MissingKey(RevenueBaseError):
    def __init__(self) -> None:
        super().__init__(401, "no API key. Set REVENUEBASE_API_KEY or pass --api-key")


@dataclass
class Person:
    name: str
    title: str
    level: str = ""
    function: str = ""
    company: str = ""
    linkedin: str = ""
    email: str = ""
    city: str = ""
    country: str = ""
    has_email: bool = False
    has_mobile: bool = False
    rank: int = 0
    why: str = field(default_factory=list)

    def to_row(self) -> dict:
        return {
            "name": self.name, "title": self.title, "level": self.level,
            "function": self.function, "company": self.company,
            "linkedin": self.linkedin, "email": self.email,
            "city": self.city, "country": self.country,
            "has_email": self.has_email, "has_mobile": self.has_mobile,
            "rank": self.rank, "why": "; ".join(self.why),
        }


def _transport_urllib(url: str, headers: dict, body: bytes,
                      timeout: float) -> tuple[int, str]:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


Transport = Callable[[str, dict, bytes, float], tuple[int, str]]


def group(*children: dict, op: str = "AND") -> dict:
    return {"type": "group", "op": op, "children": [c for c in children if c]}


def cond(column: str, operator: str, value) -> dict:
    return {"type": "condition", "operator": operator, "column": column,
            "value": value}


class RevenueBaseClient:
    """Thin wrapper over the four endpoints this project needs.

    ``dry_run`` keeps the request bodies so a user can inspect exactly what
    would be sent, and so tests can assert on the filter shape without a key.
    """

    def __init__(self, api_key: str = "", transport: Optional[Transport] = None,
                 timeout: float = 30.0, base_url: str = BASE_URL):
        self.api_key = api_key or ""
        self._transport = transport or _transport_urllib
        self.timeout = timeout
        self.base_url = base_url.rstrip("/")
        self.sent: list[dict] = []      # every request body, in order

    # -- plumbing ---------------------------------------------------------- #

    def _post(self, path: str, payload: dict) -> dict:
        self.sent.append({"path": path, "payload": payload})
        if not self.api_key:
            raise MissingKey()
        url = f"{self.base_url}{path}"
        headers = {"Content-Type": "application/json", "X-Key": self.api_key}
        body = json.dumps(payload).encode("utf-8")
        status, text = self._transport(url, headers, body, self.timeout)
        if status < 200 or status >= 300:
            raise RevenueBaseError(status, text)
        try:
            return json.loads(text) if text.strip() else {}
        except json.JSONDecodeError as exc:
            raise RevenueBaseError(status, f"not JSON: {text[:200]}") from exc

    # -- endpoints --------------------------------------------------------- #

    def count(self, filter_: dict) -> dict:
        """Audience size plus how many of those people have an email."""
        return self._post("/v2/contact/count", {"filter": filter_, "mode": "fast"})

    def view(self, filter_: dict, limit: int = 100,
             columns: Sequence[str] = VIEW_COLUMNS) -> list[dict]:
        """Free, masked sample. Limits are enforced by the API, not by us."""
        limit = max(1, min(int(limit), 100))
        out = self._post("/v2/contact/view",
                         {"filter": filter_, "columns": list(columns),
                          "limit": limit})
        return out.get("rows", []) or []

    def preview(self, filter_: dict, limit: int = 25,
                columns: Sequence[str] = PREVIEW_COLUMNS) -> list[dict]:
        """Paid: real values instead of masked ones."""
        out = self._post("/v2/contact/preview",
                         {"filter": filter_, "columns": list(columns),
                          "limit": int(limit), "reveal": True})
        return out.get("rows", []) or []

    def resolve_organization(self, company_name: str, country: str = "",
                             result_count: int = 3) -> list[dict]:
        """Match a name to companies so a filter can use the canonical one."""
        payload: dict = {"company_name": company_name,
                         "result_count": int(result_count)}
        if country:
            payload["headquarters_country"] = country
        out = self._post("/v2/organization/resolve", payload)
        return out.get("companies", []) or []


# --------------------------------------------------------------------------- #
# turning people rows into ranked Person objects
# --------------------------------------------------------------------------- #

# --------------------------------------------------------------------------- #
# who to write to, in the order the user asked for it
# --------------------------------------------------------------------------- #
#
# Tier 1 — HR, first line. The person who owns the requisition: a recruiter or
# talent-acquisition partner reads the inbox, decides who gets a call, and is
# the one a candidate can legitimately write to. Everything else is below them
# no matter how senior, because a reply from the hiring team is the outcome.
#
# Tier 2 — the team being hired into. The sustainability/environment/ESG people
# who would be the candidate's colleagues, or the manager whose team has the
# vacancy. Worth a note when the recruiter is silent or does not exist.
#
# Everyone else is kept at the bottom rather than hidden: an unfiltered search
# can catch a relevant title the hints did not anticipate, and silently dropping
# it would hide the one useful row.

HR_FIRST_LINE = (
    # the requisition owners
    "recruiter", "recruiting", "recruitment", "talent acquisition",
    "talent partner", "talent scout", "sourcer", "sourcing", "resourcing",
    "headhunter", "staffing",
    # generalists who screen the first call
    "hr business partner", "human resources", "people partner",
    "people team", "hr generalist", "hr coordinator", "hr advisor",
    "hr officer", "hr administrator", "hr assistant",
    # French / Dutch: Belgian and Luxembourgish postings use these titles
    "chargé de recrutement", "charge de recrutement", "recrutement",
    "chargé de sélection", "gestionnaire rh", "responsable rh",
    "chargé de ressources humaines", "talent & culture", "recruteur",
    "recruiter nl", "werving", "selectie", "personeelszaken", "hr adviseur",
    "hr-adviseur", "recruitment consultant",
    # the function lead, still HR
    "head of hr", "head of people", "hr director", "hr manager",
    "talent manager", "talent lead", "people operations",
    # the top of the function still belongs to HR, not to "elsewhere"
    "chro", "chief people", "chief human resources", "chief human",
    "people director", "hr vice president",
)

# Titles that are HR but sit above the first line: they own policy, not the
# vacancy. Still tier 1, ranked below the people who actually read applications.
HR_LEADERSHIP = (
    "chief people", "chief human", "chro", "vp of hr", "vp hr",
    "vp people", "director of hr", "hr director", "head of hr",
    "head of people", "hr manager", "talent director",
)

# The team the vacancy is in. Matched against the title, so it covers both the
# hiring manager ("Sustainability Manager") and peers ("Environmental Analyst").
TEAM_HINTS = (
    "sustainability", "sustainable", "environment", "environmental",
    "esg", "csr", "rse", "duurzaamheid", "durabil", "nachhaltig",
    "hse", "ehs", "qhse", "sheq", "hsseq",
    "carbon", "climate", "climat", "energy", "energie", "decarbon",
    "biodiversity", "biodiversit", "circular", "waste", "water",
    "quality", "qualité", "compliance", "conformité",
    "operations", "exploitation", "production", "engineering",
    "ingénieur", "consultant", "analyst", "analyste",
)

_EXEC = ("chief", "ceo", "cfo", "coo", "cto", "president", "founder",
         "managing director", "board", "owner")

# A "Head of Talent Acquisition" is HR leadership, not a first-line recruiter,
# and a "Chief People Officer" is not the person who reads the inbox.
_HR_ABOVE_FIRST_LINE = ("chief", "vp ", "vice president", "director",
                        "head of", "chro")

LEVEL_WEIGHT = {
    "director": 18, "vp": 14, "head": 20, "manager": 22, "senior": 12,
    "head of department": 12, "lead": 18, "principal": 12,
    "entry": 4, "junior": 4, "intern": 0, "c-suite": 8, "owner": 10,
    "mid": 12, "": 10,
}

# Seniority of the person being hired, read off the job title. Used to prefer
# the recruiter or manager who actually covers that level: a graduate role is
# usually owned by a campus/early-careers recruiter, not a VP.
# Words that make the *vacancy* a senior one. "Manager" is deliberately absent:
# French titles say "Chargé(e) de mission" for a junior, and "ESG Manager" is a
# normal mid-level job. Seniority words only.
_SENIOR_ROLE = ("head of", "director", "chief", "vp ", "vice president",
                "senior", "principal", "lead ")


def hired_level(job_title: str) -> str:
    """'junior' | 'mid' | 'senior', from the job title being applied for."""
    low = (job_title or "").lower()
    if any(w in low for w in ("intern", "stagiaire", "trainee", "graduate",
                              "junior", "assistant", "stagiair")):
        return "junior"
    if any(w in low for w in _SENIOR_ROLE):
        return "senior"
    return "mid"


def is_hr(title: str, function: str = "") -> bool:
    blob = f"{title} {function}".lower()
    return any(h in blob for h in HR_FIRST_LINE)


def is_first_line_hr(title: str, function: str = "") -> bool:
    """An HR person who reads applications, as opposed to one who sets policy."""
    blob = f"{title} {function}".lower()
    if not any(h in blob for h in HR_FIRST_LINE):
        return False
    return not any(w in blob for w in _HR_ABOVE_FIRST_LINE)


def in_target_team(title: str, function: str = "") -> bool:
    blob = f"{title} {function}".lower()
    return any(h in blob for h in TEAM_HINTS)


# Two separate bands, far enough apart that tier 1 can never be overtaken by a
# very senior tier-2 person. Within a tier the finer scoring still applies.
TIER_HR_FIRST_LINE = 1000
TIER_HR_LEADERSHIP = 900
TIER_TEAM = 500
TIER_OTHER = 0


def tier_for(p: "Person") -> tuple[int, str]:
    """(band, label) for one person. Bands are what the user asked to see."""
    if is_first_line_hr(p.title, p.function):
        return TIER_HR_FIRST_LINE, "recruiter"
    if is_hr(p.title, p.function):
        return TIER_HR_LEADERSHIP, "HR leadership"
    if in_target_team(p.title, p.function):
        return TIER_TEAM, "hiring team"
    return TIER_OTHER, "elsewhere"


def _field(row: dict, name: str, *alts: str) -> str:
    for key in (name, *alts):
        if key in row and row[key] not in (None, "", "null"):
            return str(row[key])
    return ""


def _as_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"true", "1", "yes", "y"}


def person_from_row(row: dict) -> Person:
    has_email = _as_bool(row.get("hasEmail", row.get("HAS_EMAIL", False)))
    email = _field(row, "EMAIL_ADDRESS_PER", "EMAIL_ADDRESS")
    linkedin = _field(row, "LINKEDIN_URL_PER", "LINKEDIN_URL")
    # A masked address is not an address: the free /view endpoint returns
    # placeholders, and showing those as if they were real would be a lie.
    if email and ("*" in email or email.lower().startswith("masked")):
        email, has_email = "", has_email
    return Person(
        name=_field(row, "FULL_NAME_PER", "FULL_NAME"),
        title=_field(row, "JOB_TITLE_PER", "JOB_TITLE"),
        level=_field(row, "JOB_LEVEL_PER", "JOB_LEVEL").lower(),
        function=_field(row, "JOB_FUNCTION_PER", "JOB_FUNCTION"),
        company=_field(row, "COMPANY_NAME_ORG", "COMPANY_NAME"),
        linkedin=linkedin,
        email=email,
        city=_field(row, "CITY_PER", "CITY"),
        country=_field(row, "COUNTRY_NAME_PER", "COUNTRY_NAME"),
        has_email=has_email or bool(email),
        has_mobile=_as_bool(row.get("hasMobile", row.get("HAS_MOBILE", False))),
    )


def rank_people(people: Iterable[Person], max_rank: int = 100,
                job_title: str = "") -> list[Person]:
    """Order the shortlist the way the user asked for it.

    Two bands, in this order:

    1. **HR, first line.** The recruiter who owns the requisition. A reply from
       them is the whole point of the exercise, so nobody outranks them.
    2. **The team being hired into.** The manager whose team has the vacancy,
       then the peers the candidate would work beside.

    Everyone else stays at the bottom, kept rather than hidden.

    ``job_title`` is the posting's title; it decides which recruiter is a
    plausible owner (a graduate role is not owned by a VP of talent).
    """
    level_wanted = hired_level(job_title)
    out: list[Person] = []
    for p in people:
        band, label = tier_for(p)
        score = 0
        why: list[str] = []

        # -- within HR: first line beats leadership ------------------------ #
        if band == TIER_HR_FIRST_LINE:
            if level_wanted == "junior" and any(
                    w in f"{p.title} {p.function}".lower()
                    for w in ("campus", "graduate", "early career", "junior",
                              "stage", "intern")):
                # Big enough to beat a more senior recruiter's LEVEL_WEIGHT:
                # for a graduate vacancy the campus recruiter is the owner.
                score += 45
                why.append("recruits at your level")
            elif level_wanted == "senior" and any(
                    w in f"{p.title} {p.function}".lower()
                    for w in ("executive", "senior", "lead", "principal")):
                score += 30
                why.append("recruits at your level")
        elif band == TIER_HR_LEADERSHIP:
            why.append("HR, but sets policy rather than reading applications")

        # -- within the hiring team: the manager first --------------------- #
        if band == TIER_TEAM:
            if p.level in ("manager", "head", "head of department", "lead",
                           "director"):
                score += 40
                why.append("manages the team you would join")
            else:
                score += 10
                why.append("works in the team you would join")

        if any(h in f"{p.title}".lower() for h in _EXEC):
            score -= 15
            why.append("too senior to answer a cold note")

        if level_wanted == "junior" and p.level in ("c-suite", "director"):
            score -= 20

        score += LEVEL_WEIGHT.get(p.level, 8)

        # -- reachability: the user's stated preference --------------------- #
        if p.has_email:
            score += 25
            why.append("verified email on file")
        if p.linkedin:
            score += 15
            why.append("LinkedIn profile")
        elif not p.has_email:
            score -= 20
            why.append("no reachable contact")
        if p.has_mobile:
            why.append("mobile on file")

        # The rank is shown next to the row, so it has to descend inside a band
        # rather than saturating at the cap: 100 for the first recruiter, then
        # less for the one with no email on file.
        ceiling = {TIER_HR_FIRST_LINE: 100, TIER_HR_LEADERSHIP: 80,
                   TIER_TEAM: 65, TIER_OTHER: 25}.get(band, 25)
        floor = ceiling - 15
        p.rank = max(0, min(ceiling, max(floor, floor + max(0, score) // 4)))
        p.why = [label] + why
        out.append(p)

    out.sort(key=lambda x: (tier_for(x)[0], x.rank,
                            bool(x.has_email), bool(x.linkedin)),
             reverse=True)
    return out
