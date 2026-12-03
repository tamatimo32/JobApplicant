"""Adapters: turn one fetched page into Posting objects.

Each adapter is small and boring on purpose. If an adapter gets complicated,
the site probably publishes JSON-LD and should be handled by ``JsonLdAdapter``
instead, which is the one that survives redesigns.

Order of preference, in ``pick_adapter``: JSON-LD, then a site-specific
adapter, then the generic link heuristic, then the page itself as a single
posting (which is how an employer careers page with one open role looks).
"""

from __future__ import annotations

import html as _std_html
import re
import urllib.parse as up
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date, timedelta
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from typing import Optional

from . import config as C
from . import html as H
from .content import (
    ROLE_COMPOUND as _STRONG_COMPOUND,
    ROLE_WORDS as _STRONG,
    _NON_POSTING_PATH,
    _norm_url,
    clean_title as _clean_title,
    detect_language,
    page_posted_date,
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
    r"/(?:l/[a-z]{2}(?:-[a-z]{2})?/)?o/[a-z0-9][^/?#]{3,}|"
    r"/jobs/[^/?#]+|/vacanc(?:y|ies)/[^/?#]+|/vacatures?/[^/?#]+|"
    r"/positions?/[^/?#]+|/openings?/[^/?#]+|"
    r"/offres?-d['’-]?emplois?/[^/?#]+|/emplois?/[^/?#]+|"
    r"/stellenangebote?/[^/?#]+|"
    r"/eeas/vacancy-notice-[^/?#]+|/jobSearchDescription/\d+|"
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
    r"tell\s+me\s+more|more\s+info(?:rmation)?|more\s+details|details|"
    r"go\s+to\s+(?:the\s+)?(?:vacancy|job|role|position|offer)|"
    r"view(?:\s+the)?\s+(?:job|vacancy|role|position|details)|"
    r"see\s+(?:job|vacancy|details)|apply(?:\s+now)?|"
    r"decouvrez\s+et\s+postulez|voir\s+l\s*(?:offre|annonce)|voir\s+le\s+poste|"
    r"lire\s+la\s+suite|en\s+savoir\s+plus|postuler|"
    r"bekijk(?:\s+de)?(?:\s+volledige)?\s+vacature|naar\s+de\s+vacature|"
    r"ontdek\s+meer|lees\s+meer|meer\s+info|"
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
    r"privacy|cookie|terms|sitemap|faqs?|saved vacanc\w*|saved jobs|"
    r"career advice|job skills|post a job|post job|ajouter une offre|"
    r"recruiter|select advert|career event\w*|evenement\w*|"
    r"why join|why work|waarom werken|troeven|verhalen|career path\w*|"
    r"explore our careers|puratos magic|tractebel experience|"
    r"chercheur d\s*emploi|spontaneous|spontane|spontanee|unsolicited)\b"
)

_UNWANTED_LOCALE_SEGMENT = re.compile(
    r"^/(?:ja|zh|zh-cn|zh-tw|ko|ar|ru|tr|pl|cs|hu|ro|bg|el|hr|sk|sl|lt|lv|et|"
    r"pt|pt-br|es|it|sv|fi|da|no|he|th|vi|id|ms)(?:/|$)",
    re.IGNORECASE,
)
_LEADING_LOCALE_SEG = re.compile(r"^/[a-z]{2}(?:-[a-z]{2})?(?=/|$)", re.I)


def _strip_locale_query(url: str) -> str:
    sp = up.urlsplit(url)
    kept = [
        (k, v) for k, v in up.parse_qsl(sp.query, keep_blank_values=True)
        if k.lower() not in {"locale", "lang", "language", "hl"}
    ]
    path = _LEADING_LOCALE_SEG.sub("", sp.path or "/")
    path = path.rstrip("/") or "/"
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
    base_path = up.urlsplit(base_url).path if base_url else "/"
    already_on_hub = bool(_CAREERS_HREF.search(base_path or ""))

    for a in page.anchors:
        href = (a.href or "").strip()
        text = (a.text or "").strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        # A bare email address used as an href ("contactus@example.com")
        # urljoins into a fake careers path ("…/careers/contactus@…").
        # It is a contact link, never a vacancy list.
        if "@" in href:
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
        url_sp = up.urlsplit(url)
        url_path = url_sp.path or "/"
        if _UNWANTED_LOCALE_SEGMENT.search(url_path):
            continue
        if _NON_POSTING_PATH.search(url_path):
            continue
        if "contact" in url_path.lower() and not _CAREERS_HREF.search(url_path):
            continue
        ats = _is_ats_host(url)
        if not _same_site(url, base_url) and not ats:
            continue
        # Do not jump from a /jobs hub into one specific vacancy detail link
        # unless moving onto a dedicated ATS subdomain.
        if already_on_hub and not ats and _URL_JOB_DETAIL.search(url):
            if not _OPENINGS_TEXT.search(fold(text)):
                continue
        folded = fold(f"{url_path} {text}")
        if _CAREERS_NOISE.search(folded):
            continue

        score = 0
        if ats:
            score += 4
        if _CAREERS_HREF.search(url_path):
            score += 3
        if _CAREERS_TEXT.search(fold(text)):
            score += 2
        if _OPENINGS_TEXT.search(fold(text)):
            score += 3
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
        items = H.job_postings(page, ctx.base_url)
        for item in items:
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
                posted=(parse_date(item["date_posted"], ctx.today)
                        or (page_posted_date(page, ctx.today)
                            if len(items) == 1 else None)),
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
                country=_country_code(town) or ctx.source.country,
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
        if n >= 1 and not SinglePostingAdapter(
            employer=self.employer, base_url=self.base, source_category=self.source_category
        ).match(page):
            return self._strong_count(page) >= 1
        return False

    source_category = ""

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
        self.source_category = ctx.source.category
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


# --------------------------------------------------------------------------- #
# EU & UN Institution Adapters (HTML + Official RSS Feeds)
# --------------------------------------------------------------------------- #

