"""Crawl a set of registry sources, score what comes back, store the result."""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from . import config as C
from . import registry as reg
from . import html as H
from .adapters import (Context, _country_code, extract_postings, find_careers_url)
from .ats import (
    crawl_eightfold_pcsx,
    crawl_json_job_api,
    crawl_rmk_xml_feed,
    crawl_vacancy_sitemap,
    detect_eightfold_pcsx,
    detect_json_job_api,
    is_successfactors_rmk,
    is_xml_vacancy_sitemap,
)
from .content import (
    _norm_url,
    evaluate_job_page,
    is_error_page_url,
    is_header_or_hub_title,
)
from .fetch import Fetcher
from .model import Keyword, Posting, Source, fold
from .score import KeywordIndex, score
from .seniority import detect
from .store import Store


@dataclass
class RunReport:
    run_id: int = 0
    fetched: int = 0
    postings: int = 0
    new: int = 0
    kept: int = 0
    excluded: int = 0
    log: list[dict] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        out = [f"run {self.run_id}: {self.fetched} pages, {self.postings} postings, "
               f"{self.new} new, {self.kept} kept, {self.excluded} excluded"]
        return out


def fingerprint(title: str, employer: str, country: str) -> str:
    """Identity for deduplication.

    Title plus employer plus country, not the URL, because the same posting is
    routinely published at three URLs (board, ATS, employer site). Folded so
    "Möbius" and "Mobius" collapse, which is the same accent bug as before.
    """
    blob = "|".join([fold(title), fold(employer), fold(country)])
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:16]


def _candidate_priority(p: Posting, index: KeywordIndex) -> tuple[int, int, int, int]:
    """Open links whose titles/metadata already hint at target roles first."""
    hits = index.match(p)
    max_w = max((kw.weight for kw, _ in hits), default=0)
    geo_rank = 0 if p.country in C.COUNTRY_POINTS else (1 if p.country in {"EU", "GLOBAL"} else 2)
    sen_rank = 0 if p.seniority.level in {"graduate", "intern"} else (
        1 if p.seniority.level in {"mid", "unspecified", ""} else 2
    )
    return (-max_w, -len(hits), geo_rank, sen_rank)


def _verify_and_enrich_postings(
    postings: list[Posting],
    adapter: str,
    listing_url: str,
    source: Source,
    fetcher: Fetcher,
    index: KeywordIndex,
    today: date,
    report: RunReport,
    *,
    max_details: int = C.MAX_DETAIL_FETCHES_PER_SOURCE,
) -> tuple[list[Posting], int]:
    """Open candidate job links, verify job-posting content, and extract text.

    Returns ``(verified_postings, rejected_count)``. Postings that already hold
    verified full descriptions (``single``, structured APIs/RSS, or rich
    ``jsonld``) pass through without a redundant HTTP request; link-scraped
    candidates must open cleanly and match real job-posting structure on the
    destination page.
    """
    if not postings:
        return [], 0

    ordered = sorted(postings, key=lambda p: _candidate_priority(p, index))[
        : C.MAX_POSTINGS_PER_SOURCE
    ]
    verified: list[Posting] = []
    rejected = 0
    detail_fetches = 0

    for p in ordered:
        if is_header_or_hub_title(p.title, p.employer):
            rejected += 1
            continue

        # Already verified on the fetched page / structured feed itself
        if p.verified or adapter == "single":
            p.verified = True
            verified.append(p)
            continue
        if adapter == "jsonld" and len((p.description or "").strip()) >= 200:
            p.verified = True
            verified.append(p)
            continue
        if not p.url or p.url == listing_url:
            if len((p.description or "").strip()) >= 200:
                p.verified = True
                verified.append(p)
            else:
                rejected += 1
            continue

        if detail_fetches >= max_details:
            rejected += 1
            continue

        detail_fetches += 1
        detail_resp = fetcher.get(p.url)
        if not detail_resp.ok:
            rejected += 1
            continue
        report.fetched += 1

        ctype = (detail_resp.content_type or "").lower()
        if "pdf" in ctype or p.url.lower().split("?")[0].endswith(".pdf"):
            rejected += 1
            continue

        detail_page = H.parse(detail_resp.text)
        verdict = evaluate_job_page(
            detail_page,
            base_url=detail_resp.url or p.url,
            candidate_title=p.title,
            employer=p.employer,
            fallback_lang=p.language,
            today=today,
        )
        if not verdict.is_job:
            rejected += 1
            continue

        p.url = detail_resp.url or p.url
        p.title = verdict.title or p.title
        p.description = verdict.description
        if verdict.employer and (
            not p.employer or (p.employer == source.name and not source.is_employer)
        ):
            p.employer = verdict.employer
        if verdict.location and not p.location:
            p.location = verdict.location
        # Always trust a concrete country resolved from the posting's own
        # location over the board/company fallback country (prevents US/PT/IN
        # roles on global boards from inheriting BE).
        resolved_loc = verdict.location or p.location
        if resolved_loc:
            detected_cc = _country_code(resolved_loc)
            if detected_cc:
                p.country = detected_cc
        if verdict.language:
            p.language = verdict.language
        if verdict.salary and not p.salary:
            p.salary = verdict.salary
        p.posted = p.posted or verdict.posted
        p.deadline = p.deadline or verdict.deadline
        p.seniority = detect(p.title, p.description)
        p.verified = True
        verified.append(p)

    return verified, rejected


