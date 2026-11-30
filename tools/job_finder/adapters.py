"""Adapters: turn one fetched page into Posting objects.

Each adapter is small and boring on purpose. If an adapter gets complicated,
the site probably publishes JSON-LD and should be handled by ``JsonLdAdapter``
instead, which is the one that survives redesigns.

Order of preference, in ``pick_adapter``: JSON-LD, then a site-specific
adapter, then the generic link heuristic, then the page itself as a single
posting (which is how an employer careers page with one open role looks).
"""

from __future__ import annotations

import re
import urllib.parse as up
from dataclasses import dataclass
from datetime import date
from typing import Optional

from . import config as C
from . import html as H
from .content import (
    ROLE_COMPOUND as _STRONG_COMPOUND,
    ROLE_WORDS as _STRONG,
    _norm_url,
    clean_title as _clean_title,
    detect_language,
    evaluate_job_page,
    has_role_word,
    is_error_page_url,
    is_header_or_hub_title,
    is_non_posting_url,
)
from .dates import parse_date, parse_deadline
from .model import Posting, Source, fold
from .seniority import detect


@dataclass
class Context:
    source: Source
    base_url: str
    today: date
    language: str = ""


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #

# URLs that point to a specific job detail page rather than a bare /careers hub.
_URL_JOB_DETAIL = re.compile(
    r"(/job_display/|/job-detail|/jobdetails|/viewjob|/requisition|"
    r"/job/[^/?#]+|/poste/[^/?#]+|/annonce/[^/?#]+|"
    r"/jobs/[^/?#]+|/vacanc(?:y|ies)/[^/?#]+|/vacatures?/[^/?#]+|"
    r"/positions?/[^/?#]+|/openings?/[^/?#]+|"
    r"/offres?-d['’-]?emplois?/[^/?#]+|/emplois?/[^/?#]+|"
    r"/stellenangebote?/[^/?#]+|"
    r"/careers?/(?:jobs?/|vacanc(?:y|ies)/|[^/?#]*\d{3,})|"
    r"/(?:vacatures?|vacanc(?:y|ies)|jobs?|offres?-d['’-]?emplois?|stellenangebote?)-"
    r"(?!alerts?\b|search\b|fairs?\b)[a-z0-9][^/?#]{4,}|"
    r"(?:jobdetails|job-detail|vacanc|position)[^?#]*\?(?:[^#]*&)?id=[A-Za-z0-9_-]{3,}|"
    r"[?&](?:gh_jid|job[_-]?id|jid|position[_-]?id|requisition[_-]?id|vacancy[_-]?id)=\w+)",
    re.IGNORECASE,
)

# Functional/domain words that distinguish a role-less job slug ("Études
# patrimoniales", "Carbon Accounting") from a bare person name ("Sarah Janssens").
_JOB_TOPIC_HINT = re.compile(
    r"\b(sustainability|durabilite|duurzaamheid|nachhaltigkeit|"
    r"environment\w*|environnement\w*|milieu\w*|umwelt\w*|"
    r"climate|klimaat|klima|carbon|carbone|energy|energie|"
    r"water|waste|afval|dechets|biodiversit\w*|nature|"
    r"esg|rse|csr|csrd|qhse|hse|sheq|ehs|iso|lca|"
    r"compliance|conformite|policy|audit|consulting|advisory|"
    r"engineering|research|science|data|analytics|software|it|"
    r"agronom\w*|agricult\w*|supply chain|procurement|logistics|"
    r"finance|legal|marketing|communications?|operations|quality|"
    r"etudes|patrimoniales|project\w*|projekt\w*)\b"
)

_ATS_HOSTS = (
    "greenhouse.io", "lever.co", "myworkdayjobs.com", "smartrecruiters.com",
    "recruitee.com", "personio.de", "personio.com", "teamtailor.com",
    "workable.com", "bamboohr.com", "ashbyhq.com", "avature.net",
    "jobvite.com", "icims.com", "successfactors.eu", "successfactors.com",
    "taleo.net", "cvwarehouse.com", "jobtoolz.com", "connexys.nl", "otalent.be",
    "hibob.com", "eightfold.ai", "oraclecloud.com", "csod.com",
    "pageuppeople.com", "homerun.co", "join.com", "sweco.careers",
)