_UNTALENT_EXPIRED_MARKER = "after this post, you will find only expired jobs"
_UNTALENT_EMPTY_MARKER = "nothing at the moment"
_UNTALENT_DAYS_LEFT_RE = re.compile(r"\b(\d{1,3})\s+days?\s+left\b", re.I)
_UNTALENT_HOURS_LEFT_RE = re.compile(r"\b(?:\d+\s+hours?\s+left|last\s+day)\b", re.I)


class UnTalentAdapter:
    """UNTalent (untalent.org): server-rendered UN & IO aggregator.

    Active openings appear strictly ABOVE the ``After this post, you will find
    only expired jobs.`` banner; everything below carries ``Deadline passed``.
    """

    name = "untalent"
    base = ""

    def match(self, page: H.Page) -> bool:
        if "untalent.org" not in (self.base or "").lower():
            return False
        path = up.urlsplit(self.base).path.lower()
        return path.startswith(("/jobs", "/jobs-at-"))

    def parse(self, page: H.Page, ctx: Context) -> list[Posting]:
        text_low = (page.text or "").lower()
        if _UNTALENT_EMPTY_MARKER in text_low and _UNTALENT_EXPIRED_MARKER not in text_low:
            # Verify there are no active job cards before the empty marker
            if text_low.find(_UNTALENT_EMPTY_MARKER) < 2500:
                return []

        # Walk anchors in document order, tracking agency/location/contract context
        # and stopping as soon as we pass into the expired section.
        active_text = page.text or ""
        exp_idx = active_text.lower().find(_UNTALENT_EXPIRED_MARKER)
        cutoff_titles: set[str] = set()
        if exp_idx != -1:
            expired_tail = active_text[exp_idx:]
            active_text = active_text[:exp_idx]
            for ln in expired_tail.splitlines():
                s = ln.strip()
                if len(s) >= 8:
                    cutoff_titles.add(fold(s))

        # Parse active card metadata blocks from active_text
        card_meta = _parse_untalent_text_blocks(active_text, ctx.today)

        out: list[Posting] = []
        seen: set[str] = set()
        current_agency = ""

        for a in page.anchors:
            href = (a.href or "").strip()
            if not href:
                continue
            full = up.urljoin(ctx.base_url, href)
            sp = up.urlsplit(full)
            if "untalent.org" not in sp.netloc.lower():
                continue
            path = sp.path.rstrip("/")
            if path.startswith("/link/") or path == "/membership":
                continue
            if path.startswith("/jobs-at-"):
                label = (a.text or "").strip()
                if label and not label.lower().startswith("logo of"):
                    current_agency = label
                continue
            if not path.startswith("/jobs/") or path.endswith("/apply"):
                continue
            # Skip filter/category links (/jobs/in-environment/contract-all/europe)
            segs = [s for s in path.split("/") if s]
            if len(segs) != 2 or segs[1].startswith(("in-", "contract-")):
                continue

            raw_t = (a.text or "").strip()
            if not raw_t or raw_t.lower() in {"more info", "apply now", "details"}:
                continue
            title = _clean_title(raw_t)
            if not title or len(title) < 6:
                continue
            if cutoff_titles and fold(title) in cutoff_titles:
                # Reached the expired section
                break
            if full in seen:
                continue
            seen.add(full)

            meta = card_meta.get(fold(title), {})
            if meta.get("expired"):
                continue
            agency = meta.get("agency") or current_agency or ctx.source.name
            loc = meta.get("location", "")
            cc = _country_code(loc) or (ctx.source.country if ctx.source.country == "BE" else "GLOBAL")
            tags = meta.get("tags", "")
            p = Posting(
                url=full,
                title=title,
                raw_title=raw_t,
                employer=agency,
                country=cc,
                location=loc,
                language="en",
                deadline=meta.get("deadline"),
                description=tags,
                source_id=ctx.source.id,
                source_name=ctx.source.name,
                adapter=self.name,
            )
            p.seniority = detect(p.title, tags)
            out.append(p)
            current_agency = ""
        return out


def _parse_untalent_text_blocks(active_text: str, today: date) -> dict[str, dict]:
    """Extract agency, location, tags, and deadline per UNTalent job title."""
    lines = [ln.strip() for ln in active_text.splitlines() if ln.strip()]
    out: dict[str, dict] = {}
    for idx, ln in enumerate(lines):
        if ln in {"More info", "Apply now"} and idx >= 2:
            # Walk backward to find the title, deadline, location, and agency
            window = lines[max(0, idx - 10): idx]
            expired = any("deadline passed" in w.lower() for w in window)
            deadline = None
            loc = ""
            agency = ""
            tags: list[str] = []
            title_cand = ""
            for w in window:
                wl = w.lower()
                if wl in {"new", "more info", "apply now", "deadline passed"}:
                    continue
                m_d = _UNTALENT_DAYS_LEFT_RE.search(w)
                if m_d:
                    deadline = today + timedelta(days=int(m_d.group(1)))
                    continue
                if _UNTALENT_HOURS_LEFT_RE.search(w):
                    deadline = today
                    continue
                if " - " in w and any(
                    org in w for org in ("UN", "WHO", "FAO", "WFP", "ILO", "IOM", "OECD", "CERN", "OSCE", "IUCN", "World", "International", "European")
                ) and len(w) <= 90 and not title_cand:
                    agency = w
                    continue
                if "(" in w and w.endswith(")") and len(w) <= 60 and title_cand:
                    loc = re.sub(r"\(\s*", "(", w)
                    continue
                if wl == "home-based" and title_cand:
                    loc = "Home-based, Remote"
                    continue
                if not title_cand and len(w) >= 8 and not wl.startswith(("every open", "get weekly", "any country")):
                    title_cand = _clean_title(w)
                elif title_cand and len(w) <= 80:
                    tags.append(w)
            if title_cand:
                out.setdefault(fold(title_cand), {
                    "expired": expired,
                    "deadline": deadline,
                    "location": loc,
                    "agency": agency,
                    "tags": " · ".join(tags),
                })
    return out


