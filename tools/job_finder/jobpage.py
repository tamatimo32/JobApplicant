"""Read a job posting URL and work out the employer behind it.

One input, many possible sources. A posting can sit on the employer's own
domain (``careers.umicore.com``), on an ATS the employer rents
(``acme.teamtailor.com``, ``jobs.eu.lever.co``), or on an aggregator that is
merely *about* the employer (``eurobrussels.com``, ``jobs.linkedin.com``,
``indeed.com``). Those three cases need different answers, because querying
RevenueBase with "EuroBrussels" would return the job board's own staff rather
than the people who are hiring.

Design rule: never guess an employer name out of a slug when a better signal
exists. ``acme.teamtailor.com/jobs/123`` is a strong signal. A path segment on
an aggregator is not, so anything taken from a path is marked ``inferred`` and
the CLI shows it so the user can correct it.
"""

from __future__ import annotations

import re
import urllib.parse as up
from dataclasses import dataclass, field

# --------------------------------------------------------------------------- #
# ATS platforms: the host tells you the employer, the path does not
# --------------------------------------------------------------------------- #

# host suffix -> how to pull the tenant out of the hostname
#   "sub"  acme.teamtailor.com          -> acme
#   "path" boards.greenhouse.io/acme    -> acme
#   "query" jobs.eu.lever.co?company=x  -> x
ATS: dict[str, tuple[str, str]] = {
    "teamtailor.com": ("sub", ""),
    "bamboohr.com": ("sub", ""),
    "recruitee.com": ("sub", ""),
    "personio.com": ("sub", ""),          # acme.personio.com or acme.jobs.personio.de
    "personio.de": ("sub", ""),
    "workable.com": ("path", ""),          # apply.workable.com/acme/
    "greenhouse.io": ("path", ""),         # boards.greenhouse.io/acme
    "lever.co": ("path", ""),              # jobs.lever.co/acme
    "ashbyhq.com": ("path", ""),           # jobs.ashbyhq.com/acme
    "smartrecruiters.com": ("path", ""),   # jobs.smartrecruiters.com/acme
    "jobvite.com": ("path", ""),
    "icims.com": ("sub", ""),
    "taleo.net": ("sub", ""),
    "successfactors.com": ("sub", ""),
    "successfactors.eu": ("sub", ""),
    "myworkdayjobs.com": ("sub", ""),      # acme.wd3.myworkdayjobs.com
    "workday.com": ("sub", ""),
    "softgarden.io": ("sub", ""),
    "join.com": ("path", ""),
    "homerun.co": ("path", ""),
    "pinpointhq.com": ("sub", ""),
    "emply.com": ("sub", ""),
    "hr-manager.net": ("sub", ""),
    "cornerstone.eu": ("sub", ""),
    "avature.net": ("sub", ""),
    "eightfold.ai": ("sub", ""),
    "phenompeople.com": ("sub", ""),
}

# Hosts that are a job board or an aggregator, not the employer. Anything here
# must be resolved from the page content or from the user, never from the host.
AGGREGATORS = {
    "eurobrussels.com", "linkedin.com", "indeed.com", "glassdoor.com",
    "monster.com", "stepstone.de", "stepstone.be", "jobsinbrussels.com",
    "jobs.lu", "moovijob.com", "eures.europa.eu", "euractiv.com",
    "euraf.net", "fyeg.org", "alleyesonme.jobs", "greenjobs.nl",
    "welcometothejungle.com", "aplitrak.com", "jobrapido.com",
    "careerjet.be", "optioncarriere.be", "talent.com", "jooble.org",
    "net-empregos.com", "adzuna.be", "xing.com", "jobbank.be",
}

# Second-level labels that are part of the public suffix, so "careers.acme.be"
# yields "acme" and not "careers".
_PS = {
    "co.uk", "org.uk", "ac.uk", "gov.uk", "com.au", "net.au", "org.au",
    "co.nz", "net.nz", "org.nz", "co.za", "com.br", "com.tr", "com.cn",
    "co.jp", "co.kr", "com.mx", "co.in", "com.sg", "com.hk", "co.il",
}