_MULTI_PART_TLDS = {
    "co.nz", "org.nz", "govt.nz", "ac.nz",
    "com.au", "org.au", "gov.au", "edu.au", "net.au",
    "co.uk", "org.uk", "gov.uk", "ac.uk",
    "fgov.be", "ac.be", "gov.ae", "ac.ae", "co.ae",
}

_NOISE = re.compile(
    r"\b(login|log in|sign in|register|subscribe|newsletter|privacy|cookies?|"
    r"terms|about us|contact|faq|sitemap|search|home|back to|apply now|"
    r"save this job|email me jobs|view all|see all|read more|share|"
    r"connexion|s'inscrire|mentions legales|nous contacter|accueil|"
    r"spontaneous application|candidature spontanee|open sollicitatie)\b")

_GENERIC_JOB_CTA = re.compile(
    r"^(?:read(?:\s+full)?(?:\s+job)?(?:\s+description)?|read\s+more|learn\s+more|"
    r"more\s+info(?:rmation)?|view(?:\s+the)?\s+(?:job|vacancy|role|position)|"
    r"see\s+(?:job|vacancy|details)|apply(?:\s+now)?|"
    r"decouvrez\s+et\s+postulez|voir\s+l\s*(?:offre|annonce)|lire\s+la\s+suite|"
    r"en\s+savoir\s+plus|postuler|"
    r"bekijk(?:\s+de)?(?:\s+volledige)?\s+vacature|lees\s+meer|meer\s+info|"
    r"soll?iciteer(?:\s+nu)?|mehr\s+erfahren|zur\s+stelle)$"
)

_SLUG_PREFIX_STRIP = re.compile(
    r"^(?:vacatures?|vacanc(?:y|ies)|jobs?|offres?-d-?emplois?|stellenangebote?)-",
    re.IGNORECASE,
)


def _registrable_domain(host: str) -> str:
    host = host.lower().strip(".").removeprefix("www.")
    parts = [p for p in host.split(".") if p]
    if len(parts) <= 2:
        return host
    tail2 = ".".join(parts[-2:])
    if tail2 in _MULTI_PART_TLDS and len(parts) >= 3:
        return ".".join(parts[-3:])
    return tail2


def _is_ats_host(url: str) -> bool:
    host = up.urlsplit(url).netloc.lower()
    return any(host == h or host.endswith("." + h) for h in _ATS_HOSTS)


def _same_site(url: str, base: str) -> bool:
    a = up.urlsplit(url).netloc.lower().removeprefix("www.")
    b = up.urlsplit(base).netloc.lower().removeprefix("www.")
    if not a or not b:
        return False
    if a == b or a.endswith("." + b) or b.endswith("." + a):
        return True
    # Do not equate two different employer tenants on a shared ATS domain.
    if _is_ats_host(url) or _is_ats_host(base):
        return False
    return _registrable_domain(a) == _registrable_domain(b)


def _title_from_job_url(url: str) -> str:
    """Derive a provisional human title from `?title=...` or a job-detail URL slug."""
    sp = up.urlsplit(url)
    qs = up.parse_qs(sp.query)
    for key in ("title", "jobTitle", "job_title"):
        vals = qs.get(key)
        if vals and vals[0].strip():
            return re.sub(r"\s+", " ", up.unquote_plus(vals[0])).strip()

    segments = [seg for seg in sp.path.split("/") if seg]
    for seg in reversed(segments):
        # Skip pure numeric IDs at the end of paths (/job/Slug-Name/1377595057/)
        if re.fullmatch(r"[0-9a-f-]{4,}", seg, re.I) and not re.search(r"[g-z]", seg, re.I):
            continue
        seg = up.unquote(seg)
        seg = re.sub(r"\.[a-z0-9]{2,5}$", "", seg, flags=re.I)
        seg = _SLUG_PREFIX_STRIP.sub("", seg)
        # Strip trailing requisition numbers like "-12345" or "_R0037"
        seg = re.sub(r"[-_]+(?:r?\d{3,}|[a-f0-9]{8,})$", "", seg, flags=re.I)
        words = [w for w in re.split(r"[-_+]+", seg) if w]
        if len(words) >= 2:
            return " ".join(w if w.isupper() else w.capitalize() for w in words)
    return ""