class EuCareersHtmlAdapter:
    """EU Careers (EPSO) HTML open-vacancies board (eu-careers.europa.eu/jobs_en)."""

    name = "eu-careers"
    base = ""

    def match(self, page: H.Page) -> bool:
        return "eu-careers.europa.eu" in (self.base or "").lower() and any(
            "/jobs/" in (a.href or "") and "jobs_en" not in (a.href or "")
            for a in page.anchors
        )

    def parse(self, page: H.Page, ctx: Context) -> list[Posting]:
        out: list[Posting] = []
        seen: set[str] = set()
        for a in page.anchors:
            href = (a.href or "").strip()
            if "/jobs/" not in href or href.endswith(("/jobs", "/jobs_en")):
                continue
            full = up.urljoin(ctx.base_url, href)
            if full in seen or is_non_posting_url(full, ctx.base_url):
                continue
            title = _clean_title(a.text or "")
            if not title or len(title) < 5 or is_header_or_hub_title(title, ctx.source.name):
                continue
            seen.add(full)
            p = Posting(
                url=full,
                title=title,
                raw_title=a.text or "",
                employer=ctx.source.name,
                country=ctx.source.country or "EU",
                language="en",
                source_id=ctx.source.id,
                source_name=ctx.source.name,
                adapter=self.name,
            )
            p.seniority = detect(p.title)
            out.append(p)
        return out


class EeasAdapter:
    """European External Action Service vacancies filter page (skipping 'Expired')."""

    name = "eeas"
    base = ""

    def match(self, page: H.Page) -> bool:
        return "eeas.europa.eu" in (self.base or "").lower() and any(
            "/eeas/" in (a.href or "") and "vacanc" in (a.href or "").lower()
            for a in page.anchors
        )

    def parse(self, page: H.Page, ctx: Context) -> list[Posting]:
        lines = [ln.strip() for ln in (page.text or "").splitlines() if ln.strip()]
        expired_titles: set[str] = set()
        for i, ln in enumerate(lines):
            if ln.lower() == "expired" and i >= 1:
                for prev in lines[max(0, i - 6): i]:
                    if len(prev) >= 8:
                        expired_titles.add(fold(_clean_title(prev)))
        out: list[Posting] = []
        seen: set[str] = set()
        for a in page.anchors:
            href = (a.href or "").strip()
            if "/eeas/" not in href or "vacanc" not in href.lower():
                continue
            full = up.urljoin(ctx.base_url, href)
            if full in seen:
                continue
            title = _clean_title(a.text or "")
            if not title or fold(title) in expired_titles:
                continue
            seen.add(full)
            p = Posting(
                url=full,
                title=title,
                raw_title=a.text or "",
                employer="European External Action Service (EEAS)",
                country=_country_code(title) or "BE",
                location="Brussels",
                language="en",
                source_id=ctx.source.id,
                source_name=ctx.source.name,
                adapter=self.name,
            )
            p.seniority = detect(p.title)
            out.append(p)
        return out


class UnfcccAdapter:
    """UNFCCC Secretariat recruitment page (Bonn, Germany).

    UNFCCC publishes vacancy announcements as PDF links in structured HTML
    tables alongside Grade and Closing Date. Only rows whose closing date is
    today or in the future are active (rows in 'Screening' have past deadlines).
    """

    name = "unfccc"
    base = ""

    def match(self, page: H.Page) -> bool:
        return "unfccc.int" in (self.base or "").lower() and "recruitment" in (self.base or "").lower()

    def parse(self, page: H.Page, ctx: Context) -> list[Posting]:
        text = page.text or ""
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        out: list[Posting] = []
        seen: set[str] = set()

        for a in page.anchors:
            href = (a.href or "").strip()
            raw_t = (a.text or "").strip()
            if not href or not raw_t or len(raw_t) < 8:
                continue
            if "va_" not in href.lower() and "/resource/" not in href.lower():
                continue
            full = up.urljoin(ctx.base_url, href)
            if full in seen:
                continue
            # Locate the row lines following this anchor text to inspect Grade & Closing Date
            grade = ""
            closing: Optional[date] = None
            for idx, ln in enumerate(lines):
                if raw_t[:30].lower() in ln.lower():
                    snippet = " | ".join(lines[idx: idx + 5])
                    m_g = re.search(r"\b(Intern|P-[1-5]|D-[12]|G-[1-7]|NO-[A-D])\b", snippet, re.I)
                    if m_g:
                        grade = m_g.group(1)
                    for cand_ln in lines[idx + 1: idx + 5]:
                        dt = parse_date(cand_ln, ctx.today)
                        if dt:
                            closing = dt
                            break
                    break
            if closing is not None and closing < ctx.today:
                continue
            seen.add(full)
            title = _clean_title(f"{raw_t} ({grade})" if grade and grade.lower() not in raw_t.lower() else raw_t)
            desc = (
                f"UNFCCC Vacancy Announcement: {title}. "
                f"Grade: {grade or 'see notice'}. Duty station: Bonn, Germany. "
                f"Official United Nations Framework Convention on Climate Change secretariat role."
            )
            p = Posting(
                url=full,
                title=title,
                raw_title=raw_t,
                employer="UNFCCC (UN Climate Change Secretariat)",
                country="DE",
                location="Bonn, Germany",
                language="en",
                deadline=closing,
                description=desc,
                source_id=ctx.source.id,
                source_name=ctx.source.name,
                adapter=self.name,
                verified=True,
            )
            p.seniority = detect(p.title, desc)
            out.append(p)
        return out


# --------------------------------------------------------------------------- #
# RSS / XML Job Feeds (EU Careers Official RSS, UN Careers Inspira RSS, Generic)
# --------------------------------------------------------------------------- #

_HTML_TAG_STRIP = re.compile(r"<[^>]+>")
_EU_GRADE_CAT_RE = re.compile(r"^(?:AD\s*\d+|AST(?:/SC)?\s*\d+|FG\s*(?:I|II|III|IV))$", re.I)
_EU_CONTRACT_CATS = {
    "temporary agents", "contract staff", "permanent officials", "traineeships",
    "seconded national experts", "interim staff", "local agents",
}
_EU_DOMAIN_HINTS = {
    "climate", "energy", "environment", "science and research", "economics",
    "european policy", "statistics", "information technology", "communication",
    "law", "finance", "administration", "human resources", "external relations",
    "health and food safety", "transport", "agriculture",
}


