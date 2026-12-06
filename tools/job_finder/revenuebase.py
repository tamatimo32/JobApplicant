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

# Titles that mean "this person decides who gets hired". A referral to any of
# these is worth more than a cold application, which is the point of the tool.
RECRUITER_HINTS = (
    "recruit", "talent acquisition", "talent partner", "sourcing",
    "resourcing", "hr business partner", "people partner", "head of people",
    "hr manager", "human resources",
)
# The hiring manager for an environment/sustainability role usually sits here.
MANAGER_HINTS = (
    "sustainability", "environment", "environmental", "esg", "csr", "rse",
    "hse", "qhse", "sheq", "carbon", "climate", "energy", "decarbon",
    "quality", "compliance", "operations",
)
_EXEC = ("chief", "ceo", "cfo", "coo", "cto", "president", "founder",
         "managing director", "board")

LEVEL_WEIGHT = {
    "director": 18, "vp": 14, "head": 20, "manager": 22, "senior": 12,
    # The API returns "Head" for heads of department; unmapped it fell through
    # to the 8-point default and outranked by an entry-level recruiter.
    "head of department": 12, "lead": 18, "principal": 12,
    "entry": 4, "junior": 4, "intern": 0, "c-suite": 8, "owner": 10,
    "mid": 12, "": 10,
}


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


def rank_people(people: Iterable[Person], max_rank: int = 100) -> list[Person]:
    """Order by who is most likely to answer, and say why.

    The scoring is deliberately legible: the printed "why" has to explain the
    position, or the user cannot trust the order enough to use it.
    """
    out: list[Person] = []
    for p in people:
        blob = f"{p.title} {p.function}".lower()
        score = 0
        why: list[str] = []

        if any(h in blob for h in RECRUITER_HINTS):
            score += 26
            why.append("recruiter")
        if any(h in blob for h in MANAGER_HINTS):
            score += 20
            why.append("hiring area")
        if any(h in blob for h in _EXEC):
            score -= 10
            why.append("too senior to reply to a cold application")

        score += LEVEL_WEIGHT.get(p.level, 8)
        if p.level in ("manager", "head", "head of department", "lead"):
            why.append("manages the team you would join")

        if p.has_email:
            score += 22
            why.append("verified email on file")
        if p.linkedin:
            score += 14
            why.append("LinkedIn profile")
        elif not p.has_email:
            score -= 12
            why.append("no reachable contact")
        if p.has_mobile:
            why.append("mobile on file")

        p.rank = max(0, min(max_rank, score))
        p.why = why
        out.append(p)

    # Sort by rank, then put people who are actually contactable first.
    out.sort(key=lambda x: (x.rank, bool(x.linkedin), bool(x.has_email)),
             reverse=True)
    return out