def _candidate_title_for_anchor(anchor: H.Anchor, href: str, employer: str = "") -> str:
    """Resolve the cleanest candidate job title from an anchor (card, CTA, or plain)."""
    if anchor.heading:
        h_title = _clean_title(anchor.heading, employer)
        if (6 <= len(h_title) <= 160
                and not is_header_or_hub_title(h_title, employer)
                and not _GENERIC_JOB_CTA.match(fold(h_title))):
            return h_title

    raw_text = (anchor.text or "").strip()
    title = _clean_title(raw_text, employer)
    folded = fold(title)
    if _GENERIC_JOB_CTA.match(folded) and _URL_JOB_DETAIL.search(href):
        slug_title = _clean_title(_title_from_job_url(href), employer)
        if slug_title and not re.search(
            r"\b(spontaneous|spontanee|spontane|open\s+sollicitatie|open\s+application)\b",
            fold(slug_title),
        ):
            return slug_title
    return title


def _looks_like_posting(anchor: H.Anchor, base: str, employer: str = "") -> bool:
    href = up.urljoin(base, anchor.href)
    if not href.startswith("http"):
        return False
    if is_non_posting_url(href, base):
        return False
    detail_url = bool(_URL_JOB_DETAIL.search(href))
    if not _same_site(href, base) and not _is_ats_host(href) and not detail_url:
        return False

    title = _candidate_title_for_anchor(anchor, href, employer)
    if len(title) < 6 or len(title) > 160:
        return False
    if is_header_or_hub_title(title, employer):
        return False
    folded = fold(title)
    has_role = has_role_word(title)
    if _NOISE.search(folded) and not has_role:
        return False

    words = title.split()
    # Explicit role noun in a 2+ word anchor ("Stagiair duurzaamheid",
    # "Data analist energie", "Junior Sustainability Analyst")
    if len(words) >= 2 and has_role:
        return True

    # A specific job-detail URL (/vacatures/1001, /job/slug, ?gh_jid=...) still
    # needs either a numeric job ID or a functional/domain topic word so random
    # two-word person names ("Sarah Janssens") on employee pages never slip in.
    if detail_url and len(words) >= 2:
        has_id = bool(re.search(r"\d{2,}", up.urlsplit(href).path + up.urlsplit(href).query))
        if has_id or _JOB_TOPIC_HINT.search(folded):
            return True

    return False


# --------------------------------------------------------------------------- #
# careers-page discovery
# --------------------------------------------------------------------------- #

# Anchors whose text or href says "this is where the vacancies live". Kept
# separate from _STRONG because the language of a careers link is different
# from the language of a job title.
_CAREERS_TEXT = re.compile(
    r"\b(careers?|jobs?|vacancies|vacancy|openings?|work with us|join us|"
    r"join our team|werken bij|jobs bij|carrieres?|carriere|nous rejoindre|"
    r"rejoignez|emplois?|offres? d emploi|stellen|karriere|stellenangebote|"
    r"offene stellen|arbeite bei|trabaja|empleo)\b")

_OPENINGS_TEXT = re.compile(
    r"\b(open positions?|current openings?|job openings?|all jobs|view jobs|"
    r"search jobs|see all|vacancies|vacatures|alle vacatures|bekijk vacatures|"
    r"nos offres|offres d emploi|voir les offres|toutes nos offres|"
    r"offene stellen|stellenangebote)\b")

_CAREERS_HREF = re.compile(
    r"(/careers?\b|/jobs?\b|/jobs?[-_/]|/vacanc|/werken-bij|/werkenbij|"
    r"/carrieres?|/karriere|/emplois?\b|/offres?-emploi|/stellenangebote?|"
    r"/join-us|/work-with-us|/open-positions|/job-openings|/search-jobs)",
    re.IGNORECASE)