def _strip_html(fragment: str) -> str:
    if not fragment:
        return ""
    txt = _std_html.unescape(fragment)
    txt = re.sub(r"(?i)<br\s*/?>|</p>|</li>|</div>", "\n", txt)
    txt = _HTML_TAG_STRIP.sub(" ", txt)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in txt.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def _parse_rss_pubdate(raw: str, today: date) -> Optional[date]:
    if not raw:
        return None
    try:
        return parsedate_to_datetime(raw.strip()).date()
    except Exception:                                          # noqa: BLE001
        return parse_date(raw, today)


def _extract_rss_postings(xml_text: str, ctx: Context) -> Optional[tuple[list[Posting], str]]:
    """Parse RSS 2.0 / Atom feeds (EU Careers, UN Careers Inspira, generic RSS)."""
    head = (xml_text or "").lstrip()[:600].lower()
    if not (head.startswith("<?xml") or head.startswith("<rss") or head.startswith("<feed")):
        return None
    if "<rss" not in head and "<feed" not in head and "<channel" not in head:
        return None

    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return [], "rss-error"

    base_low = (ctx.base_url or "").lower()
    is_eu_careers = "eu-careers.europa.eu" in base_low or "eu-careers.europa.eu" in head
    is_un_careers = "careers.un.org" in base_low or "careers.un.org" in head

    items = [
        el for el in root.iter()
        if el.tag.rsplit("}", 1)[-1].lower() in {"item", "entry"}
    ]
    out: list[Posting] = []
    seen: set[str] = set()

    for it in items:
        raw_title = ""
        link = ""
        desc_raw = ""
        pub_raw = ""
        categories: list[str] = []

        for ch in it:
            ctag = ch.tag.rsplit("}", 1)[-1].lower()
            val = (ch.text or "").strip()
            if ctag == "title" and val:
                raw_title = val
            elif ctag == "link":
                link = val or (ch.attrib.get("href") or "").strip()
            elif ctag in {"description", "summary", "content"} and val:
                desc_raw = val
            elif ctag in {"pubdate", "published", "updated"} and val:
                pub_raw = val
            elif ctag == "category" and val:
                categories.append(val)

        if not link or not raw_title or link in seen:
            continue
        seen.add(link)
        plain_desc = _strip_html(desc_raw)
        posted = _parse_rss_pubdate(pub_raw, ctx.today)

        if is_un_careers:
            p = _build_un_rss_posting(raw_title, link, plain_desc, posted, ctx)
            if p is not None:
                out.append(p)
        elif is_eu_careers:
            p = _build_eu_rss_posting(raw_title, link, plain_desc, categories, posted, ctx)
            if p is not None:
                out.append(p)
        else:
            title = _clean_title(raw_title, ctx.source.name)
            if not title or is_header_or_hub_title(title, ctx.source.name):
                continue
            p = Posting(
                url=link,
                title=title,
                raw_title=raw_title,
                employer=ctx.source.name,
                country=ctx.source.country,
                language=detect_language(plain_desc, fallback=ctx.language or "en"),
                posted=posted,
                description=plain_desc[:6000],
                source_id=ctx.source.id,
                source_name=ctx.source.name,
                adapter="rss",
                verified=len(plain_desc) >= 200,
            )
            p.seniority = detect(p.title, p.description)
            out.append(p)

    adapter_name = (
        "un-careers-rss" if is_un_careers else ("eu-careers-rss" if is_eu_careers else "rss")
    )
    return out, adapter_name


def _build_eu_rss_posting(
    raw_title: str,
    link: str,
    plain_desc: str,
    categories: list[str],
    posted: Optional[date],
    ctx: Context,
) -> Optional[Posting]:
    institution = ""
    grades: list[str] = []
    contracts: list[str] = []
    locations: list[str] = []
    domains: list[str] = []

    for cat in categories:
        c_clean = cat.strip()
        c_low = c_clean.lower()
        if not c_clean:
            continue
        if _EU_GRADE_CAT_RE.match(c_clean):
            grades.append(c_clean)
        elif c_low in _EU_CONTRACT_CATS:
            contracts.append(c_clean)
        elif c_low in _EU_DOMAIN_HINTS:
            domains.append(c_clean)
        elif _country_code(c_clean) and len(c_clean) <= 35 and "european" not in c_low and "agency" not in c_low and "authority" not in c_low and "court" not in c_low and "bank" not in c_low and "centre" not in c_low and "office" not in c_low:
            locations.append(c_clean)
        elif not institution and (
            any(k in c_low for k in (
                "european", "commission", "parliament", "council", "court",
                "agency", "authority", "committee", "ombudsman", "supervisor",
                "joint undertaking", "centre", "center", "office", "acer",
                "cinea", "efsa", "ema", "echa", "eea", "eeas", "frontex", "europol",
            ))
        ):
            institution = c_clean
        else:
            domains.append(c_clean)

    employer = institution or "European Union Institutions"
    title = _clean_title(raw_title, employer)
    if not title or is_header_or_hub_title(title, employer):
        return None
    if grades and not any(g.lower() in title.lower() for g in grades):
        title = f"{title} ({', '.join(grades[:2])})"

    loc_str = ", ".join(locations[:2])
    cc = _country_code(loc_str) or "EU"
    deadline = parse_deadline(plain_desc, ctx.today)
    if deadline and deadline < ctx.today:
        return None

    meta_lines = [
        f"Institution/Agency: {employer}",
        f"Location: {loc_str}" if loc_str else "",
        f"Grade: {', '.join(grades)}" if grades else "",
        f"Contract: {', '.join(contracts)}" if contracts else "",
        f"Domain: {', '.join(domains)}" if domains else "",
    ]
    header = " · ".join(m for m in meta_lines if m)
    full_desc = f"{header}\n\n{plain_desc}".strip()

    p = Posting(
        url=link,
        title=title,
        raw_title=raw_title,
        employer=employer,
        country=cc,
        location=loc_str or "EU",
        language=detect_language(plain_desc, fallback="en"),
        posted=posted,
        deadline=deadline,
        description=full_desc[:8000],
        source_id=ctx.source.id,
        source_name=ctx.source.name,
        adapter="eu-careers-rss",
        verified=len(full_desc) >= 120,
    )
    p.seniority = detect(p.title, p.description)
    return p


