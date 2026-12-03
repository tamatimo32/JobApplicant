"""Enterprise ATS fallbacks for client-rendered career portals (stdlib only).

Most career boards render job links directly in HTML or publish schema.org
``JobPosting`` JSON-LD. Two widespread enterprise platforms serve an empty
JavaScript shell on their search pages while exposing clean, unauthenticated
machine endpoints on the same origin:

* **Eightfold AI PCSX** (e.g. ``jobs.arcadis.com/careers?domain=arcadis.com``):
  search results live at ``/api/pcsx/search`` and full job descriptions live at
  ``/api/pcsx/position_details``.
* **SAP SuccessFactors Recruiting Marketing / RMK** (e.g.
  ``jobs.eliagroup.eu/elia/go/...`` when the table is rendered by a JS widget):
  live job URLs are published in ``/sitemal.xml`` and each ``/job/...`` detail
  URL renders full server-side HTML verified by ``evaluate_job_page``.
"""

from __future__ import annotations

import json
import re
import urllib.parse as up
import xml.etree.ElementTree as ET
from datetime import date, datetime, timezone
from typing import Callable, Optional

from . import config as C
from . import html as H
from .content import (
    clean_title,
    detect_language,
    has_role_word,
    is_error_page_url,
    is_header_or_hub_title,
    match_job_signals,
)
from .dates import parse_date
from .fetch import Fetcher
from .model import Posting, Source, fold
from .seniority import detect

_COUNTRY_NAMES = {
    "BE": "Belgium",
    "LU": "Luxembourg",
    "CH": "Switzerland",
    "AU": "Australia",
    "NZ": "New Zealand",
    "AE": "United Arab Emirates",
}

_COUNTRY_MATCH_TOKENS = {
    "BE": ("belgium", "belgique", "belgie", "belgien", "brussels", "bruxelles", "brussel",
           "antwerp", "antwerpen", "gent", "ghent", "leuven", "liege", "mechelen", ", be,", ", be"),
    "LU": ("luxembourg", "luxemburg", ", lu,", ", lu"),
    "CH": ("switzerland", "suisse", "schweiz", "svizzera", "geneva", "geneve", "zurich", ", ch,", ", ch"),
    "AU": ("australia", "sydney", "melbourne", "brisbane", "perth", ", au,", ", au"),
    "NZ": ("new zealand", "auckland", "wellington", ", nz,", ", nz"),
    "AE": ("united arab emirates", "uae", "dubai", "abu dhabi", ", ae,", ", ae"),
}

_ISO2_LOCATION_RE = re.compile(r"^(?:[a-z\s.-]+,\s*)?([a-z]{2})(?:\s*,\s*[a-z0-9 -]+)?$", re.I)
_PCSX_DOMAIN_RE = re.compile(r'"domain"\s*:\s*"([a-z0-9.-]+\.[a-z]{2,})"', re.I)
_RMK_GO_PATH_RE = re.compile(r"^(?:/([a-z0-9_-]+))?/go/[^/?#]+/\d+", re.I)
_RMK_JOB_ID_RE = re.compile(r"/(\d{5,})/?(?:\?|$)")


def _location_matches_country(location: str, country_code: str) -> bool:
    code = (country_code or "").strip().upper()
    if not code or code not in _COUNTRY_MATCH_TOKENS or not location.strip():
        return True
    raw_strip = location.strip()
    if raw_strip.upper() == code:
        return True
    floc = " " + fold(raw_strip) + " "
    raw_low = raw_strip.lower()
    # Reject explicit two-letter ISO code of a different country ("Berlin, DE, 10557" or "DE")
    if re.fullmatch(r"[A-Za-z]{2}", raw_strip) and raw_strip.upper() != code:
        return False
    m_iso = re.search(r"(?:^|,|\()\s*([a-z]{2})\s*(?:,|\)|$)", raw_low)
    if m_iso:
        iso = m_iso.group(1).upper()
        if iso == code:
            return True
        if iso not in {"UK", "EU"}:
            return False
    for tok in _COUNTRY_MATCH_TOKENS[code]:
        if tok.startswith(","):
            if tok in raw_low or raw_low.endswith(tok.rstrip(",")):
                return True
        elif f" {tok} " in floc:
            return True
    for other_code, toks in _COUNTRY_MATCH_TOKENS.items():
        if other_code == code:
            continue
        for tok in toks:
            if not tok.startswith(",") and f" {tok} " in floc:
                return False
    return True