# Subdomains that carry no company information.
_GENERIC_SUB = {
    "www", "careers", "career", "jobs", "job", "apply", "boards", "board",
    "recruiting", "recruit", "talent", "hire", "hiring", "work", "emploi",
    "vacatures", "stellen", "karriere", "my", "portal", "apps", "secure",
    "hire", "jobs2", "wd1", "wd2", "wd3", "wd5", "wd10", "external",
}

# Brand compounds that are written as two words. Kept explicit on purpose: a
# general "split long words" rule would turn real names into nonsense.
_BRAND_SPLITS: tuple[tuple[str, str], ...] = (
    ("Veritas", "bureauveritas"),
    ("Consultant", "neo2consultant"),
    ("Recruitment", "greenrecruitment"),
    ("Consulting", "intracconsulting"),
)

_LEGAL_SUFFIX = re.compile(
    r"\b(s\.?a\.?|n\.?v\.?|b\.?v\.?b\.?a\.?|gmbh|ltd\.?|limited|inc\.?|llc|"
    r"plc|ag|se|sarl|s\.?à\.?r\.?l|asbl|vzw|a\.?s\.?b\.?l|corp\.?|"
    r"group|holding|international)\b\.?",
    re.I,
)


@dataclass
class JobPage:
    """What we could learn about the employer from one URL."""

    url: str
    host: str
    employer: str = ""
    domain: str = ""
    country: str = ""
    location: str = ""
    job_title: str = ""
    ats: str = ""
    confidence: str = "unknown"     # "high" | "medium" | "inferred" | "unknown"
    notes: list[str] = field(default_factory=list)

    @property
    def resolved(self) -> bool:
        return bool(self.employer) or bool(self.domain)


def _split_host(host: str) -> tuple[str, str]:
    """('careers.acme.be') -> ('acme', 'acme.be')."""
    host = host.lower().split(":")[0].strip(".")
    for g in _GENERIC_SUB:
        if host.startswith(g + "."):
            remainder = host[len(g) + 1:]
            if remainder.count(".") >= 1:
                host = remainder
    labels = host.split(".")
    if len(labels) >= 3 and ".".join(labels[-2:]) in _PS:
        return labels[-3], ".".join(labels[-3:])
    if len(labels) >= 2:
        return labels[-2], ".".join(labels[-2:])
    return host, host


def _match_ats(host: str) -> tuple[str, str] | None:
    """Return (platform, route) when the host belongs to a known ATS."""
    host = host.lower()
    for suffix, (route, _) in ATS.items():
        if host == suffix or host.endswith("." + suffix):
            return suffix, route
    return None


def _tenant_from_host(host: str, platform: str) -> str:
    host = host.lower().split(":")[0]
    if not host.endswith(platform):
        return ""
    prefix = host[: -(len(platform) + 1)]
    if not prefix:
        return ""
    labels = prefix.split(".")
    for label in reversed(labels):
        if label not in _GENERIC_SUB:
            return label
    return ""


def _tenant_from_path(path: str) -> str:
    segs = [s for s in path.split("/") if s]
    for seg in segs:
        low = seg.lower()
        if low in {"jobs", "job", "careers", "career", "apply", "en", "fr",
                   "nl", "de", "gb", "us", "companies", "company"}:
            continue
        if re.fullmatch(r"\d+", seg):
            continue
        return seg
    return ""


def _humanise(slug: str) -> str:
    """'green-stems_products' -> 'Green Stems Products'.

    ATS tenants are often the brand written as one token, so split camelCase and
    keep all-caps abbreviations. Numbers are glued back to the preceding word so
    'neo2' survives as one token rather than 'Neo 2'.
    """
    slug = up.unquote(slug)
    slug = re.sub(r"[_+]+", "-", slug)
    slug = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "-", slug)      # camelCase
    words = [w for w in re.split(r"[-.]+", slug) if w]
    return " ".join(w if w.isupper() else w.capitalize() for w in words)