# Pages that contain the words "careers" or "jobs" but are not a listing:
# press releases, job-alert signups, employee testimonials, or error pages.
_CAREERS_NOISE = re.compile(
    r"\b(blog|news|press|article|stor(y|ies)|testimonial|alumni|"
    r"job alert|jobalert|alertes? emploi|newsletter|login|sign in|register|"
    r"employee login|intranet|error|errorpage|errortype|exception|notfound|404|"
    r"privacy|cookie|terms|sitemap|faq)\b")


def _strip_locale_query(url: str) -> str:
    sp = up.urlsplit(url)
    kept = [
        (k, v) for k, v in up.parse_qsl(sp.query, keep_blank_values=True)
        if k.lower() not in {"locale", "lang", "language", "hl"}
    ]
    path = sp.path.rstrip("/") or "/"
    return up.urlunsplit((sp.scheme.lower(), sp.netloc.lower().removeprefix("www."),
                          path, up.urlencode(kept), ""))


def find_careers_url(page: H.Page, base_url: str) -> str:
    """The best careers/listing URL linked from a page, or "".

    Used when a registry row has no ``listing_url`` or when ``listing_url`` is
    a corporate careers splash page that links out to the actual vacancy list
    or ATS board.
    """
    best, best_score = "", 0
    norm_base = _norm_url(base_url) if base_url else ""
    base_no_locale = _strip_locale_query(base_url) if base_url else ""
    for a in page.anchors:
        href = (a.href or "").strip()
        text = (a.text or "").strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        url = up.urljoin(base_url, href)
        if not url.startswith("http"):
            continue
        if is_error_page_url(url):
            continue
        if norm_base and _norm_url(url) == norm_base:
            continue
        # Ignore pure language-switcher links pointing to the exact same page.
        if base_no_locale and _strip_locale_query(url) == base_no_locale:
            continue
        ats = _is_ats_host(url)
        if not _same_site(url, base_url) and not ats:
            continue
        url_path = up.urlsplit(url).path or "/"
        folded = fold(f"{url_path} {text}")
        if _CAREERS_NOISE.search(folded):
            continue

        score = 0
        if ats:
            score += 3
        if _CAREERS_HREF.search(url_path):
            score += 3
        if _CAREERS_TEXT.search(fold(text)):
            score += 2
        if _OPENINGS_TEXT.search(fold(text)):
            score += 2
        if _CAREERS_TEXT.search(fold(url_path.replace("/", " "))):
            score += 1
        if score >= 2 and score > best_score:
            best, best_score = url, score
    return best


# --------------------------------------------------------------------------- #
# adapters
# --------------------------------------------------------------------------- #

class JsonLdAdapter:
    """schema.org JobPosting. Highest precision, so it runs first."""

    name = "jsonld"

    def match(self, page: H.Page) -> bool:
        return bool(H.job_postings(page))

    def parse(self, page: H.Page, ctx: Context) -> list[Posting]:
        out: list[Posting] = []
        for item in H.job_postings(page, ctx.base_url):
            emp = item["employer"] or ctx.source.name
            title = _clean_title(item["title"], emp)
            if not title or is_header_or_hub_title(title, emp):
                continue
            url = item["url"] or ctx.base_url
            desc = item["description"] or ""
            lang = detect_language(
                desc, item["language"] or page.lang, ctx.language)
            p = Posting(
                url=url,
                title=title,
                raw_title=item["title"],
                employer=emp,
                # the posting states its own country; trust it over the source,
                # because one careers page can advertise several countries
                country=_country_code(item["location"]) or ctx.source.country,
                location=item["location"],
                language=(lang or "")[:2],
                salary=item["salary"],
                description=desc,
                posted=parse_date(item["date_posted"], ctx.today),
                deadline=parse_date(item["valid_through"], ctx.today),
                source_id=ctx.source.id,
                source_name=ctx.source.name,
                adapter=self.name,
            )
            if item.get("remote") and "remote" not in fold(p.location):
                p.location = (p.location + ", remote").strip(", ")
            p.seniority = detect(p.title, p.description)
            out.append(p)
        return out