def _extract_and_verify_page(
    body_text: str,
    ctx: Context,
    *,
    snapshot_mode: bool,
    fetcher: Fetcher,
    index: KeywordIndex,
    report: RunReport,
    max_details: int,
    seed_url: str = "",
) -> tuple[list[Posting], str, int]:
    """Extract and verify postings from one fetched page (HTML, XML, or JSON API)."""
    if not snapshot_mode and is_error_page_url(ctx.base_url):
        # Even if a stale SAP SuccessFactors RMK /go/... path redirected to
        # /errorpage/, the host's /sitemal.xml feed is often still live.
        if is_successfactors_rmk(ctx.base_url, body_text, seed_url=seed_url):
            rmk_candidates, rmk_reqs = crawl_rmk_xml_feed(
                seed_url or ctx.base_url,
                source=ctx.source,
                language_hint=ctx.language,
                today=ctx.today,
                fetcher=fetcher,
                priority_fn=lambda p: _candidate_priority(p, index),
            )
            report.fetched += rmk_reqs
            if rmk_candidates:
                rmk_verified, rmk_rej = _verify_and_enrich_postings(
                    rmk_candidates, "sitemal-xml", ctx.base_url, ctx.source,
                    fetcher, index, ctx.today, report, max_details=max_details,
                )
                return rmk_verified, "sitemal-xml", rmk_rej
        return [], "error-page", 0

    # 1. Public JSON career APIs (Recruitee, Jibe/iCIMS, Greenhouse, Remotive,
    #    RemoteOK, Workday CXS)
    if not snapshot_mode:
        json_api = detect_json_job_api(ctx.base_url, body_text)
        if json_api is not None:
            api_posts, api_reqs = crawl_json_job_api(
                json_api,
                initial_url=ctx.base_url,
                initial_text=body_text,
                source=ctx.source,
                language_hint=ctx.language,
                today=ctx.today,
                fetcher=fetcher,
                priority_fn=lambda p: _candidate_priority(p, index),
                country_resolver=_country_code,
                max_details=max_details,
            )
            report.fetched += api_reqs
            if api_posts:
                return api_posts, f"{json_api['kind']}-api", 0

    # 2. XML Vacancy Sitemap (<urlset><url><loc>...</loc></url></urlset>)
    if not snapshot_mode and is_xml_vacancy_sitemap(ctx.base_url, body_text):
        sm_candidates = crawl_vacancy_sitemap(
            body_text,
            source=ctx.source,
            language_hint=ctx.language,
            today=ctx.today,
            priority_fn=lambda p: _candidate_priority(p, index),
        )
        if sm_candidates:
            sm_verified, sm_rej = _verify_and_enrich_postings(
                sm_candidates, "vacancy-sitemap", ctx.base_url, ctx.source,
                fetcher, index, ctx.today, report, max_details=max_details,
            )
            return sm_verified, "vacancy-sitemap", sm_rej

    # 3. Standard RSS/Atom, JSON-LD, EU/UN, or HTML link adapters
    postings, adapter = extract_postings(body_text, ctx)
    rejected_details = 0
    if postings and not snapshot_mode:
        postings, rejected_details = _verify_and_enrich_postings(
            postings, adapter, ctx.base_url, ctx.source, fetcher, index,
            ctx.today, report, max_details=max_details,
        )
    elif postings and snapshot_mode:
        postings = postings[: C.MAX_POSTINGS_PER_SOURCE]

    # 4. Eightfold AI PCSX fallback
    if not postings and not snapshot_mode:
        pcsx = detect_eightfold_pcsx(ctx.base_url, body_text)
        if pcsx is not None:
            ef_postings, ef_rej, ef_reqs = crawl_eightfold_pcsx(
                pcsx,
                source=ctx.source,
                language_hint=ctx.language,
                today=ctx.today,
                fetcher=fetcher,
                priority_fn=lambda p: _candidate_priority(p, index),
                max_details=max_details,
            )
            report.fetched += ef_reqs
            rejected_details += ef_rej
            if ef_postings:
                return ef_postings, "eightfold", rejected_details
            adapter = "eightfold"

    # 5. SAP SuccessFactors RMK /sitemal.xml fallback
    if not postings and not snapshot_mode and is_successfactors_rmk(
        ctx.base_url, body_text, seed_url=seed_url
    ):
        rmk_candidates, rmk_reqs = crawl_rmk_xml_feed(
            seed_url or ctx.base_url,
            source=ctx.source,
            language_hint=ctx.language,
            today=ctx.today,
            fetcher=fetcher,
            priority_fn=lambda p: _candidate_priority(p, index),
        )
        report.fetched += rmk_reqs
        if rmk_candidates:
            rmk_verified, rmk_rej = _verify_and_enrich_postings(
                rmk_candidates, "sitemal-xml", ctx.base_url, ctx.source,
                fetcher, index, ctx.today, report, max_details=max_details,
            )
            rejected_details += rmk_rej
            return rmk_verified, "sitemal-xml", rejected_details

    return postings, adapter, rejected_details