def _display_employer(name: str) -> str:
    """'Bureauveritas' -> 'Bureau Veritas', 'Neo2consultant' -> 'Neo2 Consultant'."""
    if not name:
        return name
    if name.isupper() or any(c.isupper() for c in name[1:]):
        return name            # already written properly by a tenant slug
    # Split the known brand compounds; a general rule would mangle real names.
    for known in _BRAND_SPLITS:
        if name.lower().endswith(known[1]):
            head = name[: -len(known[1])]
            if head:
                return head + " " + known[0]
    return name


def normalise_company(name: str) -> str:
    """Drop the legal wrapper so 'Arcadis Belgium NV' matches 'Arcadis'."""
    name = _LEGAL_SUFFIX.sub(" ", name)
    name = re.sub(r"[,;|]+", " ", name)
    name = re.sub(r"\s+", " ", name).strip(" -–—")
    return name


_COUNTRY_HINTS: dict[str, str] = {
    "be": "Belgium", "lu": "Luxembourg", "nl": "Netherlands",
    "fr": "France", "de": "Germany", "ch": "Switzerland",
    "gb": "United Kingdom", "uk": "United Kingdom", "ie": "Ireland",
    "es": "Spain", "it": "Italy", "pt": "Portugal", "pl": "Poland",
    "at": "Austria", "dk": "Denmark", "se": "Sweden", "fi": "Finland",
    "no": "Norway", "cz": "Czechia", "ro": "Romania", "gr": "Greece",
    "us": "United States", "ca": "Canada", "au": "Australia",
    "nz": "New Zealand", "ae": "United Arab Emirates", "sg": "Singapore",
    "in": "India", "br": "Brazil", "za": "South Africa",
}

# City hints, cheap but useful when the page title names one.
_CITY_HINTS = (
    "brussels", "bruxelles", "brussel", "antwerp", "antwerpen", "anvers",
    "ghent", "gent", "gand", "liège", "liege", "luik", "charleroi",
    "namur", "leuven", "louvain", "hasselt", "brugge", "bruges",
    "luxembourg", "bertrange", "kirchberg", "esch", "differdange",
    "paris", "courbevoie", "lyon", "lille", "nantes", "bordeaux",
    "amsterdam", "rotterdam", "the hague", "utrecht", "eindhoven",
    "zurich", "zürich", "geneva", "genève", "basel", "lausanne", "bern",
    "london", "manchester", "dublin", "madrid", "barcelona", "lisbon",
    "berlin", "munich", "münchen", "frankfurt", "hamburg", "vienna", "wien",
    "copenhagen", "stockholm", "oslo", "helsinki", "warsaw", "prague",
    "dubai", "abu dhabi", "sydney", "melbourne", "auckland", "wellington",
)


def country_from_host(host: str) -> str:
    _, domain = _split_host(host)
    tld = domain.rsplit(".", 1)[-1].lower()
    return _COUNTRY_HINTS.get(tld, "")


def country_from_text(text: str) -> str:
    low = text.lower()
    for code, name in _COUNTRY_HINTS.items():
        if re.search(rf"\b{re.escape(name.lower())}\b", low):
            return name
    return ""


def city_from_text(text: str) -> str:
    low = text.lower()
    for city in _CITY_HINTS:
        if re.search(rf"\b{re.escape(city)}\b", low):
            return city.title()
    return ""


def _title_from_url(path: str) -> str:
    """Last resort: '217659/Ingénieur-en-décarbonation' -> the slug, tidied."""
    segs = [s for s in path.split("/") if s]
    for seg in reversed(segs):
        if re.fullmatch(r"\d+", seg) or len(seg) < 6:
            continue
        words = [w for w in re.split(r"[-_]", up.unquote(seg)) if w]
        if len(words) >= 3:
            # Hyphen-separated slug words are one title, so capitalise each but
            # keep acronyms and short capitals intact: ESG -> ESG, not Esg.
            kept = [w if (w.isupper() and len(w) <= 4) else w.capitalize()
                    for w in words]
            # Slack-fill slugs often lead with the city: drop it, the caller
            # prints location separately.
            if len(kept) > 2 and kept[0].lower() in _CITY_HINTS:
                kept = kept[1:]
            return " ".join(kept)
    return ""