class EuroBrusselsAdapter:
    """EuroBrussels cards: the title anchor, then employer, town and a blurb.

    The link slug looks tempting but drops stop words ("Compassion in World
    Farming" becomes ``Compassion_in_World_Farming`` while the title loses its
    "and"), so word counts do not line up. Read the surrounding markup instead
    and fall back to the slug only for the employer.
    """

    name = "eurobrussels"

    def match(self, page: H.Page) -> bool:
        return any("/job_display/" in a.href for a in page.anchors)

    def parse(self, page: H.Page, ctx: Context) -> list[Posting]:
        cards = _eurobrussels_cards(page.text)
        out, seen = [], set()
        for a in page.anchors:
            if "/job_display/" not in a.href or a.href in seen:
                continue
            seen.add(a.href)
            title = _clean_title(a.text)
            card = (cards.get(a.text) or cards.get(fold(a.text))
                    or cards.get(title) or cards.get(fold(title)) or {})
            employer = _titlecase(card.get("employer", ""))
            town = card.get("location", "")
            p = Posting(
                url=up.urljoin(ctx.base_url, a.href), title=title,
                raw_title=a.text, employer=employer or ctx.source.name,
                country=ctx.source.country or _country_code(town),
                location=town, language="en",
                description=card.get("blurb", ""),
                posted=parse_date(card.get("posted", ""), ctx.today),
                deadline=parse_deadline(card.get("deadline", ""), ctx.today),
                source_id=ctx.source.id, source_name=ctx.source.name,
                adapter=self.name,
            )
            p.seniority = detect(p.title)
            out.append(p)
        return out


_EURO_POSTED = re.compile(
    r"^(posted\s+(today|yesterday|\d+\s+\w+\s+ago)|\d+\s+days?\s+left|"
    r"deadline\s+[^\n]+|saved!?|save this job)$", re.IGNORECASE)
# a card can carry a posted line and a deadline line; keep both, the posted
# one is what freshness scoring needs and the deadline is what "gone" needs
_EURO_DEADLINE = re.compile(r"^(deadline\s+.*|\d+\s+days?\s+left)$", re.I)
# "Europe" contains "eur", so match a currency amount, not the letters.
_EURO_SALARY = re.compile(r"(€\s?[\d.,]+|\bEUR\s?[\d.,]+|"
                          r"\b\d[\d.,]*\s*(?:€|EUR)\b|\bsalary\b|"
                          r"\bper (?:year|month|annum)\b)", re.IGNORECASE)


_EURO_TAGS = re.compile(r"^([A-Z][A-Za-z &/().'-]+){2,}$")


def _looks_like_title(candidate: str, nxt: str) -> bool:
    return (10 <= len(candidate) <= 160
            and not _EURO_POSTED.match(candidate)
            and not _EURO_SALARY.search(candidate)
            and not candidate.endswith((".", ":", ";"))
            and (" " in candidate or len(candidate) > 12)
            and 2 <= len(nxt) <= 90
            and not nxt.endswith(".")
            and not _EURO_POSTED.match(nxt))