def _build_un_rss_posting(
    raw_title: str,
    link: str,
    plain_desc: str,
    posted: Optional[date],
    ctx: Context,
) -> Optional[Posting]:
    fields: dict[str, str] = {}
    for ln in plain_desc.splitlines():
        if ":" in ln:
            k, _, v = ln.partition(":")
            fields[k.strip().lower()] = v.strip()

    dept = fields.get("department/office") or fields.get("department") or "United Nations Secretariat"
    job_family = fields.get("job family", "")
    duty_station = fields.get("duty station", "")
    posted_field = parse_date(fields.get("posted date", ""), ctx.today) or posted
    deadline = parse_date(fields.get("deadline", ""), ctx.today)
    if deadline and deadline < ctx.today:
        return None

    employer = _titlecase(dept.lower()) if dept.isupper() else dept
    loc = _titlecase(duty_station.lower()) if duty_station.isupper() else duty_station
    cc = _country_code(duty_station) or "GLOBAL"

    title = _clean_title(raw_title, employer)
    if not title or is_header_or_hub_title(title, employer):
        return None

    desc = (
        f"United Nations Job Opening — {title}\n"
        f"Department/Office: {employer}\n"
        f"Job Family: {job_family}\n"
        f"Duty Station: {loc or 'Multiple / Unspecified'}\n"
        f"Application Deadline: {deadline.isoformat() if deadline else 'See Inspira notice'}\n"
        f"{plain_desc}"
    ).strip()

    p = Posting(
        url=link,
        title=title,
        raw_title=raw_title,
        employer=employer,
        country=cc,
        location=loc,
        language="en",
        posted=posted_field,
        deadline=deadline,
        description=desc[:8000],
        source_id=ctx.source.id,
        source_name=ctx.source.name,
        adapter="un-careers-rss",
        # Inspira detail pages (/jobSearchDescription/<id>) are Angular SPAs;
        # the official UN RSS feed is the authoritative structured record.
        verified=True,
    )
    p.seniority = detect(p.title, p.description)
    return p


class SinglePostingAdapter:
    """A direct posting URL or SME careers page advertising one concrete role.

    Uses ``evaluate_job_page`` PLUS strict URL/category/role-title invariants so
    job boards, corporate splash hubs ("Luminus.be", "Toptalent bij De Lijn",
    "Rethink your future"), FAQ/why-join pages, and empty boards ("Geen vacatures
    gevonden") are never mistaken for single postings.
    """

    name = "single"

    def __init__(
        self,
        employer: str = "",
        base_url: str = "",
        source_category: str = "",
    ) -> None:
        self.employer = employer
        self.base_url = base_url
        self.source_category = source_category

    def match(self, page: H.Page) -> bool:
        if self.source_category in {"job_board", "pes", "aggregator", "remote"}:
            return False
        if self.base_url:
            path = up.urlsplit(self.base_url).path or "/"
            if _NON_POSTING_PATH.search(path):
                return False
        verdict = evaluate_job_page(
            page, base_url=self.base_url, employer=self.employer
        )
        if not verdict.is_job:
            return False
        if verdict.used_jsonld:
            return True
        # Without schema.org/JobPosting, a generic hub URL (/, /careers, /jobs,
        # /vacatures, /werken-bij-*) may ONLY be treated as a single vacancy if
        # the resolved heading contains an explicit role noun AND concrete role
        # or profile requirements.
        is_detail_url = bool(self.base_url and _URL_JOB_DETAIL.search(self.base_url))
        if not is_detail_url:
            if not has_role_word(verdict.title):
                return False
            cats = set(verdict.matched_categories)
            if len(cats) < 2 or not (cats & {"role_mission", "profile_requirements"}):
                return False
        return True

    def parse(self, page: H.Page, ctx: Context) -> list[Posting]:
        self.employer = ctx.source.name
        self.base_url = ctx.base_url
        self.source_category = ctx.source.category
        if not self.match(page):
            return []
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


ADAPTERS = [
    JsonLdAdapter(),
    EuroBrusselsAdapter(),
    UnTalentAdapter(),
    EuCareersHtmlAdapter(),
    EeasAdapter(),
    UnfcccAdapter(),
    LinkListAdapter(),
    SinglePostingAdapter(),
]


def pick_adapter(
    page: H.Page,
    base_url: str,
    employer: str = "",
    source_category: str = "",
):
    LinkListAdapter.base = base_url      # set before match() is called
    LinkListAdapter.employer = employer
    LinkListAdapter.source_category = source_category
    UnTalentAdapter.base = base_url
    EuCareersHtmlAdapter.base = base_url
    EeasAdapter.base = base_url
    UnfcccAdapter.base = base_url
    for adapter in ADAPTERS:
        if isinstance(adapter, SinglePostingAdapter):
            adapter.employer = employer
            adapter.base_url = base_url
            adapter.source_category = source_category
        try:
            if adapter.match(page):
                return adapter
        except Exception:                                      # noqa: BLE001
            continue
    return None


