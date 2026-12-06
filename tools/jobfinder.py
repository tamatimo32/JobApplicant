#!/usr/bin/env python3
"""Command line for the job finder.

    python3 tools/jobfinder.py crawl --countries BE,LU --limit 8
    python3 tools/jobfinder.py crawl --demo            # offline snapshot
    python3 tools/jobfinder.py report --open
    python3 tools/jobfinder.py explain <fingerprint>
    python3 tools/jobfinder.py sources --country BE

Run ``--help`` on any subcommand. Everything reads the registry built by
``tools/build_job_sources_csv.py``; nothing here re-implements it.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from job_finder import auth                             # noqa: E402
from job_finder import contacts as contacts_cmd          # noqa: E402
from job_finder import config as C                      # noqa: E402
from job_finder import registry as reg                  # noqa: E402
from job_finder.crawl import crawl                      # noqa: E402
from job_finder.report import render                     # noqa: E402
from job_finder.score import KeywordIndex, score        # noqa: E402
from job_finder.store import Store                      # noqa: E402

DEFAULT_CSV = ROOT / "google_drive" / "job_sources_registry.csv"
DEFAULT_DB = ROOT / "data" / "job_finder" / "opportunities.db"
DEFAULT_CACHE = ROOT / "data" / "job_finder" / "cache"
DEFAULT_REPORT = ROOT / "out" / "opportunities.html"
DEFAULT_QUERIES = ROOT / "data" / "job_finder" / "queries.json"
DEMO_DIR = ROOT / "data" / "job_finder" / "demo"


def _csv_inputs_mtime() -> float:
    candidates = [ROOT / "data" / "job_finder" / "listings.csv"]
    src_dir = ROOT / "data" / "job_sources"
    if src_dir.exists():
        candidates.extend(src_dir.glob("*.py"))
    return max((c.stat().st_mtime for c in candidates if c.exists()), default=0.0)


def _csv(path: str | None) -> Path:
    if path:
        p = Path(path).expanduser()
        if not p.exists():
            sys.exit(f"registry not found: {p}\n"
                     "Build it first: python3 tools/build_job_sources_csv.py")
        return p

    p = DEFAULT_CSV
    needs_rebuild = (not p.exists()) or (p.stat().st_mtime < _csv_inputs_mtime())
    if needs_rebuild:
        try:
            import build_job_sources_csv as builder
            # Pass an explicit empty argv: builder.main() parses sys.argv by
            # default, which here holds jobfinder's own arguments
            # ("crawl --countries BE") and makes argparse abort before the
            # registry is ever written.
            builder.main([])
        except Exception as exc:                              # noqa: BLE001
            if not p.exists():
                sys.exit(f"registry not found and auto-rebuild failed ({exc}): {p}\n"
                         "Build it first: python3 tools/build_job_sources_csv.py")
    return p


def _split(value: str | None) -> list[str] | None:
    if not value:
        return None
    return [v.strip().upper() for v in value.split(",") if v.strip()]


# --------------------------------------------------------------------------- #
# commands
# --------------------------------------------------------------------------- #

def _query_sources(args) -> list:
    """Queries named on the command line, as synthetic registry rows."""
    from job_finder import queries as Q
    qfile = Path(getattr(args, "queries_file", None) or DEFAULT_QUERIES)
    saved = Q.load(qfile)
    if not saved:
        raise SystemExit(f"no queries in {qfile}")
    picked = Q.select(saved, args.query)
    return [q.as_source() for q in picked]


def _demo_sources(chosen) -> list:
    """The subset of `chosen` that has a captured page, per the manifest.

    Each captured file names the query that produced it. A source whose id is
    that query (or a twin created by `as_source`) is the one to run. When no
    filter was applied we simply run every query that has a capture.
    """
    import json
    from dataclasses import replace

    manifest_path = DEMO_DIR / "manifest.json"
    if not manifest_path.exists():
        return []
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    files = manifest.get("files", {})
    if not files:
        return []

    by_query = {}
    for filename, meta in files.items():
        qid = meta.get("query") or Path(filename).stem
        by_query[qid] = filename

    wanted = {getattr(s, "id", "") for s in chosen}
    picked = []
    for qid, filename in sorted(by_query.items()):
        if wanted and qid not in wanted and f"query-{qid}" not in wanted:
            continue
        base = next((s for s in chosen
                     if getattr(s, "id", "") in (qid, f"query-{qid}")), None)
        if base is None:
            continue
        picked.append(base)
    return picked


def cmd_crawl(args) -> int:
    sources, keywords = reg.load(_csv(args.csv))
    max_details = getattr(args, "max_details", None) or C.MAX_DETAIL_FETCHES_PER_SOURCE
    if getattr(args, "query", None):
        # a query names one saved search; the registry rows are not used
        chosen = _query_sources(args)
        blocked = [s for s in chosen if auth.refusal(s.target)]
        if blocked:
            # Fail loudly before the first fetch: a LinkedIn query without
            # .env credentials would otherwise crawl nothing and look broken.
            names = ", ".join(s.name for s in blocked)
            sys.exit(
                f"cannot crawl {names}: LinkedIn credentials are missing.\n"
                "  copy .env.example to .env and set LINKEDIN_LI_AT\n"
                "  (browser cookie, recommended) or LINKEDIN_EMAIL + "
                "LINKEDIN_PASSWORD")
        print(f"{len(chosen)} queries selected")
        store = Store(Path(args.db))
        report = crawl(chosen, keywords, store, Path(args.cache),
                       offline=args.offline, limit=args.limit,
                       label=args.label or "queries: " + ",".join(args.query),
                       verbose=not args.quiet,
                       snapshot_dir=DEMO_DIR if getattr(args, "demo", False) else None,
                       max_details=max_details)
        for line in report.lines():
            print(line)
        print(f"database: {args.db}")
        print(f"next: python3 tools/jobfinder.py report --run {report.run_id}")
        return 0
    filters = dict(
        countries=_split(args.countries),
        categories=[c.strip() for c in args.categories.split(",")] if args.categories else None,
        priorities=[int(p) for p in args.priorities.split(",")] if args.priorities else None,
        names=[n.strip() for n in args.name.split(",")] if args.name else None,
    )
    chosen = reg.select(sources, include_restricted=args.include_restricted,
                        **filters)
    if not auth.linkedin_ready():
        # LinkedIn rows were in scope for this filter but were dropped for
        # want of credentials. Say so once, instead of silently running a
        # smaller crawl than the user asked for.
        in_scope = reg.select(sources, include_restricted=True, **filters)
        if any(auth.is_linkedin_url(s.target) for s in in_scope):
            print("note: LinkedIn sources skipped — no credentials in .env "
                  "(.env.example shows how)")
    if getattr(args, "demo", False):
        # The demo runs only pages we actually captured.
        #
        # Bug fixed 2026-11-13. The old code tried to pair registry ids with
        # snapshot filenames by string prefix ("job_board-BE-eurobrussels"
        # against "eurobrussels-energy"). Those two namespaces never overlap,
        # so the match was always empty and the documented `demo` command
        # printed "No sources matched that selection."
        #
        # The manifest already records which saved search produced which
        # capture, so pair on that instead of guessing from names.
        matched = _demo_sources(chosen)
        if not matched:
            # No registry row covers a captured page. Every capture in the
            # manifest names the saved search that produced it, so build the
            # sources from those queries directly. This is what makes the
            # bare `demo` command work without --query.
            from job_finder import queries as Q
            saved = Q.load(Path(DEFAULT_QUERIES))
            have = {q.id for q in saved}
            need = set()
            for meta in json.loads(
                    (DEMO_DIR / "manifest.json").read_text(encoding="utf-8")
            ).get("files", {}).values():
                qid = meta.get("query")
                if qid and qid in have:
                    need.add(qid)
            matched = [q.as_source() for q in saved if q.id in need]
        chosen = matched
        keywords = keywords or []
    if not chosen:
        print("No sources matched that selection.")
        return 2
    print(f"{len(chosen)} sources selected, {len(keywords)} keywords loaded")
    store = Store(Path(args.db))
    report = crawl(chosen, keywords, store, Path(args.cache),
                   offline=args.offline, limit=args.limit,
                   label=args.label or "", verbose=not args.quiet,
                   snapshot_dir=DEMO_DIR if getattr(args, "demo", False) else None,
                   max_details=max_details)
    for line in report.lines():
        print(line)
    print(f"database: {args.db}")
    print(f"next: python3 tools/jobfinder.py report --run {report.run_id}")
    return 0


def cmd_report(args) -> int:
    store = Store(Path(args.db))
    run_id = args.run
    if run_id is None:
        row = store.con.execute(
            "SELECT MAX(id) AS id FROM runs").fetchone()
        run_id = row["id"] if row else None
    out = render(Path(args.db), Path(args.out), run_id=run_id,
                 title=args.title, include_excluded=args.show_excluded,
                 top_n=args.top, limit=args.limit, hide_dead=args.hide_dead)
    print(f"wrote {out}")
    if args.open:
        webbrowser.open(out.resolve().as_uri())
    return 0


def cmd_explain(args) -> int:
    store = Store(Path(args.db))
    rows = store.con.execute(
        "SELECT p.*, s.* FROM postings p JOIN scores s USING (fingerprint) "
        "WHERE p.fingerprint LIKE ? OR p.title LIKE ? LIMIT 1",
        (f"{args.fingerprint}%", f"%{args.fingerprint}%")).fetchall()
    if not rows:
        print("nothing matched")
        return 1
    r = dict(rows[0])
    r["excluded"] = bool(r.get("excluded"))
    print(f"{r['title']}\n{r['employer'] or '?'} · {r['country'] or '?'} · {r['url']}\n")
    print(f"TOTAL {r['total']}/100  band {r['band']}"
          f"{'  EXCLUDED: ' + r['exclude_reason'] if r['excluded'] else ''}\n")
    import json
    for line in json.loads(r["reasons"] or "[]"):
        print(" ", line)
    return 0


def cmd_sources(args) -> int:
    sources, keywords = reg.load(_csv(args.csv))
    chosen = reg.select(sources, countries=_split(args.country),
                        categories=[args.category] if args.category else None,
                        priorities=[args.priority] if args.priority else None)
    print(f"{len(chosen)} sources, {len(keywords)} keywords\n")
    for s in chosen:
        flag = {"open": " ", "login_required": "L",
                "api": "A", "tos_restricted": "X"}.get(s.access, "?")
        print(f"{flag} {s.country:2} {s.category:13} {s.name[:34]:34} {s.target[:58]}")
    return 0


def cmd_demo(args) -> int:
    """Run the crawler against the committed snapshot, fully offline."""
    return cmd_crawl(argparse.Namespace(
        csv=args.csv, countries=args.countries, categories=None, priorities=None,
        name=None, include_restricted=False, demo=True, offline=True,
        limit=None, label="demo", quiet=False, db=args.db, cache=args.cache))


def cmd_import(args) -> int:
    """Score pages saved by hand, using the same adapters as the crawler."""
    from job_finder.importer import import_dir
    from job_finder.crawl import fingerprint

    sources, keywords = reg.load(_csv(args.csv))
    folder = Path(args.dir).expanduser()
    if not folder.is_dir():
        sys.exit(f"not a folder: {folder}")
    items = import_dir(folder, sources, keywords)
    if not items:
        print(f"nothing importable in {folder} "
              "(accepted: .html .htm .mhtml .txt)")
        return 1

    store = Store(Path(args.db))
    run_id = store.start_run(args.label or f"import {folder.name}")
    new = kept = 0
    for posting, breakdown, source in items:
        posting.fingerprint = fingerprint(posting.title, posting.employer,
                                          posting.country)
        is_new = store.upsert(posting, run_id)
        store.save_score(posting.fingerprint, breakdown)
        new += int(is_new)
        kept += int(not breakdown.excluded)
    store.finish_run(run_id, len(items), new, kept, notes=f"import {folder}")
    print(f"imported {len(items)} postings ({new} new, {kept} kept) "
          f"from {folder}\nrun {run_id}")
    print(f"next: python3 tools/jobfinder.py report --run {run_id}")
    return 0


def cmd_verify(args) -> int:
    """HEAD every posting URL and record whether it still resolves.

    A 404 does not mean the URL was wrong, it usually means the vacancy has
    been filled and taken down. Either way it must not keep appearing in the
    report as if it were open.
    """
    from job_finder.fetch import Fetcher

    store = Store(Path(args.db))
    todo = store.needing_link_check(max_age_days=args.max_age,
                                    limit=args.limit)
    if args.only_unchecked:
        todo = [t for t in todo if not t.get("link_checked")]
    if not todo:
        print("nothing to check (every link is fresh)")
        return 0

    fetcher = Fetcher(Path(args.cache), offline=False)
    counts = {"ok": 0, "redirect": 0, "gone": 0, "error": 0}
    for i, row in enumerate(todo, 1):
        status = fetcher.check(row["url"])
        counts[status] += 1
        store.mark_link(row["fingerprint"], status)
        if args.verbose or status in ("gone", "error"):
            print(f"[{i}/{len(todo)}] {status:8} {row['title'][:46]:46} "
                  f"{row['url'][:56]}")
        if args.delay:
            time.sleep(args.delay)

    print()
    print(f"checked {len(todo)}: " + ", ".join(
        f"{v} {k}" for k, v in counts.items() if v))
    if counts["gone"]:
        print(f"{counts['gone']} are dead. They stay in the database but the "
              "report badges them and can hide them with --hide-dead.")
    return 0


def cmd_queries(args) -> int:
    """List the saved searches, so a run can be aimed without guessing."""
    from job_finder import queries as Q
    qfile = Path(args.file or DEFAULT_QUERIES)
    saved = Q.load(qfile)
    if not saved:
        print(f"no queries in {qfile}")
        return 1
    print(f"{len(saved)} queries in {qfile}\n")
    width = max(len(q.id) for q in saved)
    for q in saved:
        print(f"  {q.id:{width}}  {q.country:2} {q.sector:12} "
              f"{q.label[:34]:34} {q.url}")
        if q.why and args.verbose:
            print(f"  {'':{width}}  {q.why}")
    return 0


def cmd_stats(args) -> int:
    store = Store(Path(args.db))
    print(store.stats())
    runs = store.con.execute(
        "SELECT id, started, label, fetched, new_count, kept FROM runs "
        "ORDER BY id DESC LIMIT 8").fetchall()
    for r in runs:
        print(f"  run {r['id']:>3} {r['started']} {r['label'][:18]:18} "
              f"{r['fetched'] or 0} pages, {r['new_count'] or 0} new, "
              f"{r['kept'] or 0} kept")
    return 0


def cmd_rescore(args) -> int:
    """Re-score stored postings with the current rules, without re-crawling.

    Scores are stored at crawl time, so a rule change (for example the
    2026-12-03 eligibility gates: no PhDs, no obligatory Dutch, no
    academic internships, English/French only) only affects new crawls
    until this runs. It reloads every posting, re-scores it, and reports
    how many moved in or out of the excluded set.
    """
    from job_finder.crawl import rescore_all

    sources, keywords = reg.load(_csv(args.csv))
    store = Store(Path(args.db))
    try:
        result = rescore_all(store, keywords, sources)
    finally:
        store.close()
    print(f"rescored {result['total']} postings: "
          f"{result['excluded']} excluded "
          f"({result['newly_excluded']} newly excluded, "
          f"{result['newly_kept']} newly kept)")
    print(f"next: python3 tools/jobfinder.py report")
    return 0


def cmd_clear(args) -> int:
    """Delete all recorded job postings, scores and run history."""
    db_path = Path(args.db)
    store = Store(db_path)
    try:
        deleted = store.clear_postings()
    finally:
        store.close()
    out_path = Path(args.out)
    if out_path.exists():
        render(db_path, out_path)
    print(f"deleted {deleted} recorded job posting(s) from {db_path}")
    return 0


# --------------------------------------------------------------------------- #
# argument parsing
# --------------------------------------------------------------------------- #

def cmd_contact(args) -> int:
    """Who to write to at the company behind one job posting."""
    if not args.url and not args.from_file:
        print("Give me the job link: jobfinder.py contact <url>", file=sys.stderr)
        return 2
    if args.url:
        urls = [args.url]
    else:
        raw = Path(args.from_file).read_text(encoding="utf-8").splitlines()
        urls = [ln.strip() for ln in raw if ln.strip()
                and not ln.lstrip().startswith("#")]
    if len(urls) > 1 and not args.out:
        # Without an output path, several runs would interleave on stdout and
        # be unreadable. Force one file per URL.
        print("--from-file with several links needs --out <dir> to write one "
              "CSV per job.", file=sys.stderr)
        return 2

    exit_code = 0
    for url in urls:
        out = None
        if args.out:
            target = Path(args.out)
            if len(urls) > 1:
                target.mkdir(parents=True, exist_ok=True)
                slug = re.sub(r"[^a-z0-9]+", "-",
                              url.rsplit("/", 1)[-1].lower())[:40].strip("-")
                target = target / f"{slug or 'contacts'}.csv"
            out = target
        exit_code = contacts_cmd.run(
            url,
            api_key=args.api_key,
            country=args.country,
            company=args.company,
            city=args.city,
            titles=tuple(args.title) if args.title else None,
            preview=args.preview,
            limit=args.limit,
            as_json=args.json,
            dry_run=args.dry_run,
            out=out,
        )
        if exit_code:
            break
        if len(urls) > 1:
            time.sleep(1.0)
    return exit_code


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="jobfinder",
        description="Crawl the job-source registry, rank the postings, render "
                    "an HTML report.")
    p.add_argument("--db", default=str(DEFAULT_DB), help="SQLite database path")
    sub = p.add_subparsers(dest="command", required=True)

    c = sub.add_parser("crawl", help="fetch sources and score postings")
    c.add_argument("--csv", help="registry CSV (default: google_drive/…)")
    c.add_argument("--countries", help="comma separated, e.g. BE,LU")
    c.add_argument("--categories", help="e.g. job_board,company")
    c.add_argument("--priorities", help="e.g. 1 or 1,2")
    c.add_argument("--name", help="substring match on source name")
    c.add_argument("--query", action="append", metavar="ID",
                   help="run a saved query from data/job_finder/queries.json "
                        "(repeatable)")
    c.add_argument("--limit", type=int, help="stop after N sources")
    c.add_argument("--max-details", type=int,
                   default=C.MAX_DETAIL_FETCHES_PER_SOURCE,
                   help="max candidate job links to open per source")
    c.add_argument("--label", help="label stored with the run")
    c.add_argument("--offline", action="store_true",
                   help="use the cache only, no network")
    c.add_argument("--demo", action="store_true",
                   help="crawl the committed demo snapshot")
    c.add_argument("--include-restricted", action="store_true",
                   help="include login and tos_restricted sources (LinkedIn "
                        "still needs .env credentials; the rest stay unfetched)")
    c.add_argument("--quiet", action="store_true")
    c.add_argument("--cache", default=str(DEFAULT_CACHE))
    c.set_defaults(func=cmd_crawl)

    r = sub.add_parser("report", help="render the HTML report")
    r.add_argument("--run", type=int, help="run id for the 'new' flags")
    r.add_argument("--out", default=str(DEFAULT_REPORT))
    r.add_argument("--title", default="Ranked opportunities")
    r.add_argument("--top", type=int, default=C.TOP_N_FOR_HIGHLIGHTS)
    r.add_argument("--limit", type=int, default=400)
    r.add_argument("--show-excluded", action="store_true")
    r.add_argument("--hide-dead", action="store_true",
                   help="drop postings whose link returned 404")
    r.add_argument("--open", action="store_true", help="open in the browser")
    r.set_defaults(func=cmd_report)

    e = sub.add_parser("explain", help="print the arithmetic for one posting")
    e.add_argument("fingerprint", help="fingerprint prefix, or part of the title")
    e.set_defaults(func=cmd_explain)

    s = sub.add_parser("sources", help="list what a crawl would visit")
    s.add_argument("--csv")
    s.add_argument("--country")
    s.add_argument("--category")
    s.add_argument("--priority", type=int)
    s.set_defaults(func=cmd_sources)

    d = sub.add_parser("demo", help="offline run against the committed snapshot")
    d.add_argument("--csv")
    d.add_argument("--countries")
    d.add_argument("--cache", default=str(DEFAULT_CACHE))
    d.set_defaults(func=cmd_demo)

    i = sub.add_parser("import", help="score pages saved by hand from a folder")
    i.add_argument("--dir", required=True, help="folder of saved .html/.txt files")
    i.add_argument("--csv")
    i.add_argument("--label")
    i.set_defaults(func=cmd_import)

    v = sub.add_parser("verify", help="check that posting URLs still resolve")
    v.add_argument("--limit", type=int, help="stop after N links")
    v.add_argument("--max-age", type=int, default=7,
                   help="re-check links older than N days (default 7)")
    v.add_argument("--only-unchecked", action="store_true",
                   help="skip links that were checked before")
    v.add_argument("--verbose", action="store_true")
    v.add_argument("--delay", type=float, default=1.0,
                   help="seconds between requests (default 1.0)")
    v.add_argument("--cache", default=str(DEFAULT_CACHE))
    v.set_defaults(func=cmd_verify)

    q = sub.add_parser("queries", help="list the saved searches")
    q.add_argument("--file", help="default: data/job_finder/queries.json")
    q.add_argument("--verbose", action="store_true", help="show why each exists")
    q.set_defaults(func=cmd_queries)

    t = sub.add_parser("stats", help="what is in the database")
    t.set_defaults(func=cmd_stats)

    rs = sub.add_parser(
        "rescore",
        help="re-score stored postings with the current rules (no crawl)")
    rs.add_argument("--csv", help="registry CSV (default: google_drive/…)")
    rs.set_defaults(func=cmd_rescore)

    cl = sub.add_parser("clear", help="delete all recorded job postings")
    cl.add_argument("--out", default=str(DEFAULT_REPORT),
                    help="update rendered report if present")
    cl.set_defaults(func=cmd_clear)

    ct = sub.add_parser(
        "contact",
        help="who to reach out to at the company behind a job link")
    ct.add_argument("url", nargs="?", help="the job posting URL")
    ct.add_argument("--from-file", help="a file of URLs, one per line")
    ct.add_argument("--api-key",
                    help="RevenueBase key (default: $REVENUEBASE_API_KEY)")
    ct.add_argument("--company", help="override the detected company name")
    ct.add_argument("--country", help="override the detected country")
    ct.add_argument("--city", help="override the detected city")
    ct.add_argument("--title", action="append",
                    help="job-title term to search for, repeatable")
    ct.add_argument("--limit", type=int, default=25,
                    help="how many people to show (default 25)")
    ct.add_argument("--preview", action="store_true",
                    help="spend credits to reveal real emails and LinkedIn URLs")
    ct.add_argument("--json", action="store_true", help="machine-readable output")
    ct.add_argument("--dry-run", action="store_true",
                    help="show the filter that would be sent, then stop")
    ct.add_argument("--out", help="write a CSV here (a directory if several URLs)")
    ct.set_defaults(func=cmd_contact)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