# --------------------------------------------------------------------------- #
# Eightfold AI PCSX
# --------------------------------------------------------------------------- #

def detect_eightfold_pcsx(url: str, body_text: str = "") -> Optional[dict[str, str]]:
    """Return PCSX parameters when *url* / *body_text* is an Eightfold portal."""
    if not url or is_error_page_url(url):
        return None
    sp = up.urlsplit(url)
    host = sp.netloc.lower()
    path = sp.path or "/"
    qs = up.parse_qs(sp.query)

    is_pcsx_api = "/api/pcsx/" in path.lower()
    has_marker = (
        is_pcsx_api
        or "eightfold.ai" in host
        or "pcsxconfig" in (body_text or "").lower()
        or ("domain" in qs and path.rstrip("/").lower().endswith("/careers"))
    )
    if not has_marker:
        return None

    domain = (qs.get("domain") or [""])[0].strip()
    if not domain and body_text:
        m = _PCSX_DOMAIN_RE.search(body_text)
        if m:
            domain = m.group(1).strip()
    if not domain:
        return None

    origin = f"{sp.scheme}://{sp.netloc}"
    return {
        "origin": origin,
        "domain": domain,
        "location": (qs.get("location") or [""])[0].strip(),
        "query": (qs.get("query") or qs.get("q") or [""])[0].strip(),
        "sort_by": (qs.get("sort_by") or ["hot"])[0].strip(),
        "pid": (qs.get("pid") or qs.get("position_id") or [""])[0].strip(),
    }


def _pick_eightfold_location(locations: list[str], country_code: str) -> str:
    if not locations:
        return ""
    cleaned = [re.sub(r"\s+", " ", str(loc)).strip() for loc in locations if loc]
    if not cleaned:
        return ""
    for loc in cleaned:
        if _location_matches_country(loc, country_code):
            return loc
    return cleaned[0]


def _parse_eightfold_date(data: dict, today: date) -> Optional[date]:
    ext = data.get("efcustomTextExternallyPostedDate")
    if isinstance(ext, list) and ext:
        d = parse_date(str(ext[0]), today)
        if d:
            return d
    elif isinstance(ext, str) and ext:
        d = parse_date(ext, today)
        if d:
            return d
    ts = data.get("postedTs")
    if isinstance(ts, (int, float)) and ts > 946684800:
        try:
            d = datetime.fromtimestamp(ts, tz=timezone.utc).date()
            if d <= today:
                return d
        except (OverflowError, OSError, ValueError):
            pass
    return None


def _html_fragment_to_text(fragment: str) -> str:
    if not fragment:
        return ""
    page = H.parse(f"<html><body>{fragment}</body></html>")
    return (page.main_text or page.text or "").strip()