_COUNTRY_CODES = {
    # Target 6 geographies + major cities
    "belgium": "BE", "belgique": "BE", "belgie": "BE", "belgien": "BE", "be": "BE",
    "brussels": "BE", "bruxelles": "BE", "brussel": "BE", "antwerp": "BE",
    "antwerpen": "BE", "anvers": "BE", "ghent": "BE", "gent": "BE", "gand": "BE",
    "leuven": "BE", "louvain": "BE", "louvain la neuve": "BE", "liege": "BE",
    "luik": "BE", "charleroi": "BE", "namur": "BE", "namen": "BE", "mechelen": "BE",
    "malines": "BE", "bruges": "BE", "brugge": "BE", "zeebrugge": "BE",
    "hasselt": "BE", "kortrijk": "BE", "geel": "BE", "mol": "BE", "zaventem": "BE",
    "dieachelen": "BE", "wavre": "BE", "nivelles": "BE", "mons": "BE", "ostend": "BE",
    "oostende": "BE", "genk": "BE", "aalst": "BE", "sint niklaas": "BE",
    "luxembourg": "LU", "luxemburg": "LU", "lu": "LU", "esch sur alzette": "LU",
    "switzerland": "CH", "suisse": "CH", "schweiz": "CH", "svizzera": "CH", "ch": "CH",
    "geneva": "CH", "geneve": "CH", "genf": "CH", "zurich": "CH", "bern": "CH",
    "berne": "CH", "basel": "CH", "lausanne": "CH", "glarus": "CH", "nyon": "CH",
    "australia": "AU", "au": "AU", "sydney": "AU", "melbourne": "AU",
    "brisbane": "AU", "perth": "AU", "canberra": "AU", "adelaide": "AU",
    "new zealand": "NZ", "nz": "NZ", "auckland": "NZ", "wellington": "NZ",
    "christchurch": "NZ",
    "united arab emirates": "AE", "uae": "AE", "vereinigte arabische emirate": "AE",
    "ae": "AE", "dubai": "AE", "abu dhabi": "AE", "sharjah": "AE",
    # Other European & UN/EU agency host countries/cities (prevents false BE inheritance)
    "france": "FR", "fr": "FR", "paris": "FR", "strasbourg": "FR", "lyon": "FR",
    "lille": "FR", "marseille": "FR", "angers": "FR",
    "netherlands": "NL", "the netherlands": "NL", "nederland": "NL", "nl": "NL",
    "amsterdam": "NL", "rotterdam": "NL", "the hague": "NL", "den haag": "NL",
    "utrecht": "NL", "delft": "NL", "eindhoven": "NL", "petten": "NL",
    "germany": "DE", "deutschland": "DE", "de": "DE", "berlin": "DE", "bonn": "DE",
    "frankfurt": "DE", "frankfurt am main": "DE", "munich": "DE", "munchen": "DE",
    "hamburg": "DE", "cologne": "DE", "koln": "DE", "darmstadt": "DE",
    "denmark": "DK", "dk": "DK", "copenhagen": "DK", "kobenhavn": "DK",
    "austria": "AT", "osterreich": "AT", "at": "AT", "vienna": "AT", "wien": "AT",
    "italy": "IT", "italia": "IT", "it": "IT", "rome": "IT", "roma": "IT",
    "milan": "IT", "milano": "IT", "parma": "IT", "ispra": "IT", "turin": "IT", "torino": "IT",
    "spain": "ES", "espana": "ES", "es": "ES", "madrid": "ES", "barcelona": "ES",
    "alicante": "ES", "seville": "ES", "sevilla": "ES", "bilbao": "ES", "vigo": "ES",
    "portugal": "PT", "pt": "PT", "lisbon": "PT", "lisboa": "PT", "porto": "PT",
    "ireland": "IE", "ie": "IE", "dublin": "IE",
    "sweden": "SE", "se": "SE", "stockholm": "SE",
    "finland": "FI", "fi": "FI", "helsinki": "FI",
    "norway": "NO", "no": "NO", "oslo": "NO",
    "poland": "PL", "pl": "PL", "warsaw": "PL", "warszawa": "PL",
    "czechia": "CZ", "czech republic": "CZ", "cz": "CZ", "prague": "CZ", "praha": "CZ",
    "hungary": "HU", "hu": "HU", "budapest": "HU",
    "greece": "GR", "gr": "GR", "athens": "GR", "thessaloniki": "GR", "heraklion": "GR",
    "romania": "RO", "ro": "RO", "bucharest": "RO", "bucuresti": "RO",
    "bulgaria": "BG", "bg": "BG", "sofia": "BG",
    "croatia": "HR", "hr": "HR", "zagreb": "HR",
    "slovenia": "SI", "si": "SI", "ljubljana": "SI",
    "slovakia": "SK", "sk": "SK", "bratislava": "SK",
    "lithuania": "LT", "lt": "LT", "vilnius": "LT",
    "latvia": "LV", "lv": "LV", "riga": "LV",
    "estonia": "EE", "ee": "EE", "tallinn": "EE",
    "malta": "MT", "mt": "MT", "valletta": "MT",
    "cyprus": "CY", "cy": "CY", "nicosia": "CY",
    "united kingdom": "GB", "uk": "GB", "gb": "GB", "england": "GB", "scotland": "GB",
    "london": "GB", "edinburgh": "GB", "cambridge": "GB", "oxford": "GB",
    # Major Americas / Africa / Asia UN & corporate hubs
    "united states": "US", "united states of america": "US", "usa": "US", "us": "US",
    "new york": "US", "washington": "US", "washington dc": "US", "arlington": "US",
    "boston": "US", "san francisco": "US", "chicago": "US", "atlanta": "US",
    "canada": "CA", "ca": "CA", "montreal": "CA", "ottawa": "CA", "toronto": "CA", "vancouver": "CA",
    "brazil": "BR", "br": "BR", "brasilia": "BR", "sao paulo": "BR", "rio de janeiro": "BR",
    "mexico": "MX", "mx": "MX", "mexico city": "MX", "ciudad de mexico": "MX",
    "panama": "PA", "panama city": "PA", "chile": "CL", "santiago": "CL",
    "colombia": "CO", "bogota": "CO", "peru": "PE", "lima": "PE", "argentina": "AR",
    "kenya": "KE", "nairobi": "KE", "ethiopia": "ET", "addis ababa": "ET",
    "senegal": "SN", "dakar": "SN", "south africa": "ZA", "johannesburg": "ZA", "pretoria": "ZA",
    "egypt": "EG", "cairo": "EG", "morocco": "MA", "rabat": "MA", "casablanca": "MA",
    "rwanda": "RW", "kigali": "RW", "uganda": "UG", "kampala": "UG", "nigeria": "NG",
    "jordan": "JO", "amman": "JO", "lebanon": "LB", "beirut": "LB",
    "turkiye": "TR", "turkey": "TR", "istanbul": "TR", "ankara": "TR",
    "india": "IN", "new delhi": "IN", "mumbai": "IN", "bengaluru": "IN", "bangalore": "IN",
    "thailand": "TH", "bangkok": "TH", "singapore": "SG", "philippines": "PH", "manila": "PH",
    "indonesia": "ID", "jakarta": "ID", "vietnam": "VN", "hanoi": "VN",
    "china": "CN", "beijing": "CN", "shanghai": "CN", "hong kong": "HK",
    "japan": "JP", "tokyo": "JP", "south korea": "KR", "seoul": "KR", "incheon": "KR",
    # Remote / Home-based
    "home based": "GLOBAL", "remote": "GLOBAL", "worldwide": "GLOBAL", "anywhere": "GLOBAL",
}