def crawl(sources: list[Source], keywords: list[Keyword], store: Store,
          cache_dir: Path, *, offline: bool = False, limit: int | None = None,
          label: str = "", verbose: bool = True,
          snapshot_dir: Path | None = None,
          max_details: int = C.MAX_DETAIL_FETCHES_PER_SOURCE) -> RunReport:
    run_id = store.start_run(label or f"run {date.today()}")
    report = RunReport(run_id=run_id)
    fetcher = Fetcher(cache_dir, offline=offline, verbose=verbose)
    index = KeywordIndex(keywords)
    today = date.today()
    seen: set[str] = set()
    seen_targets: set[str] = set()

    for i, source in enumerate(sources[:limit] if limit else sources, 1):
        started = time.time()
        url = source.target
        norm_target = _norm_url(url) if url and not snapshot_dir else ""
        if norm_target and norm_target in seen_targets:
            if verbose:
                print(f"[{i}/{len(sources)}] {source.name}  {url}\n"
                      f"        (skipped duplicate target URL)")
            continue
        if norm_target:
            seen_targets.add(norm_target)
        if verbose:
            print(f"[{i}/{len(sources)}] {source.name}  {url}")
        snapshot = None
        if snapshot_dir:
            exact = Path(snapshot_dir) / f"{source.id}.html"
            # A query's synthetic id is "query-<id>"; its capture is named
            # after the query. Fall back to a prefix match so a renamed
            # registry row still finds its page.
            plain = source.id.removeprefix("query-")
            candidates = [f"{plain}.html", f"{source.id}.html"]
            for name in candidates:
                if (Path(snapshot_dir) / name).exists():
                    snapshot = Path(snapshot_dir) / name
                    break
            if snapshot is None:
                snapshot = next(
                    (q for q in sorted(Path(snapshot_dir).glob("*.html"))
                     if plain.startswith(q.stem) or q.stem.startswith(plain)),
                    None)
        if snapshot is not None:
            from .fetch import Response
            resp = Response(url=url, status=200,
                            text=snapshot.read_text(encoding="utf-8"),
                            content_type="text/html; charset=utf-8")
            print(f"        (snapshot {snapshot.name})" if verbose else "", end="\n")
        else:
            resp = fetcher.get(url)
        ms = int((time.time() - started) * 1000)

        if not resp.ok:
            report.log.append({"source": source.name, "error": resp.error,
                               "status": resp.status})
            store.log_source(run_id, source.id, source.name, url, resp.status,
                             resp.error, 0, "", ms)
            if verbose:
                print(f"        ! {resp.error}")
            continue

        report.fetched += 1
        # the registry cell can hold "fr/nl/en"; a posting has one language
        lang = source.language if len(source.language) == 2 else ""
        initial_resp = resp
        ctx = Context(source=source, base_url=resp.url or url, today=today,
                      language=lang)
        postings, adapter, rejected_details = _extract_and_verify_page(
            resp.text, ctx, snapshot_mode=(snapshot is not None),
            fetcher=fetcher, index=index, report=report,
            max_details=max_details, seed_url=url,
        )

        # A registry row with no listing_url (or a splash /careers page whose
        # links turned out not to be postings) points at a hub rather than
        # vacancies. Follow the careers/openings link and verify those too.
        followed = ""
        raw_head = (initial_resp.text or "").lstrip()[:80].lower()
        is_machine_payload = raw_head.startswith(("{", "[", "<?xml", "<rss", "<feed"))
        if (
            not postings
            and not snapshot
            and not is_machine_payload
            and not is_error_page_url(ctx.base_url)
        ):
            page = H.parse(initial_resp.text) if initial_resp.ok else None
            careers = find_careers_url(page, ctx.base_url) if page else ""
            if careers and careers != url:
                followed = careers
                if verbose:
                    print(f"        -> careers page {careers}")
                resp2 = fetcher.get(careers)
                if resp2.ok:
                    report.fetched += 1
                    ctx2 = Context(source=source, base_url=resp2.url or careers,
                                   today=today, language=lang)
                    postings, adapter, rej2 = _extract_and_verify_page(
                        resp2.text, ctx2, snapshot_mode=False,
                        fetcher=fetcher, index=index, report=report,
                        max_details=max_details, seed_url=careers,
                    )
                    resp = resp2
                    rejected_details += rej2

        # remember whether these came from a committed snapshot or the live
        # site, so the report can never present a snapshot as a real vacancy
        via = "snapshot" if snapshot is not None else "crawl"

        kept_here = 0
        dropped = 0
        for p in postings:
            # Refuse any residual company header or hub title outright.
            if (fold(p.title) == fold(p.employer)
                    or not p.title.strip()
                    or is_header_or_hub_title(p.title, p.employer)):
                dropped += 1
                continue
            if not p.country:
                p.country = source.country
            p.discovered_via = via
            p.fingerprint = fingerprint(p.title, p.employer, p.country)
            if p.fingerprint in seen:
                continue
            seen.add(p.fingerprint)
            if not p.seniority.level or p.description:
                p.seniority = detect(p.title, p.description)
            b = score(p, source, index, today)
            is_new = store.upsert(p, run_id)
            store.save_score(p.fingerprint, b)
            report.postings += 1
            report.new += int(is_new)
            if b.excluded:
                report.excluded += 1
            else:
                report.kept += 1
                kept_here += 1

        store.log_source(run_id, source.id, source.name, followed or url,
                         resp.status, "", len(postings), adapter, ms)
        if dropped and verbose:
            print(f"        ! dropped {dropped} item(s) titled with a "
                  f"company or careers header")
        if rejected_details and verbose:
            print(f"        ! rejected {rejected_details} link(s) without "
                  f"verified job-posting content")
        if verbose:
            if postings:
                print(f"        {len(postings)} verified postings via {adapter}"
                      f"{'  [cached]' if resp.from_cache else ''}")
            else:
                reason = {
                    "no-adapter": "no vacancy list or posting found on the page",
                    "empty": "page had no readable text (JavaScript-only?)",
                    "error": "could not parse the HTML",
                    "error-page": "target URL redirected to an error page",
                }.get(adapter, f"no verified job postings ({adapter})")
                print(f"        ! {reason}{'  [cached]' if resp.from_cache else ''}")

    # anything not seen this run is no longer advertised
    store.con.execute(
        "UPDATE postings SET active=0 WHERE last_seen < (SELECT mark FROM runs WHERE id=?)",
        (run_id,))
    store.con.commit()
    store.finish_run(run_id, report.fetched, report.new, report.kept,
                     notes=f"adapters: {fetcher.stats}")
    return report