def crawl_eightfold_pcsx(
    pcsx: dict[str, str],
    *,
    source: Source,
    language_hint: str,
    today: date,
    fetcher: Fetcher,
    priority_fn: Callable[[Posting], tuple[int, int]],
    max_details: int = C.MAX_DETAIL_FETCHES_PER_SOURCE,
) -> tuple[list[Posting], int, int]:
    """Fetch & verify postings from an Eightfold PCSX portal.

    Returns ``(verified_postings, rejected_count, requests_made)``.
    """
    origin = pcsx["origin"]
    domain = pcsx["domain"]
    location = pcsx.get("location") or _COUNTRY_NAMES.get((source.country or "").upper(), "")
    query = pcsx.get("query", "")
    sort_by = pcsx.get("sort_by") or "hot"

    requests_made = 0
    raw_positions: list[dict] = []
    seen_ids: set[str] = set()

    for start in range(0, min(C.MAX_POSTINGS_PER_SOURCE, 40), 10):
        params: dict[str, str] = {"domain": domain, "start": str(start)}
        if location:
            params["location"] = location
        if query:
            params["query"] = query
        if sort_by:
            params["sort_by"] = sort_by
        search_url = f"{origin}/api/pcsx/search?{up.urlencode(params)}"
        resp = fetcher.get(search_url)
        if not resp.ok:
            break
        requests_made += 1
        try:
            payload = json.loads(resp.text)
        except ValueError:
            break
        data = payload.get("data") or {}
        positions = data.get("positions") or []
        if not isinstance(positions, list) or not positions:
            break
        for pos in positions:
            if not isinstance(pos, dict):
                continue
            pid = str(pos.get("id") or "").strip()
            if not pid or pid in seen_ids:
                continue
            seen_ids.add(pid)
            raw_positions.append(pos)
        total_count = int(data.get("count") or 0)
        if len(positions) < 10 or (total_count and start + len(positions) >= total_count):
            break

    candidates: list[tuple[Posting, str]] = []
    for pos in raw_positions:
        pid = str(pos.get("id") or "").strip()
        raw_name = str(pos.get("name") or "").strip()
        title = clean_title(raw_name, source.name)
        if not title or is_header_or_hub_title(title, source.name):
            continue
        locs = pos.get("locations") if isinstance(pos.get("locations"), list) else []
        loc = _pick_eightfold_location(locs, source.country)
        if source.country and locs and not any(
            _location_matches_country(str(x), source.country) for x in locs
        ):
            continue
        pos_url = str(pos.get("positionUrl") or f"/careers/job/{pid}").strip()
        detail_url = up.urljoin(origin, pos_url)
        if "domain=" not in detail_url:
            sep = "&" if "?" in detail_url else "?"
            detail_url = f"{detail_url}{sep}domain={up.quote(domain)}"
        p = Posting(
            url=detail_url,
            title=title,
            raw_title=raw_name,
            employer=source.name,
            country=source.country,
            location=loc,
            language=language_hint,
            posted=_parse_eightfold_date(pos, today),
            source_id=source.id,
            source_name=source.name,
            adapter="eightfold",
        )
        p.seniority = detect(p.title)
        candidates.append((p, pid))

    candidates.sort(key=lambda item: priority_fn(item[0]))
    verified: list[Posting] = []
    rejected = 0
    detail_fetches = 0

    for p, pid in candidates:
        if detail_fetches >= max_details:
            rejected += 1
            continue
        detail_fetches += 1
        detail_api = (
            f"{origin}/api/pcsx/position_details?"
            f"{up.urlencode({'position_id': pid, 'domain': domain, 'hl': language_hint or 'en'})}"
        )
        dresp = fetcher.get(detail_api)
        if not dresp.ok:
            rejected += 1
            continue
        requests_made += 1
        try:
            dpayload = json.loads(dresp.text)
        except ValueError:
            rejected += 1
            continue
        ddata = dpayload.get("data") or {}
        desc_html = str(ddata.get("jobDescription") or "")
        desc = _html_fragment_to_text(desc_html)
        if len(desc) < 140:
            rejected += 1
            continue

        by_cat, has_intent = match_job_signals(desc)
        # An Eightfold position_details payload is a structured ATS requisition,
        # but still require recruitment/job signals or a role noun + 200 chars.
        if not (has_intent or by_cat or (has_role_word(p.title) and len(desc) >= 200)):
            rejected += 1
            continue

        dname = clean_title(str(ddata.get("name") or ""), source.name)
        if dname and not is_header_or_hub_title(dname, source.name):
            p.title = dname
        dlocs = ddata.get("standardizedLocations") or ddata.get("locations") or []
        if isinstance(dlocs, list) and dlocs and not p.location:
            p.location = _pick_eightfold_location(dlocs, source.country)
        public_url = str(ddata.get("publicUrl") or "").strip()
        if public_url.startswith("http"):
            p.url = public_url
        p.posted = _parse_eightfold_date(ddata, today) or p.posted
        p.description = desc[:8000]
        p.language = detect_language(desc, fallback=language_hint)
        p.seniority = detect(p.title, p.description)
        verified.append(p)

    return verified, rejected, requests_made


# --------------------------------------------------------------------------- #
# SAP SuccessFactors Recruiting Marketing (RMK) XML feed
# --------------------------------------------------------------------------- #

def is_successfactors_rmk(url: str, body_text: str = "", seed_url: str = "") -> bool:
    """True when *url* / *body_text* is an SAP SuccessFactors RMK career site."""
    if not url:
        return False
    low = (body_text or "").lower()
    if (
        "rmkcdn.successfactors." in low
        or "j2w.search" in low
        or "j2w.core" in low
        or "/talentcommunity/subscribe" in low
        or ("createalert" in low and "locale=" in low)
    ):
        return True
    for candidate in (url, seed_url):
        if not candidate:
            continue
        sp = up.urlsplit(candidate)
        if _RMK_GO_PATH_RE.search(sp.path or ""):
            return True
        if "/content/" in (sp.path or "").lower() and "locale=" in (sp.query or "").lower():
            if sp.netloc.lower().startswith(("jobs.", "careers.", "ema-careers.")):
                return True
    return False