# Longer multi-word geographic keys first so "united states" matches before "us"
_SORTED_GEO_KEYS = [
    k for k in sorted(_COUNTRY_CODES.keys(), key=lambda x: -len(x))
    if len(k) >= 3
]


def _country_code(location: str) -> str:
    if not location:
        return ""
    # 1. Check parenthetical country first: "Brussels (Belgium)" -> "belgium"
    m_paren = re.search(r"\(([^()]{2,40})\)\s*$", location.strip())
    if m_paren:
        pf = fold(m_paren.group(1)).strip()
        if pf in _COUNTRY_CODES:
            return _COUNTRY_CODES[pf]
    # 2. Check comma/slash/pipe-separated segments from right to left
    parts = [fold(seg).strip() for seg in re.split(r"[,/|·•-]+", location) if seg.strip()]
    for seg in reversed(parts):
        if seg in _COUNTRY_CODES:
            return _COUNTRY_CODES[seg]
    # 3. Word-bounded scan of 3+ char country/city names
    padded = f" {fold(location)} "
    for key in _SORTED_GEO_KEYS:
        if f" {key} " in padded:
            return _COUNTRY_CODES[key]
    return ""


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


# --------------------------------------------------------------------------- #
# LinkedIn /jobs/search results
# --------------------------------------------------------------------------- #
# LinkedIn is the one source that needs a session (auth.py) and the one whose
# result cards cannot be read through the generic Page reader: the card
# markup lives in class names, and the "full link" that covers each card is
# an empty overlay, so H.parse never even records those anchors. The cards
# are parsed from the raw HTML here, before the generic chain — the same
# idea as the RSS branch in extract_postings. Detail pages are NOT handled
# here: LinkedIn embeds schema.org JobPosting on /jobs/view/, and the normal
# chain (jsonld first, then the detail verifier) owns those.

def _linkedin_search_url(url: str) -> bool:
    """True for a LinkedIn job *search* page, never for /jobs/view/."""
    try:
        parts = up.urlsplit(url or "")
    except ValueError:
        return False
    if "linkedin." not in (parts.netloc or "").lower():
        return False
    path = (parts.path or "").rstrip("/")
    return path == "/jobs" or path.startswith("/jobs/search")


def _linkedin_job_url(href: str) -> str:
    """Canonical detail URL: drop refId/trackingId so dedupe sees one job."""
    url = up.urljoin("https://www.linkedin.com", href)
    parts = up.urlsplit(url)
    return up.urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


_VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input",
              "link", "meta", "param", "source", "track", "wbr",
              # svg internals that show up inside cards
              "path", "circle", "rect", "use", "stop"}