def parse_job_url(url: str, page_title: str = "") -> JobPage:
    """Work out employer and place from a posting URL.

    ``page_title`` is what the fetched page calls itself, if we have it. It is
    the best source for the job title and often names the employer too, so the
    function prefers it and falls back to the URL.
    """
    parts = up.urlsplit(url if "://" in url else "https://" + url)
    host = (parts.hostname or "").lower()
    path = parts.path or ""
    page = JobPage(url=url, host=host)

    if not host:
        page.notes.append("that does not look like a URL")
        return page

    ats = _match_ats(host)
    if ats:
        platform, route = ats
        page.ats = platform
        tenant = _tenant_from_host(host, platform) if route == "sub" else \
            _tenant_from_path(path)
        if tenant:
            page.employer = _humanise(tenant)
            page.confidence = "high"
            page.notes.append(f"employer read from the {platform} address")
        page.domain = tenant + "." + platform if route == "sub" else platform

    if not page.employer:
        is_aggregator = any(
            host == a or host.endswith("." + a) for a in AGGREGATORS
        )
        if is_aggregator:
            page.notes.append(
                f"{host} is a job board, so the employer is on the page itself")
            page.domain = ""
        else:
            _, page.domain = _split_host(host)
            slug, _ = _split_host(host)
            if slug:
                page.employer = _humanise(slug)
                page.confidence = "medium"
                page.notes.append("employer read from the domain")

    title_src = f"{page_title} {up.unquote(path)}"
    page.job_title = _clean_title(page_title)
    if not page.job_title:
        page.job_title = _title_from_url(path)

    page.country = country_from_text(page_title) or country_from_host(host)
    page.location = city_from_text(page_title) or city_from_text(
        up.unquote(path).replace("-", " "))

    if not page.country and page.location:
        page.country = {"Brussels": "Belgium", "Liège": "Belgium",
                        "Liege": "Belgium", "Charleroi": "Belgium",
                        "Luxembourg": "Luxembourg"}.get(page.location, "")

    page.employer = normalise_company(_display_employer(page.employer))
    return page


_SPLIT_TITLE = re.compile(r"\s+[|–—·•]\s+|\s+-\s+|\s*\|\s*")


def _clean_title(page_title: str) -> str:
    """'ESG Operations Specialist Job Details | Umicore' -> 'ESG Operations Specialist'."""
    if not page_title:
        return ""
    title = re.sub(
        r"\b(job details|job offer|job vacancy|vacancy|careers?|jobs)\b",
        "", page_title, flags=re.I)
    # "... - Stage (F-H-X) in COURBEVOIE, Ile-de-France, France | Employer"
    # The location tail and the gender qualifier are not part of the role name.
    title = re.split(r"\s+in\s+[A-Z]", title)[0]
    title = re.sub(r"\s*\((?:[fhmx]|f/h|x)?[-/\s]*(?:[fhmx]|f/h|x)?\)\s*$",
                   "", title, flags=re.I)
    title = re.sub(r"\s*\b(?:m/f/[xhd]|f/h/x|f-h-x|f/h|h/f)\b\s*", " ",
                   title, flags=re.I)
    title = re.sub(r"\s{2,}", " ", title).strip(" -|\u2013\u2014\u00b7,")
    parts = [p.strip(" -|\u2013\u2014\u00b7,") for p in _SPLIT_TITLE.split(title)
             if p.strip(" -|\u2013\u2014\u00b7,")]
    if not parts:
        return ""

    # Prefer the fragment that reads like a role, not a place.
    def _rank(fragment: str) -> tuple[int, int]:
        low = fragment.lower()
        penalty = sum(1 for c in _CITY_HINTS if c in low)
        penalty += 2 if low.endswith(("france", "belgium", "luxembourg")) else 0
        return (-penalty, len(fragment))

    return max(parts, key=_rank) if len(parts) > 1 else parts[0]