def crawl_rmk_xml_feed(
    listing_url: str,
    *,
    source: Source,
    language_hint: str,
    today: date,
    fetcher: Fetcher,
    priority_fn: Optional[Callable[[Posting], tuple]] = None,
) -> tuple[list[Posting], int]:
    """Read ``/sitemal.xml`` on an RMK career host and return candidate postings.

    Each returned candidate still goes through ``_verify_and_enrich_postings``
    so its server-rendered detail page is verified and its full job description
    is extracted before scoring.
    """
    sp = up.urlsplit(listing_url)
    origin = f"{sp.scheme}://{sp.netloc}"
    m_brand = _RMK_GO_PATH_RE.search(sp.path or "")
    brand_prefix = f"/{m_brand.group(1).lower()}/" if (m_brand and m_brand.group(1)) else ""
    qs = up.parse_qs(sp.query)
    q_filter = fold((qs.get("q") or [""])[0]).strip()

    feed_resp = fetcher.get(f"{origin}/sitemal.xml")
    requests_made = 0
    if not feed_resp.ok or "<job" not in (feed_resp.text or "")[:4000].lower():
        return [], requests_made
    requests_made += 1

    try:
        root = ET.fromstring(feed_resp.text)
    except ET.ParseError:
        return [], requests_made

    by_req_id: dict[str, Posting] = {}
    ordered_keys: list[str] = []

    for job_el in root.iter():
        tag = job_el.tag.rsplit("}", 1)[-1].lower()
        if tag != "job":
            continue
        fields: dict[str, str] = {}
        for child in job_el:
            ctag = child.tag.rsplit("}", 1)[-1].lower()
            fields[ctag] = (child.text or "").strip()

        job_url = fields.get("url", "")
        raw_title = fields.get("title", "")
        loc = fields.get("location", "")
        raw_date = fields.get("date", "")
        company_field = fields.get("company", "")
        if not job_url.startswith("http") or is_error_page_url(job_url):
            continue

        job_path = up.urlsplit(job_url).path.lower()
        if brand_prefix and not job_path.startswith(brand_prefix):
            continue
        if source.country and loc and not _location_matches_country(loc, source.country):
            continue

        title = clean_title(raw_title, source.name)
        if not title or is_header_or_hub_title(title, source.name):
            continue
        ftitle = fold(title)
        if "spontane" in ftitle or "spontaneous" in ftitle:
            continue

        m_id = _RMK_JOB_ID_RE.search(job_url)
        dedup_key = m_id.group(1) if m_id else job_url
        p = Posting(
            url=job_url,
            title=title,
            raw_title=raw_title,
            employer=source.name,
            country=source.country,
            location=loc,
            language=language_hint,
            posted=parse_date(raw_date, today),
            source_id=source.id,
            source_name=source.name,
            adapter="sitemal-xml",
            description=company_field,
        )
        p.seniority = detect(p.title)

        if dedup_key not in by_req_id:
            by_req_id[dedup_key] = p
            ordered_keys.append(dedup_key)
        else:
            existing = by_req_id[dedup_key]
            pref_locale = f"locale={language_hint}" if language_hint else "locale=en"
            if pref_locale in job_url.lower() and pref_locale not in existing.url.lower():
                by_req_id[dedup_key] = p

    all_posts = [by_req_id[k] for k in ordered_keys]
    if q_filter:
        q_matched = [
            p for p in all_posts
            if q_filter in fold(f"{p.title} {p.url} {p.description}")
        ]
        if q_matched:
            all_posts = q_matched
    for p in all_posts:
        p.description = ""
    if priority_fn is not None:
        all_posts.sort(key=priority_fn)
    return all_posts[: C.MAX_POSTINGS_PER_SOURCE], requests_made


# --------------------------------------------------------------------------- #
# XML Vacancy Sitemap (<urlset><url><loc>...</loc></url></urlset>)
# --------------------------------------------------------------------------- #

_SITEMAP_NON_JOB_TAIL = {
    "vacatures", "vacancies", "jobs", "careers", "emplois", "offres-emploi",
    "werken-bij", "join-us", "spontane-sollicitatie", "open-application",
}


def is_xml_vacancy_sitemap(url: str, body_text: str = "") -> bool:
    head = (body_text or "").lstrip()[:600].lower()
    if "<urlset" not in head:
        return False
    sp = up.urlsplit(url or "")
    path_low = (sp.path or "").lower()
    return any(k in path_low for k in ("vacanc", "vacatur", "job", "career", "emploi")) or (
        "/vacatures/" in (body_text or "")[:4000].lower()
        or "/jobs/" in (body_text or "")[:4000].lower()
        or "/vacancies/" in (body_text or "")[:4000].lower()
    )