def _eurobrussels_cards(text: str) -> dict[str, dict]:
    """Group the page text into cards, keyed by title (raw and folded).

    A card is read in a fixed order, which is how both saved pages are laid
    out: title, employer, optional town, optional salary, optional blurb and
    tags, then the posted and deadline lines, which always come last and are
    what freshness and "is this still open" depend on. The card ends at the
    first line after the dates that looks like a new title.
    """
    lines = [ln.strip() for ln in text.split("\n")]
    lines = [ln for ln in lines if ln]
    out: dict[str, dict] = {}
    i = 0
    while i < len(lines) - 1:
        candidate, nxt = lines[i], lines[i + 1]
        if not _looks_like_title(candidate, nxt):
            i += 1
            continue

        location, salary, blurb = "", "", ""
        j = i + 2
        if j < len(lines) and len(lines[j]) <= 40 and not _special(lines[j]):
            location = lines[j]
            j += 1
        if j < len(lines) and _EURO_SALARY.search(lines[j]) and lines[j] != location:
            salary = lines[j]
            j += 1
        if j < len(lines) and not _special(lines[j]) and len(lines[j]) >= 40:
            blurb = lines[j]
            j += 1
            # tags run straight on from the blurb in the saved markup
            while j < len(lines) and not _special(lines[j]) \
                    and not _looks_like_title(lines[j],
                                              lines[j + 1] if j + 1 < len(lines) else ""):
                j += 1

        posted = deadline = ""
        while j < len(lines) and _special(lines[j]):
            line = lines[j]
            if _EURO_DEADLINE.match(line):
                deadline = line
            elif line.lower().startswith(("posted", "just posted")):
                posted = line
            j += 1
        # A card always carries a date or two; if the walk consumed the whole
        # page it has run away, so treat this candidate as prose and move on.
        if not posted and not deadline and not salary:
            i += 1
            continue

        d = {"employer": nxt, "location": location, "posted": posted,
             "deadline": deadline, "blurb": blurb, "salary": salary}
        out.setdefault(candidate, d)
        out.setdefault(fold(candidate), d)
        i = max(j, i + 1)
    return out


def _special(line: str) -> bool:
    """A line that is metadata rather than prose."""
    return bool(_EURO_POSTED.match(line) or _EURO_SALARY.search(line))


class LinkListAdapter:
    """The fallback for any board: follow posting-shaped anchors."""

    name = "links"
    base = ""
    employer = ""

    def match(self, page: H.Page) -> bool:
        n = self._count(page)
        if n >= 3:
            return True
        # Small consultancies often have only 1 or 2 open vacancies at a time.
        # Accept 1-2 links when they carry both a job-detail URL and an explicit
        # role noun, provided the page itself is not already a single posting.
        if n >= 1 and not SinglePostingAdapter(employer=self.employer).match(page):
            return self._strong_count(page) >= 1
        return False

    def _count(self, page: H.Page) -> int:
        return sum(1 for a in page.anchors
                   if _looks_like_posting(a, self.base, self.employer))

    def _strong_count(self, page: H.Page) -> int:
        total = 0
        for a in page.anchors:
            if not _looks_like_posting(a, self.base, self.employer):
                continue
            href = up.urljoin(self.base, a.href)
            cand_title = _candidate_title_for_anchor(a, href, self.employer)
            if _URL_JOB_DETAIL.search(href) and has_role_word(cand_title):
                total += 1
        return total

    def parse(self, page: H.Page, ctx: Context) -> list[Posting]:
        self.base = ctx.base_url
        self.employer = ctx.source.name
        out, seen = [], set()
        for a in page.anchors:
            if not _looks_like_posting(a, ctx.base_url, ctx.source.name):
                continue
            url = up.urljoin(ctx.base_url, a.href)
            title = _candidate_title_for_anchor(a, url, ctx.source.name)
            key = fold(title)
            if not title or url in seen or key in seen:
                continue
            seen.add(url)
            seen.add(key)
            p = Posting(
                url=url, title=title, raw_title=a.text,
                employer=ctx.source.name, country=ctx.source.country,
                language=ctx.language, source_id=ctx.source.id,
                source_name=ctx.source.name, adapter=self.name,
                description="",
            )
            p.seniority = detect(title)
            out.append(p)
        return out


