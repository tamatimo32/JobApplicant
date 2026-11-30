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
    "BE": ("belgium", "belgique", "belgie", "belgien", ", be,", ", be"),
    "LU": ("luxembourg", "luxemburg", ", lu,", ", lu"),
    "CH": ("switzerland", "suisse", "schweiz", "svizzera", ", ch,", ", ch"),
    "AU": ("australia", ", au,", ", au"),
    "NZ": ("new zealand", ", nz,", ", nz"),
    "AE": ("united arab emirates", "uae", "dubai", "abu dhabi", ", ae,", ", ae"),
}

_PCSX_DOMAIN_RE = re.compile(r'"domain"\s*:\s*"([a-z0-9.-]+\.[a-z]{2,})"', re.I)
_RMK_GO_PATH_RE = re.compile(r"^(?:/([a-z0-9_-]+))?/go/[^/?#]+/\d+", re.I)
_RMK_JOB_ID_RE = re.compile(r"/(\d{5,})/?(?:\?|$)")


def _location_matches_country(location: str, country_code: str) -> bool:
    code = (country_code or "").strip().upper()
    if not code or code not in _COUNTRY_MATCH_TOKENS or not location.strip():
        return True
    floc = " " + fold(location) + " "
    raw_low = location.lower()
    for tok in _COUNTRY_MATCH_TOKENS[code]:
        if tok.startswith(","):
            if tok in raw_low or raw_low.endswith(tok.rstrip(",")):
                return True
        elif f" {tok} " in floc:
            return True
    # If location explicitly mentions another known country code (", de," etc.), reject
    if re.search(r",\s*[a-z]{2}\s*(?:,|$)", raw_low):
        m = re.search(r",\s*([a-z]{2})\s*(?:,|$)", raw_low)
        if m and m.group(1).upper() != code:
            return False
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

def is_successfactors_rmk(url: str, body_text: str = "") -> bool:
    """True when *url* / *body_text* is an SAP SuccessFactors RMK career site."""
    if not url or is_error_page_url(url):
        return False
    low = (body_text or "").lower()
    if "rmkcdn.successfactors.com" in low or "j2w.search" in low:
        return True
    sp = up.urlsplit(url)
    return bool(_RMK_GO_PATH_RE.search(sp.path or ""))


def crawl_rmk_xml_feed(
    listing_url: str,
    *,
    source: Source,
    language_hint: str,
    today: date,
    fetcher: Fetcher,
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
        )
        p.seniority = detect(p.title)

        if dedup_key not in by_req_id:
            by_req_id[dedup_key] = p
            ordered_keys.append(dedup_key)
        else:
            # Prefer English or matching language hint when multiple locales share an ID
            existing = by_req_id[dedup_key]
            pref_locale = f"locale={language_hint}" if language_hint else "locale=en"
            if pref_locale in job_url.lower() and pref_locale not in existing.url.lower():
                by_req_id[dedup_key] = p

        if len(ordered_keys) >= C.MAX_POSTINGS_PER_SOURCE * 2:
            break

    return [by_req_id[k] for k in ordered_keys[: C.MAX_POSTINGS_PER_SOURCE]], requests_made