def crawl_vacancy_sitemap(
    xml_text: str,
    *,
    source: Source,
    language_hint: str,
    today: date,
    priority_fn: Optional[Callable[[Posting], tuple]] = None,
) -> list[Posting]:
    """Extract candidate Posting stubs from an XML <urlset> vacancy sitemap."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []

    out: list[Posting] = []
    seen: set[str] = set()
    for url_el in root.iter():
        if url_el.tag.rsplit("}", 1)[-1].lower() != "url":
            continue
        loc_url = ""
        lastmod = ""
        for child in url_el:
            ctag = child.tag.rsplit("}", 1)[-1].lower()
            if ctag == "loc":
                loc_url = (child.text or "").strip()
            elif ctag == "lastmod":
                lastmod = (child.text or "").strip()
        if not loc_url.startswith("http") or loc_url in seen or is_error_page_url(loc_url):
            continue
        segs = [s for s in up.urlsplit(loc_url).path.split("/") if s]
        if not segs:
            continue
        tail = up.unquote(segs[-1])
        tail = re.sub(r"\.[a-z0-9]{2,5}$", "", tail, flags=re.I)
        if tail.lower() in _SITEMAP_NON_JOB_TAIL or len(tail) < 4:
            continue
        slug_words = [w for w in re.split(r"[-_]+", tail) if w and not w.isdigit()]
        if not slug_words:
            continue
        title = clean_title(" ".join(slug_words).title(), source.name)
        if not title or is_header_or_hub_title(title, source.name):
            continue
        if "spontane" in fold(title) or "spontaneous" in fold(title):
            continue
        seen.add(loc_url)
        p = Posting(
            url=loc_url,
            title=title,
            raw_title=tail,
            employer=source.name,
            country=source.country,
            language=language_hint,
            posted=parse_date(lastmod[:10], today) if lastmod else None,
            source_id=source.id,
            source_name=source.name,
            adapter="vacancy-sitemap",
        )
        p.seniority = detect(p.title)
        out.append(p)

    if priority_fn is not None:
        out.sort(key=priority_fn)
    return out[: C.MAX_POSTINGS_PER_SOURCE]


# --------------------------------------------------------------------------- #
# Public JSON Job Board APIs (Recruitee, Jibe/iCIMS, Greenhouse, Remotive,
# RemoteOK, Workday CXS)
# --------------------------------------------------------------------------- #

_GH_BOARD_PATH_RE = re.compile(r"^/(?:v1/boards/)?([a-z0-9_-]+)(?:/jobs)?/?$", re.I)
_WD_LOCALE_SEG_RE = re.compile(r"^[a-z]{2}(?:-[a-z]{2})?$", re.I)


def _workday_board(url: str) -> Optional[dict[str, str]]:
    """Workday CXS parameters for ``host/{site}`` or ``host/{locale}/{site}``.

    The board's search page is a JavaScript shell for most clients; its job
    list lives at ``/wday/cxs/{tenant}/{site}/jobs`` (POST, tenant = the
    host's first label) and each job at ``/{locale}/{site}/job/...`` answers
    ``application/json`` with the full description. Detail and API paths
    (three segments or more) never match.
    """
    if not url or is_error_page_url(url):
        return None
    sp = up.urlsplit(url)
    host = sp.netloc.lower()
    if not host.endswith(".myworkdayjobs.com"):
        return None
    segs = [s for s in (sp.path or "/").split("/") if s]
    if len(segs) == 1:
        locale, site = "", segs[0]
    elif len(segs) == 2 and _WD_LOCALE_SEG_RE.match(segs[0]):
        locale, site = segs[0], segs[1]
    else:
        return None
    if not site or site.lower() in {"job", "jobs", "search"}:
        return None
    tenant = host.split(".")[0]
    return {"origin": f"{sp.scheme}://{sp.netloc}", "tenant": tenant,
            "locale": locale, "site": site}


def detect_json_job_api(url: str, body_text: str = "") -> Optional[dict[str, str]]:
    """Detect structured JSON job endpoints or pages backed by one."""
    if not url or is_error_page_url(url):
        return None
    sp = up.urlsplit(url)
    host = sp.netloc.lower()
    path = sp.path or "/"
    low_body = (body_text or "").lower()
    origin = f"{sp.scheme}://{sp.netloc}"

    if "remotive.com" in host and "/api/" in path.lower():
        return {"kind": "remotive", "api_url": url}
    if "remoteok.com" in host and path.rstrip("/").lower() == "/api":
        return {"kind": "remoteok", "api_url": url}
    workday = _workday_board(url)
    if workday is not None:
        return {"kind": "workday", **workday}
    if "greenhouse.io" in host:
        m = _GH_BOARD_PATH_RE.match(path)
        if m:
            slug = m.group(1)
            return {
                "kind": "greenhouse",
                "api_url": f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true",
            }
    if path.rstrip("/").lower() == "/api/offers" or "recruitee.com" in host or "recruitee" in low_body[:8000]:
        return {"kind": "recruitee", "api_url": f"{origin}/api/offers/", "origin": origin}
    if path.rstrip("/").lower() == "/api/jobs" or "jibeapply.com" in low_body or '"jibe"' in low_body:
        api_url = url if path.rstrip("/").lower() == "/api/jobs" else f"{origin}/api/jobs?page=1"
        return {"kind": "jibe", "api_url": api_url, "origin": origin}
    return None


def _crawl_workday_api(
    info: dict[str, str],
    *,
    source: Source,
    language_hint: str,
    today: date,
    fetcher: Fetcher,
    priority_fn: Callable[[Posting], tuple],
    country_resolver: Optional[Callable[[str], str]] = None,
    max_details: int,
) -> tuple[list[Posting], int]:
    """Workday CXS: POST the job list, then read each description as JSON."""
    origin = info.get("origin", "")
    locale = info.get("locale", "")
    site = info.get("site", "")
    tenant = info.get("tenant") or origin.split("//", 1)[-1].split(".")[0]
    board = f"{origin}/" + (f"{locale}/{site}" if locale else site)
    # POST /wday/cxs/{tenant}/{site}/jobs — tenant is the host's first label
    # (aliaxis.wd3… → aliaxis); a tenant-less path is Workday's other shape.
    cxs_forms = [f"{origin}/wday/cxs/{tenant}/{site}"]
    if tenant != site:
        cxs_forms.append(f"{origin}/wday/cxs/{site}")
    requests_made = 0

    def _resolve_country(loc_str: str) -> str:
        if country_resolver and loc_str:
            c = country_resolver(loc_str)
            if c:
                return c
        return source.country

    candidates: list[Posting] = []
    offset = 0
    total = 0
    cxs_idx = 0
    while True:
        wresp = fetcher.post(
            f"{cxs_forms[cxs_idx]}/jobs",
            {"appliedFacets": {}, "limit": 20, "offset": offset, "searchText": ""},
        )
        requests_made += 1
        data = None
        if wresp.ok:
            try:
                data = json.loads(wresp.text)
            except ValueError:
                data = None
        if not isinstance(data, dict):
            if cxs_idx < len(cxs_forms) - 1:
                cxs_idx += 1
                continue
            break
        total = int(data.get("total") or 0)
        jobs = data.get("jobPostings") or []
        for j in jobs:
            if not isinstance(j, dict):
                continue
            ext = str(j.get("externalPath") or "").strip().lstrip("/")
            if not ext:
                continue
            job_url = f"{board}/{ext}" if ext.startswith("job/") else f"{board}/job/{ext}"
            raw_title = str(j.get("title") or "").strip()
            title = clean_title(raw_title, source.name)
            if not title or is_header_or_hub_title(title, source.name):
                continue
            loc = str(j.get("locationsText") or "").strip()
            cc = _resolve_country(loc)
            if source.country and source.category == "company" and cc and cc != source.country and loc:
                if not _location_matches_country(loc, source.country):
                    continue
            posted_raw = str(j.get("postedOn") or "").replace("+", " ")
            p = Posting(
                url=job_url,
                title=title,
                raw_title=raw_title,
                employer=source.name,
                country=cc,
                location=loc,
                language="",
                posted=parse_date(posted_raw, today),
                description="",
                source_id=source.id,
                source_name=source.name,
                adapter="workday-api",
                verified=True,
            )
            p.seniority = detect(p.title)
            candidates.append(p)
        offset += len(jobs)
        if not jobs or offset >= total or offset >= C.MAX_POSTINGS_PER_SOURCE:
            break

    # Titles first, descriptions only for the postings most likely to score:
    # one JSON detail request each, capped like every other verifier.
    candidates.sort(key=priority_fn)
    verified: list[Posting] = []
    detail_fetches = 0
    for p in candidates:
        if detail_fetches >= max_details:
            break
        detail_fetches += 1
        dresp = fetcher.get(p.url, accept="application/json")
        if not dresp.ok:
            continue
        requests_made += 1
        try:
            ddata = json.loads(dresp.text)
        except ValueError:
            continue
        info_d = ddata.get("jobPostingInfo") if isinstance(ddata, dict) else None
        if not isinstance(info_d, dict):
            continue
        desc = _html_fragment_to_text(str(info_d.get("jobDescription") or ""))
        if len(desc) < 100:
            continue
        p.description = desc[:8000]
        p.language = detect_language(p.description, fallback=language_hint)
        verified.append(p)

    verified.sort(key=priority_fn)
    return verified[: C.MAX_POSTINGS_PER_SOURCE], requests_made


def crawl_json_job_api(
    info: dict[str, str],
    *,
    initial_url: str,
    initial_text: str,
    source: Source,
    language_hint: str,
    today: date,
    fetcher: Fetcher,
    priority_fn: Callable[[Posting], tuple],
    country_resolver: Optional[Callable[[str], str]] = None,
    max_details: int = C.MAX_DETAIL_FETCHES_PER_SOURCE,
) -> tuple[list[Posting], int]:
    """Fetch and verify postings from a structured JSON job API."""
    kind = info["kind"]
    if kind == "workday":
        return _crawl_workday_api(
            info, source=source, language_hint=language_hint, today=today,
            fetcher=fetcher, priority_fn=priority_fn,
            country_resolver=country_resolver, max_details=max_details,
        )
    api_url = info["api_url"]
    requests_made = 0

    raw_json = initial_text
    if up.urlsplit(initial_url).path.rstrip("/") != up.urlsplit(api_url).path.rstrip("/") or not (
        raw_json or ""
    ).lstrip().startswith(("{", "[")):
        resp = fetcher.get(api_url)
        if not resp.ok:
            return [], requests_made
        requests_made += 1
        raw_json = resp.text

    try:
        payload = json.loads(raw_json)
    except ValueError:
        return [], requests_made

    verified: list[Posting] = []

    def _resolve_country(loc_str: str, iso_hint: str = "") -> str:
        if iso_hint and len(iso_hint.strip()) == 2:
            return iso_hint.strip().upper()
        if country_resolver and loc_str:
            c = country_resolver(loc_str)
            if c:
                return c
        return source.country

    if kind == "recruitee" and isinstance(payload, dict):
        for off in payload.get("offers") or []:
            if not isinstance(off, dict):
                continue
            status = str(off.get("status") or "published").lower()
            if status not in {"published", "active", ""}:
                continue
            raw_title = str(off.get("title") or "").strip()
            title = clean_title(raw_title, source.name)
            if not title or is_header_or_hub_title(title, source.name):
                continue
            if "spontane" in fold(title) or "spontanee" in fold(title):
                continue
            job_url = str(off.get("careers_url") or off.get("url") or "").strip()
            if not job_url.startswith("http"):
                slug = str(off.get("slug") or "").strip()
                if not slug:
                    continue
                job_url = f"{info.get('origin', '')}/o/{slug}"
            desc_html = f"{off.get('description') or ''}\n{off.get('requirements') or ''}"
            desc = _html_fragment_to_text(desc_html)
            if len(desc) < 100:
                continue
            city = str(off.get("city") or off.get("location") or "").strip()
            country_name = str(off.get("country") or "").strip()
            loc = ", ".join(x for x in (city, country_name) if x)
            cc = _resolve_country(loc, str(off.get("country_code") or ""))
            p = Posting(
                url=job_url,
                title=title,
                raw_title=raw_title,
                employer=str(off.get("company_name") or source.name).strip() or source.name,
                country=cc,
                location=loc,
                language=detect_language(desc, str(off.get("lang_code") or ""), language_hint),
                posted=parse_date(str(off.get("published_at") or off.get("created_at") or "")[:10], today),
                description=desc[:8000],
                source_id=source.id,
                source_name=source.name,
                adapter="recruitee-api",
                verified=True,
            )
            p.seniority = detect(p.title, p.description)
            verified.append(p)

    elif kind == "jibe" and isinstance(payload, dict):
        origin = info.get("origin", "")
        for item in payload.get("jobs") or []:
            d = item.get("data") if isinstance(item, dict) and isinstance(item.get("data"), dict) else item
            if not isinstance(d, dict):
                continue
            raw_title = str(d.get("title") or "").strip()
            title = clean_title(raw_title, source.name)
            if not title or is_header_or_hub_title(title, source.name):
                continue
            req_id = str(d.get("req_id") or d.get("slug") or "").strip()
            job_url = str(
                d.get("canonical_url") or d.get("apply_url") or (f"{origin}/jobs/{req_id}" if req_id else "")
            ).strip()
            if not job_url.startswith("http"):
                continue
            desc_html = "\n".join(
                str(d.get(k) or "") for k in ("description", "responsibilities", "qualifications")
            )
            desc = _html_fragment_to_text(desc_html)
            if len(desc) < 100:
                continue
            loc = str(
                d.get("full_location")
                or ", ".join(x for x in (str(d.get("city") or ""), str(d.get("country") or "")) if x)
            ).strip()
            cc = _resolve_country(loc, str(d.get("country_code") or ""))
            if source.country and source.category == "company" and cc and cc != source.country and loc:
                if not _location_matches_country(loc, source.country):
                    continue
            p = Posting(
                url=job_url,
                title=title,
                raw_title=raw_title,
                employer=str(d.get("hiring_organization") or source.name).strip() or source.name,
                country=cc,
                location=loc,
                language=detect_language(desc, str(d.get("language") or ""), language_hint),
                posted=parse_date(str(d.get("posted_date") or d.get("create_date") or "")[:10], today),
                description=desc[:8000],
                source_id=source.id,
                source_name=source.name,
                adapter="jibe-api",
                verified=True,
            )
            p.seniority = detect(p.title, p.description)
            verified.append(p)

    elif kind == "greenhouse" and isinstance(payload, dict):
        for job in payload.get("jobs") or []:
            if not isinstance(job, dict):
                continue
            raw_title = str(job.get("title") or "").strip()
            title = clean_title(raw_title, source.name)
            if not title or is_header_or_hub_title(title, source.name):
                continue
            job_url = str(job.get("absolute_url") or "").strip()
            if not job_url.startswith("http"):
                continue
            raw_content = H.unescape_entities(str(job.get("content") or "")) if hasattr(H, "unescape_entities") else str(job.get("content") or "")
            import html as _std_html
            desc = _html_fragment_to_text(_std_html.unescape(raw_content))
            if len(desc) < 100:
                continue
            loc_obj = job.get("location") or {}
            loc = str(loc_obj.get("name") if isinstance(loc_obj, dict) else loc_obj or "").strip()
            cc = _resolve_country(loc)
            p = Posting(
                url=job_url,
                title=title,
                raw_title=raw_title,
                employer=source.name,
                country=cc,
                location=loc,
                language=detect_language(desc, fallback=language_hint),
                posted=parse_date(str(job.get("first_published") or job.get("updated_at") or "")[:10], today),
                description=desc[:8000],
                source_id=source.id,
                source_name=source.name,
                adapter="greenhouse-api",
                verified=True,
            )
            p.seniority = detect(p.title, p.description)
            verified.append(p)

    elif kind in {"remotive", "remoteok"}:
        items = payload.get("jobs") if isinstance(payload, dict) else (payload if isinstance(payload, list) else [])
        for job in items or []:
            if not isinstance(job, dict):
                continue
            raw_title = str(job.get("title") or job.get("position") or "").strip()
            emp = str(job.get("company_name") or job.get("company") or source.name).strip() or source.name
            title = clean_title(raw_title, emp)
            if not title or is_header_or_hub_title(title, emp):
                continue
            job_url = str(job.get("url") or job.get("apply_url") or "").strip()
            if not job_url.startswith("http"):
                continue
            desc = _html_fragment_to_text(str(job.get("description") or ""))
            if len(desc) < 100:
                continue
            loc = str(job.get("candidate_required_location") or job.get("location") or "Remote").strip()
            cc = _resolve_country(loc) or "GLOBAL"
            p = Posting(
                url=job_url,
                title=title,
                raw_title=raw_title,
                employer=emp,
                country=cc,
                location=loc,
                language=detect_language(desc, fallback="en"),
                salary=str(job.get("salary") or "").strip(),
                posted=parse_date(str(job.get("publication_date") or job.get("date") or "")[:10], today),
                description=desc[:8000],
                source_id=source.id,
                source_name=source.name,
                adapter=f"{kind}-api",
                verified=True,
            )
            p.seniority = detect(p.title, p.description)
            verified.append(p)

    verified.sort(key=priority_fn)
    return verified[: C.MAX_POSTINGS_PER_SOURCE], requests_made