class SinglePostingAdapter:
    """A direct posting URL or careers page advertising one concrete role.

    Uses ``evaluate_job_page`` so company homepages AND generic ``/careers``
    landing pages ("Careers at X", "Join our team", "Werken bij Y") are never
    mistaken for job postings.
    """

    name = "single"

    def __init__(self, employer: str = "") -> None:
        self.employer = employer

    def match(self, page: H.Page) -> bool:
        verdict = evaluate_job_page(page, employer=self.employer)
        return verdict.is_job

    def parse(self, page: H.Page, ctx: Context) -> list[Posting]:
        employer = ctx.source.name
        verdict = evaluate_job_page(
            page, base_url=ctx.base_url, employer=employer,
            fallback_lang=ctx.language, today=ctx.today,
        )
        if not verdict.is_job:
            return []
        title = verdict.title
        if " at " in title.lower():
            head, _, tail = title.partition(" at ")
            cleaned_head = _clean_title(head, tail)
            if cleaned_head and not is_header_or_hub_title(cleaned_head, tail):
                title = cleaned_head
                employer = _clean_title(tail) or employer
        if is_header_or_hub_title(title, employer):
            return []
        p = Posting(
            url=ctx.base_url,
            title=title,
            raw_title=page.h1 or page.title,
            employer=verdict.employer or employer,
            country=_country_code(verdict.location) or ctx.source.country,
            location=verdict.location or page.meta.get("og:locality", ""),
            language=verdict.language or ctx.language,
            salary=verdict.salary,
            posted=verdict.posted,
            deadline=verdict.deadline,
            description=verdict.description[:6000],
            source_id=ctx.source.id,
            source_name=ctx.source.name,
            adapter=self.name,
        )
        p.seniority = detect(p.title, p.description)
        return [p]


ADAPTERS = [JsonLdAdapter(), EuroBrusselsAdapter(), LinkListAdapter(),
            SinglePostingAdapter()]


def pick_adapter(page: H.Page, base_url: str, employer: str = ""):
    LinkListAdapter.base = base_url      # set before match() is called
    LinkListAdapter.employer = employer
    for adapter in ADAPTERS:
        if isinstance(adapter, SinglePostingAdapter):
            adapter.employer = employer
        try:
            if adapter.match(page):
                return adapter
        except Exception:                                      # noqa: BLE001
            continue
    return None


_COUNTRY_CODES = {
    "belgium": "BE", "luxembourg": "LU", "switzerland": "CH",
    "australia": "AU", "new zealand": "NZ", "united arab emirates": "AE",
    "be": "BE", "lu": "LU", "ch": "CH", "au": "AU", "nz": "NZ", "ae": "AE",
    "belgique": "BE", "belgie": "BE", "luxemburg": "LU", "suisse": "CH",
    "schweiz": "CH", "uae": "AE", "vereinigte arabische emirate": "AE",
}


def _country_code(location: str) -> str:
    tail = fold(location).split(",")[-1].strip()
    return _COUNTRY_CODES.get(tail, "")


def _titlecase(text: str) -> str:
    """Capitalise an employer name without destroying acronyms.

    "BDEW" and "ECOS" are how these organisations write themselves; "Bdew" is
    how a naive capitaliser writes them.
    """
    small = {"of", "and", "the", "for", "de", "du", "des", "la", "le", "les",
             "den", "der", "und", "von", "van", "in", "on", "&"}
    out = []
    for i, word in enumerate(text.split()):
        if sum(c.isupper() for c in word) >= 2:
            out.append(word)                       # keep acronyms
        elif i and word.lower() in small:
            out.append(word.lower())
        else:
            out.append("-".join(p[:1].upper() + p[1:]
                                for p in word.split("-")))
    return " ".join(out)


def extract_postings(html_text: str, ctx: Context) -> tuple[list[Posting], str]:
    """(postings, adapter_name). Never raises; a bad page yields nothing."""
    try:
        page = H.parse(html_text)
    except Exception:                                          # noqa: BLE001
        return [], "error"
    if not page.anchors and not page.text and not page.ld_json:
        return [], "empty"

    adapter = pick_adapter(page, ctx.base_url, ctx.source.name)
    if adapter is None:
        return [], "no-adapter"
    try:
        postings = adapter.parse(page, ctx)
    except Exception:                                          # noqa: BLE001
        return [], f"{adapter.name}-error"

    out = []
    for p in postings[:C.MAX_POSTINGS_PER_SOURCE]:
        if not p.title or is_header_or_hub_title(p.title, p.employer):
            continue
        if adapter.name == "single":
            p.deadline = p.deadline or parse_deadline(page.text[:4000], ctx.today)
        if not p.country:
            p.country = ctx.source.country
        out.append(p)
    return out, adapter.name