def rescore_all(store: Store, keywords: list[Keyword],
                sources: list[Source], today: date | None = None) -> dict:
    """Re-score every stored posting with the current rules, no re-crawl.

    Scores are computed at crawl time and stored, so changing a rule in
    ``config.py`` or ``score.py`` does nothing to postings already in the
    database until they are re-scored. This reloads each posting, re-runs
    ``score()`` (which re-detects seniority and applies the current
    exclusions), and writes the new breakdown back. Returns counts:
    ``{"total", "excluded", "newly_excluded", "newly_kept"}``.
    """
    import json as _json

    today = today or date.today()
    index = KeywordIndex(keywords)
    by_id = {s.id: s for s in sources}
    rows = store.con.execute("SELECT * FROM postings").fetchall()
    before = {r["fingerprint"]: bool(r["excluded"]) for r in store.con.execute(
        "SELECT fingerprint, excluded FROM scores").fetchall()}

    newly_excluded = newly_kept = 0
    for r in rows:
        def _d(value):
            try:
                return date.fromisoformat(value) if value else None
            except ValueError:
                return None

        try:
            tags = _json.loads(r["tags"] or "[]")
        except (ValueError, TypeError):
            tags = []
        p = Posting(
            url=r["url"], title=r["title"], employer=r["employer"] or "",
            country=r["country"] or "", location=r["location"] or "",
            language=r["language"] or "", salary=r["salary"] or "",
            posted=_d(r["posted"]), deadline=_d(r["deadline"]),
            description=r["description"] or "", tags=tags,
            source_id=r["source_id"] or "", source_name=r["source_name"] or "",
            adapter=r["adapter"] or "",
            discovered_via=r["discovered_via"] or "crawl",
            fingerprint=r["fingerprint"],
        )
        b = score(p, by_id.get(p.source_id), index, today)
        store.save_score(p.fingerprint, b)
        store.con.execute(
            "UPDATE postings SET seniority=?, seniority_years=? "
            "WHERE fingerprint=?",
            (p.seniority.level, p.seniority.years, p.fingerprint))
        was = before.get(p.fingerprint, False)
        if b.excluded and not was:
            newly_excluded += 1
        elif was and not b.excluded:
            newly_kept += 1
    store.con.commit()
    excluded_now = int(store.con.execute(
        "SELECT COUNT(*) FROM scores WHERE excluded=1").fetchone()[0])
    return {"total": len(rows), "excluded": excluded_now,
            "newly_excluded": newly_excluded, "newly_kept": newly_kept}