class _LinkedInCards(HTMLParser):
    """Job cards on a LinkedIn /jobs/search results page.

    Recognised structure (stable for years, redesigns keep the classes)::

        <li class="jobs-search-results__list-item"
            data-entity-urn="urn:li:jobPosting:40123...">
          <a class="base-card__full-link"
             href="https://www.linkedin.com/jobs/view/slug-40123/?refId=…">…</a>
          <img alt="Employer">
          <h3 class="base-search-card__title">Title</h3>
          <h4 class="base-search-card__subtitle"><a>Employer</a></h4>
          <span class="job-search-card__location">Brussels, Belgium</span>
          <time class="job-search-card__listdate"
                datetime="2026-11-28">2 days ago</time>

    One field is captured at a time with a depth counter, because the
    company name sits inside a nested anchor and the location can hold
    nested spans. ``img alt`` is kept separately as the employer of last
    resort (LinkedIn puts the company name there).
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.cards: list[dict] = []
        self._card: dict | None = None
        self._field: str | None = None    # title | employer | location | posted | link_text
        self._field_tag = ""
        self._depth = 0
        self._buf: list[str] = []

    # ------------------------------------------------------------- capture
    def _start_field(self, field: str, tag: str) -> None:
        if self._field is not None:
            return
        self._field, self._field_tag = field, tag
        self._depth, self._buf = 0, []

    def _flush_field(self) -> None:
        card, field, buf = self._card, self._field, self._buf
        text = re.sub(r"\s+", " ", "".join(buf)).strip()
        self._field, self._field_tag, self._depth, self._buf = None, "", 0, []
        if card is None or not text:
            return
        if field == "link_text":
            if not card["title"]:          # the overlay's sr-only label
                card["title"] = text
        elif field == "posted":
            if not card["posted"]:         # a datetime attr already wins
                card["posted"] = text
        elif field in card:
            card[field] = text             # class-based values win

    def _new_card(self) -> None:
        self._close_card()
        self._card = {"url": "", "title": "", "employer": "", "img_alt": "",
                      "location": "", "posted": ""}

    def _close_card(self) -> None:
        self._flush_field()
        card = self._card
        if card is not None:
            if not card["employer"]:
                card["employer"] = card["img_alt"]
            if card["url"] or card["title"]:
                self.cards.append(card)
        self._card = None

    # --------------------------------------------------------------- tags
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = " " + (a.get("class") or "") + " "
        href = a.get("href") or ""

        if tag in _VOID_TAGS:
            if tag == "img" and self._card is not None:
                alt = (a.get("alt") or "").strip()
                if alt and not self._card["img_alt"]:
                    self._card["img_alt"] = alt
            return

        if self._field is not None:
            self._depth += 1

        urn = a.get("data-entity-urn") or ""
        if urn.startswith("urn:li:jobPosting:") or \
                "jobs-search-results__list-item" in cls:
            self._new_card()

        if tag == "a" and "/jobs/view/" in href:
            if self._card is None:
                self._new_card()
            if not self._card["url"]:
                self._card["url"] = _linkedin_job_url(href)
            self._start_field("link_text", tag)
            return

        if self._field is None and self._card is not None:
            if "base-search-card__title" in cls:
                self._start_field("title", tag)
            elif "base-search-card__subtitle" in cls:
                self._start_field("employer", tag)
            elif "job-search-card__location" in cls:
                self._start_field("location", tag)
            elif "job-search-card__listdate" in cls:
                dt = (a.get("datetime") or "").strip()
                if dt and not self._card["posted"]:
                    self._card["posted"] = dt
                self._start_field("posted", tag)

    def handle_endtag(self, tag):
        if tag in _VOID_TAGS or self._field is None:
            return
        if self._depth == 0:
            if tag == self._field_tag:
                self._flush_field()
        else:
            self._depth -= 1

    def handle_data(self, data):
        if self._field is not None:
            self._buf.append(data)

    def result(self) -> list[dict]:
        self._close_card()
        return self.cards


# href first, then whatever attributes follow, then the anchor body
_VIEW_ANCHOR = re.compile(
    r'<a\b[^>]*?href="([^"]*/jobs/view/[^"]+)"([^>]*)>(.*?)</a>',
    re.IGNORECASE | re.DOTALL)


def _linkedin_cards_from_anchors(html_text: str) -> list[dict]:
    """Fallback when the card classes are gone but the anchors remain."""
    out: list[dict] = []
    for m in _VIEW_ANCHOR.finditer(html_text or ""):
        href, after, inner = m.group(1), m.group(2), m.group(3)
        text = H.strip_tags(inner)
        if not text:
            al = re.search(r'aria-label="([^"]+)"', after)
            text = al.group(1) if al else ""
        if not text:
            continue
        out.append({"url": _linkedin_job_url(href), "title": text,
                    "employer": "", "img_alt": "", "location": "",
                    "posted": ""})
    return out


def _postings_from_cards(cards: list[dict], ctx: Context) -> list[Posting]:
    out: list[Posting] = []
    seen: set[str] = set()
    for card in cards:
        url = card.get("url") or ""
        if not url or url in seen:
            continue
        seen.add(url)
        title = _clean_title(card.get("title", ""))
        if not title or is_header_or_hub_title(title, ""):
            continue
        town = card.get("location", "")
        employer = card.get("employer") or ctx.source.name
        p = Posting(
            url=url,
            title=title,
            raw_title=card.get("title", ""),
            employer=employer,
            country=_country_code(town) or ctx.source.country,
            location=town,
            language="",
            posted=parse_date(card.get("posted", ""), ctx.today),
            source_id=ctx.source.id,
            source_name=ctx.source.name,
            adapter="linkedin",
        )
        p.seniority = detect(p.title)
        out.append(p)
    return out


def _linkedin_search_postings(html_text: str, ctx: Context) -> list[Posting]:
    """Cards from a LinkedIn search page, as Posting objects."""
    parser = _LinkedInCards()
    try:
        parser.feed(html_text)
        parser.close()
        cards = parser.result()
    except Exception:                                          # noqa: BLE001
        cards = []
    out = _postings_from_cards(cards, ctx)
    if not out:
        # Classes gone (redesign) or titles only in aria-labels: fall back to
        # the raw anchors. An empty result here means "let the generic chain
        # try", not "no jobs on this page".
        out = _postings_from_cards(_linkedin_cards_from_anchors(html_text), ctx)
    return out


def extract_postings(html_text: str, ctx: Context) -> tuple[list[Posting], str]:
    """(postings, adapter_name). Never raises; a bad page yields nothing."""
    if not html_text or not html_text.strip():
        return [], "empty"

    # RSS 2.0 / Atom XML feeds (EU Careers RSS, UN Careers RSS, generic RSS)
    rss_res = _extract_rss_postings(html_text, ctx)
    if rss_res is not None:
        rss_posts, rss_name = rss_res
        out_rss = [
            p for p in rss_posts
            if p.title and not is_header_or_hub_title(p.title, p.employer)
        ]
        return out_rss, rss_name

    # Skip running HTML parser / find_careers_url on raw JSON payloads
    stripped = html_text.lstrip()
    if stripped.startswith(("{", "[")):
        return [], "json"

    # LinkedIn /jobs/search results, parsed from the raw markup (see the
    # block above). Only the search page is taken over: /jobs/view/ keeps
    # going through the normal chain, where jsonld wins.
    if _linkedin_search_url(ctx.base_url):
        li_posts = [
            p for p in _linkedin_search_postings(html_text, ctx)
            if p.title and not is_header_or_hub_title(p.title, p.employer)
        ]
        if li_posts:
            return li_posts, "linkedin"

    try:
        page = H.parse(html_text)
    except Exception:                                          # noqa: BLE001
        return [], "error"
    if not page.anchors and not page.text and not page.ld_json:
        return [], "empty"

    adapter = pick_adapter(
        page, ctx.base_url, ctx.source.name, ctx.source.category
    )
    if adapter is None:
        return [], "no-adapter"
    try:
        postings = adapter.parse(page, ctx)
    except Exception:                                          # noqa: BLE001
        return [], f"{adapter.name}-error"

    out = []
    # Keep a generous pool so crawl.py can rank by keyword/seniority relevance
    # BEFORE slicing to C.MAX_POSTINGS_PER_SOURCE.
    for p in postings[: max(C.MAX_POSTINGS_PER_SOURCE * 8, 600)]:
        if not p.title or is_header_or_hub_title(p.title, p.employer):
            continue
        if adapter.name == "single":
            p.deadline = p.deadline or parse_deadline(page.text[:4000], ctx.today)
        if not p.country:
            p.country = ctx.source.country
        out.append(p)
    return out, adapter.name
