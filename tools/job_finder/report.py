"""Render the ranked result as one self-contained HTML file.

Constraints that shaped this:

* **No network.** The page must work on a phone, on a train, in a country
  where the CDN is blocked. Every byte of CSS and JS is inline.
* **No build step.** Python writes the file; double-clicking it opens it.
* **Explainable.** Each card can expand into the exact arithmetic that
  produced its score, because a ranking you cannot audit is a horoscope.
* **Readable at 380 px.** The card layout is a single column below 760 px;
  the table of sources collapses into a list.
"""

from __future__ import annotations

import html
import json
from datetime import date, datetime
from pathlib import Path

from . import config as C
from .model import Breakdown
from .dates import four_weeks_ago
from .store import Store

BAND_TEXT = {name: text for name, _, text in C.BANDS}
BAND_FLOOR = {name: floor for name, floor, _ in C.BANDS}


def esc(value) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def _band_counts(rows: list[dict]) -> dict[str, int]:
    out = {name: 0 for name, _, _ in C.BANDS}
    for r in rows:
        out[r.get("band") or "D"] = out.get(r.get("band") or "D", 0) + 1
    return out


def render(db_path: Path, out_path: Path, *, run_id: int | None = None,
           title: str = "Ranked opportunities",
           include_excluded: bool = False, top_n: int = C.TOP_N_FOR_HIGHLIGHTS,
           limit: int = 400, hide_dead: bool = False,
           today: date | None = None) -> Path:
    cutoff = four_weeks_ago(today)
    store = Store(db_path)
    try:
        rows = store.ranked(limit=limit, include_excluded=include_excluded,
                            new_since_run=run_id, posted_on_or_after=cutoff,
                            hidden_languages=("nl", "de"),
                            hide_language_requirements=True)
        if hide_dead:
            # a dead link is a closed vacancy; keep it in the database, out of view
            rows = [r for r in rows if (r.get("link_status") or "") != "gone"]
        excluded_rows = store.ranked(limit=200, include_excluded=True,
                                     new_since_run=run_id, posted_on_or_after=cutoff,
                                     hidden_languages=("nl", "de"),
                                     hide_language_requirements=True)
        excluded_rows = [r for r in excluded_rows if r["excluded"]]
        stats = store.stats()

        highlights = [r for r in rows if not r["excluded"]][:top_n]
        bands = _band_counts(rows + excluded_rows)

        # If every visible posting is a fixture or a committed snapshot, this page
        # is a demonstration and its links are not real vacancies. Say so, loudly,
        # at the top and on every card. This exists because a demo once shipped a
        # fabricated URL that a reader reasonably clicked.
        demo = bool(rows) and all(
            (r.get("discovered_via") or "crawl") in {"fixture", "snapshot"}
            for r in rows)
        fictional = sum(1 for r in rows
                        if (r.get("discovered_via") or "") in {"fixture", "snapshot"})

        health: list[dict] = []
        if run_id:
            health = store.source_health(run_id)
    finally:
        store.close()

    cards_html = [_card(r) for r in rows] if rows else [_empty_state()]

    body = [
        _demo_banner(demo, fictional, len(rows)),
        _header(title, rows, stats, bands, run_id, cutoff),
        _highlight_strip(highlights),
        _filters(rows, stats),
        '<main id="list" class="wrap">',
        *cards_html,
        "</main>",
        _sources_section(health),
        _method_section(),
        _footer(stats),
    ]

    doc = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)}</title>
<style>{CSS}</style>
</head>
<body>
{''.join(body)}
<script>{JS}</script>
</body>
</html>
"""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(doc, encoding="utf-8")
    return out_path


# --------------------------------------------------------------------------- #
# sections
# --------------------------------------------------------------------------- #

def _demo_banner(demo: bool, fictional: int, total: int) -> str:
    """A banner that cannot be missed when the data is not real."""
    if not demo and not fictional:
        return ""
    if demo:
        text = (f"<b>Captured page, not a live crawl.</b> These {total} postings "
                "come from pages saved into this repo, so vacancies may have "
                "closed since. Run <code>jobfinder crawl</code> for current "
                "ones, or <code>jobfinder verify</code> to check the links.")
    else:
        text = (f"<b>{fictional} of {total} postings are invented demo data</b> "
                "and are marked as such. Their links are not real vacancies.")
    return f'''
<div class="banner" role="alert">
  <div class="wrap">{text}</div>
</div>'''


def _header(title, rows, stats, bands, run_id, cutoff) -> str:
    generated = datetime.now().strftime("%d %B %Y, %H:%M")
    new = sum(1 for r in rows if r.get("is_new"))
    chips = "".join(
        f'<span class="chip chip-{name.lower()}">{name} · {bands.get(name, 0)}</span>'
        for name, _, _ in C.BANDS)
    return f"""
<header class="hero">
  <div class="wrap">
    <p class="kicker">Job source registry · {stats['runs']} run(s) since {generated}</p>
    <h1>{esc(title)}</h1>
    <p class="lede">{stats['scored']} postings scored out of 100 on skills,
    seniority, location, language, employer and freshness. {len(rows)} are
    shown here; the top block is what to read first, everything below can be
    filtered. Dutch- and German-language postings and adverts requiring other
    languages beyond English/French are hidden. Postings dated
    before {cutoff.isoformat()} (four weeks / 28 days before this report was
    generated) are hidden, including from excluded
    results. Postings with unknown or unparseable publication dates are hidden
    because their age cannot be verified. Regenerate the report to refresh the cutoff.</p>
    <div class="chips">{chips}</div>
    <div class="statline">
      <div><b>{stats['scored'] - stats['excluded']}</b><span>scored and kept in database</span></div>
      <div><b>{new}</b><span>new this run</span></div>
      <div><b>{stats['excluded']}</b><span>excluded in database</span></div>
      <div><b>{stats['runs']}</b><span>runs recorded</span></div>
    </div>
  </div>
</header>"""


def _highlight_strip(highlights) -> str:
    if not highlights:
        return ""
    def one(r: dict) -> str:
        via = r.get("discovered_via") or "crawl"
        fictional = via == "fixture"
        tag = "div" if fictional else "a"
        attrs = ("" if fictional
                 else f'href="{esc(r["url"])}" target="_blank" rel="noopener"')
        note = (" · inventoried demo data" if fictional
                else " · captured page" if via == "snapshot" else "")
        return f'''
    <{tag} class="hi{" hi-demo" if fictional else ""}" {attrs}>
      <span class="hi-score">{r['total']}</span>
      <span class="hi-body">
        <span class="hi-title">{esc(r['title'])}</span>
        <span class="hi-meta">{esc(r['employer'])} · {esc(r['country'])}{note}</span>
      </span>
    </{tag}>'''

    cards = "".join(one(r) for r in highlights[:6])
    return f"""
<section class="wrap highlights">
  <h2>Start here</h2>
  <div class="hi-grid">{cards}</div>
</section>"""


def _empty_state() -> str:
    return """
<div class="empty-state">
  <h3>No recorded job postings</h3>
  <p>No postings match the current report filters. Run
  <code>python3 tools/jobfinder.py crawl --countries BE,LU</code> to fetch and
  verify fresh job postings.</p>
</div>"""


def _filters(rows, stats) -> str:
    countries = sorted({r["country"] for r in rows if r["country"]})
    bands = [b for b, _, _ in C.BANDS]
    opts = "".join(f'<option value="{esc(c)}">{esc(c)}</option>' for c in countries)
    bopts = "".join(f'<option value="{b}">Band {b}</option>' for b in bands)
    total_recorded = int(stats.get("postings") or 0)
    disabled = " disabled" if total_recorded == 0 else ""
    return f"""
<section class="wrap controls">
  <input id="q" type="search" placeholder="Filter by title, employer or keyword…"
         aria-label="Filter postings">
  <select id="country" aria-label="Country"><option value="">All countries</option>{opts}</select>
  <select id="band" aria-label="Band"><option value="">All bands</option>{bopts}</select>
  <label class="toggle"><input type="checkbox" id="newonly"> New this run</label>
  <label class="toggle"><input type="checkbox" id="excl"> Show excluded</label>
  <span id="count" class="count"></span>
  <button type="button" id="clear-all" class="btn-danger"
          data-total="{total_recorded}"{disabled}>Delete recorded postings ({total_recorded})</button>
</section>"""


def _description_html(r: dict) -> tuple[str, str]:
    """Return (short inline excerpt HTML, expandable full content HTML)."""
    import re
    raw = (r.get("description") or "").strip()
    if not raw:
        return "", ""
    compact = re.sub(r"\s+", " ", raw).strip()
    if len(compact) <= 240:
        return f'<p class="excerpt">{esc(compact)}</p>', ""
    cut = compact[:240].rsplit(" ", 1)[0] + "…"
    excerpt = f'<p class="excerpt">{esc(cut)}</p>'
    full = (f'<details class="desc-details"><summary>Job content</summary>'
            f'<pre class="audit job-content">{esc(raw[:4000])}</pre></details>')
    return excerpt, full


def _card(r: dict) -> str:
    band = (r.get("band") or "D").lower()
    matched = [m for m in _load_json(r.get("matched"), []) if "keyword" in m]
    reasons = _load_json(r.get("reasons"), [])
    reasons = [x for x in reasons if isinstance(x, str)]
    kw = " · ".join(m["keyword"] for m in matched[:5]) or "no keyword hit"
    age = _age(r.get("posted"))
    meta = [esc(r.get("employer") or "employer unknown"), esc(r.get("country") or "?")]
    if r.get("location"):
        meta.append(esc(r["location"]))
    meta.append(esc(age or "posting date unknown"))
    if r.get("salary"):
        meta.append(esc(r["salary"]))

    badge = ""
    via = r.get("discovered_via") or "crawl"
    if via == "fixture":
        badge += '<span class="badge demo">Demo data · invented posting</span>'
    elif via == "snapshot":
        badge += ('<span class="badge demo">Demo data · real posting, '
                  'captured page</span>')
    elif via == "import":
        badge += '<span class="badge soft">Imported from a saved page</span>'

    link_badge = ""
    status = r.get("link_status") or ""
    if status == "gone":
        link_badge = '<span class="badge off">Link is dead (404)</span>'
    elif status == "redirect":
        link_badge = '<span class="badge soft">Link redirects</span>'

    if r.get("is_new"):
        badge += '<span class="badge new">New</span>'
    if r.get("excluded"):
        badge += '<span class="badge off">Excluded · %s</span>' % esc(
            r.get("exclude_reason", ""))
    if r.get("adapter") == "single":
        badge += '<span class="badge soft">Title read from page heading</span>'
    badge += link_badge

    bars = _bars(r, matched)
    excerpt_html, full_desc_html = _description_html(r)
    fp = esc(r.get("fingerprint") or "")
    del_btn = (f'<button type="button" class="btn-del-one" data-fp="{fp}" '
               f'title="Delete this posting">Delete</button>' if fp else "")
    searchable = " ".join([
        r.get("title", ""),
        r.get("employer") or "",
        kw,
        (r.get("description") or "")[:600],
    ]).lower()

    return f"""
<article class="card band-{band}" data-fp="{fp}" data-country="{esc(r.get('country'))}"
         data-band="{esc(r.get('band'))}" data-new="{1 if r.get('is_new') else 0}"
         data-excluded="{1 if r.get('excluded') else 0}"
         data-text="{esc(searchable)}">
  <div class="score"><b>{r.get('total', 0)}</b><span>/100</span></div>
  <div class="body">
    <h3>{_title_html(r)}</h3>
    <p class="meta">{' · '.join(meta)}</p>
    <p class="kw">{esc(kw)}</p>
    {excerpt_html}
    <p class="verdict">{esc(BAND_TEXT.get(r.get('band'), ''))}{badge}{del_btn}</p>
    <div class="expanders">
      {full_desc_html}
      <details><summary>Why this score</summary>
        <div class="bars">{bars}</div>
        <pre class="audit">{esc(chr(10).join(reasons))}</pre>
      </details>
    </div>
  </div>
</article>"""


def _title_html(r: dict) -> str:
    """The title, as a link unless the URL was never real, or is now dead.

    A snapshot keeps its link: it points at a page that existed. A fixture does
    not, because nobody has ever seen that URL.
    """
    title = esc(r.get("title"))
    via = r.get("discovered_via") or "crawl"
    if via == "fixture" or not r.get("url"):
        return title
    if (r.get("link_status") or "") == "gone":
        return title
    return (f'<a href="{esc(r["url"])}" target="_blank" rel="noopener">'
            f'{title}</a>')


def _bars(r, matched) -> str:
    parts = [
        ("Keywords", r.get("s_keyword", 0), C.MAX_KEYWORD),
        ("Seniority", r.get("s_seniority", 0), C.MAX_SENIORITY),
        ("Location", r.get("s_geography", 0), C.MAX_GEOGRAPHY),
        ("Employer", r.get("s_employer", 0), C.MAX_EMPLOYER),
        ("Language", r.get("s_language", 0), C.MAX_LANGUAGE),
        ("Freshness", r.get("s_freshness", 0), C.MAX_FRESHNESS),
        ("Penalties", r.get("s_penalties", 0), 25),
    ]
    out = []
    for label, value, ceiling in parts:
        value = int(value or 0)
        pct = max(0, min(100, round(100 * value / ceiling)))
        cls = "neg" if value < 0 else "pos"
        out.append(
            f'<div class="bar"><span class="lbl">{esc(label)}</span>'
            f'<span class="track"><i class="{cls}" style="width:{pct}%"></i></span>'
            f'<span class="val">{value:+d}</span></div>')
    return "".join(out)


def _sources_section(health: list[dict]) -> str:
    if not health:
        return ""
    ok = sum(1 for h in health if not h.get("error"))
    rows = "".join(
        f'<tr class="{"bad" if h.get("error") else ""}">'
        f'<td>{esc(h.get("name"))}</td>'
        f'<td>{esc(h.get("adapter") or "—")}</td>'
        f'<td>{h.get("postings", 0)}</td>'
        f'<td>{esc(h.get("error") or "ok")}</td></tr>'
        for h in health)
    return f"""
<section class="wrap sources">
  <h2>Sources this run <small>{ok} of {len(health)} answered</small></h2>
  <p class="note">A source that errors is not a dead end, it is a note to check
  by hand. “robots.txt disallows” means the website’s crawler rules prohibit
  automated access to that URL, so the finder skips it. This is not a closed
  vacancy or a problem with your setup. You can open the site manually in your
  browser; the finder does not bypass the restriction.</p>
  <div class="tablewrap"><table>
    <thead><tr><th>Source</th><th>Adapter</th><th>Postings</th><th>Result</th></tr></thead>
    <tbody>{rows}</tbody>
  </table></div>
</section>"""


def _method_section() -> str:
    rows = "".join(
        f"<tr><td>{esc(label)}</td><td>{mx}</td><td>{esc(why)}</td></tr>"
        for label, mx, why in [
            ("Keyword relevance", C.MAX_KEYWORD,
             "CV and degree keywords, weighted 3/2/1, with diminishing returns "
             "and a bonus when a core term is in the job title"),
            ("Seniority fit", C.MAX_SENIORITY,
             "graduate level scores highest, senior and executive are negative"),
            ("Location", C.MAX_GEOGRAPHY,
             "Belgium 15, Luxembourg 13, Switzerland 11, UAE 10, Australia and "
             "New Zealand 9, remote 12"),
            ("Language", C.MAX_LANGUAGE,
             "English and French 10; Dutch and German adverts are hidden"),
            ("Employer type", C.MAX_EMPLOYER,
             "small consultancies and energy or water utilities score highest"),
            ("Freshness", C.MAX_FRESHNESS,
             "age-based points; adverts older than 28 days are hidden"),
            ("Penalties", -25,
             "unpaid, commission-only, senior wording, fluent Dutch or German, "
             "deadline passed"),
        ])
    return f"""
<section class="wrap method">
  <h2>How the number is made</h2>
  <p class="note">Additive, out of 100, clamped at zero. Nothing is hidden:
  open any card and the arithmetic is printed for that posting.
  Full write-up in <code>docs/SCORING.md</code>.</p>
  <div class="tablewrap"><table>
    <thead><tr><th>Component</th><th>Max</th><th>Rule</th></tr></thead>
    <tbody>{rows}</tbody>
  </table></div>
  <p class="note">Excluded, not merely down-ranked: executive roles, anything
  asking for more than five years, commission-only work, and passed deadlines.
  Exclusions can be shown with the toggle above.</p>
</section>"""


def _footer(stats) -> str:
    return f"""
<footer class="wrap">
  <p>Generated {datetime.now():%d %B %Y at %H:%M} by
  <code>tools/job_finder</code>. {stats['postings']} postings in the database,
  {stats['scored']} scored. Scores are advice, not verdicts: read the posting
  before deciding.</p>
</footer>"""


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #

def _load_json(raw, fallback):
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return fallback


def _age(posted) -> str:
    if not posted:
        return ""
    try:
        d = date.fromisoformat(posted)
    except ValueError:
        return ""
    days = (date.today() - d).days
    if days <= 0:
        return "posted today"
    if days == 1:
        return "posted yesterday"
    if days < 30:
        return f"posted {days} days ago"
    return f"posted {days // 30} month(s) ago"


# --------------------------------------------------------------------------- #
# CSS and JS, inline by design
# --------------------------------------------------------------------------- #

CSS = """
:root{
  --ink:#14171c; --ink-soft:#5b6270; --line:#e3e6ec; --bg:#f6f7f9;
  --card:#fff; --a:#0f9d6b; --b:#2f7ed8; --c:#c08a17; --d:#8b8f98;
  --neg:#c2453f; --accent:#12324f;
}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--ink);
  font:16px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Inter,Roboto,
  "Helvetica Neue",Arial,sans-serif}
.wrap{max-width:1080px;margin:0 auto;padding:0 20px}
a{color:inherit}
h1,h2,h3{line-height:1.2;margin:0}
small{font-weight:400;color:var(--ink-soft)}

.hero{background:var(--accent);color:#fff;padding:40px 0 30px}
.kicker{text-transform:uppercase;letter-spacing:.12em;font-size:11px;
  opacity:.72;margin:0 0 10px}
.hero h1{font-size:clamp(26px,4.4vw,40px);letter-spacing:-.02em}
.lede{max-width:62ch;opacity:.86;margin:12px 0 18px}
.chips{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:22px}
.chip{font-size:12px;padding:4px 10px;border-radius:999px;background:#ffffff17;
  border:1px solid #ffffff2e}
.statline{display:flex;gap:26px;flex-wrap:wrap;
  border-top:1px solid #ffffff24;padding-top:16px}
.statline div{display:flex;flex-direction:column}
.statline b{font-size:22px}
.statline span{font-size:12px;opacity:.7}

.highlights{padding:34px 0 6px}
.highlights h2{font-size:15px;text-transform:uppercase;letter-spacing:.1em;
  color:var(--ink-soft);margin-bottom:14px}
.hi-grid{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(230px,1fr))}
.hi{display:flex;gap:12px;align-items:center;background:var(--card);
  border:1px solid var(--line);border-radius:12px;padding:12px 14px;
  text-decoration:none;transition:transform .12s ease, box-shadow .12s ease}
.hi:hover{transform:translateY(-2px);box-shadow:0 6px 18px #14171c14}
.hi-score{font-weight:700;font-size:20px;color:var(--a);min-width:38px}
.hi-body{display:flex;flex-direction:column;min-width:0}
.hi-title{font-weight:600;font-size:14px;overflow:hidden;text-overflow:ellipsis;
  white-space:nowrap}
.hi-meta{font-size:12px;color:var(--ink-soft);overflow:hidden;
  text-overflow:ellipsis;white-space:nowrap}

.controls{display:flex;flex-wrap:wrap;gap:10px;align-items:center;
  padding:26px 20px 18px;position:sticky;top:0;background:var(--bg);
  z-index:5;border-bottom:1px solid var(--line)}
.controls input[type=search]{flex:1 1 260px;min-width:0}
.controls input,.controls select{font:inherit;padding:9px 12px;border-radius:9px;
  border:1px solid var(--line);background:#fff;color:var(--ink)}
.toggle{display:flex;gap:6px;align-items:center;font-size:14px;color:var(--ink-soft)}
.count{font-size:13px;color:var(--ink-soft);margin-left:auto}

.card{display:flex;gap:18px;background:var(--card);border:1px solid var(--line);
  border-left:4px solid var(--d);border-radius:12px;padding:16px 18px;
  margin:12px 0;transition:box-shadow .12s ease}
.card:hover{box-shadow:0 4px 16px #14171c0f}
.card.band-a{border-left-color:var(--a)}
.card.band-b{border-left-color:var(--b)}
.card.band-c{border-left-color:var(--c)}
.card.off{opacity:.6}
.score{min-width:64px;text-align:center;display:flex;flex-direction:column;
  justify-content:center}
.score b{font-size:26px;letter-spacing:-.02em}
.score span{font-size:11px;color:var(--ink-soft)}
.body{min-width:0;flex:1}
.card h3{font-size:17px;font-weight:650}
.card h3 a{text-decoration:none}
.card h3 a:hover{text-decoration:underline}
.meta{margin:4px 0 6px;font-size:13px;color:var(--ink-soft)}
.kw{margin:0;font-size:12px;color:var(--a);font-weight:600}
.excerpt{margin:7px 0 0;font-size:13.5px;line-height:1.48;color:#2c323d}
.verdict{margin:8px 0 0;font-size:13px;display:flex;gap:8px;flex-wrap:wrap;
  align-items:center}
.badge{font-size:11px;padding:2px 8px;border-radius:999px;background:var(--bg);
  border:1px solid var(--line);color:var(--ink-soft)}
.badge.new{background:#0f9d6b1a;border-color:#0f9d6b55;color:#0b7a53;font-weight:600}
.badge.off{background:#c2453f14;border-color:#c2453f44;color:#a4342f}
.btn-danger{font:inherit;font-size:13px;font-weight:600;padding:8px 13px;
  border-radius:9px;border:1px solid #c2453f66;background:#fff5f4;
  color:#a4342f;cursor:pointer;transition:background .12s ease,border-color .12s ease}
.btn-danger:hover:not(:disabled){background:#c2453f;border-color:#c2453f;color:#fff}
.btn-danger:disabled{opacity:.45;cursor:not-allowed}
.btn-del-one{margin-left:auto;font:inherit;font-size:11px;padding:2px 8px;
  border-radius:6px;border:1px solid var(--line);background:#fff;
  color:var(--ink-soft);cursor:pointer}
.btn-del-one:hover{border-color:#c2453f88;color:#a4342f;background:#fff5f4}
.empty-state{background:var(--card);border:1px dashed var(--line);
  border-radius:12px;padding:28px 24px;margin:18px 0;color:var(--ink-soft)}
.empty-state h3{color:var(--ink);margin-bottom:6px;font-size:17px}
.empty-state p{margin:0;font-size:14px}
.expanders{display:flex;flex-direction:column;gap:4px}
.job-content{max-height:320px;overflow-y:auto;color:#2c323d}

details{margin-top:8px}
summary{cursor:pointer;font-size:13px;color:var(--ink-soft)}
.bars{display:grid;gap:5px;margin:12px 0 8px}
.bar{display:grid;grid-template-columns:96px 1fr 40px;gap:10px;
  align-items:center;font-size:12px}
.bar .lbl{color:var(--ink-soft)}
.bar .track{background:var(--bg);border-radius:4px;height:8px;overflow:hidden}
.bar i{display:block;height:100%;border-radius:4px;background:var(--b)}
.bar i.neg{background:var(--neg)}
.bar .val{text-align:right;font-variant-numeric:tabular-nums}
.audit{background:var(--bg);border:1px solid var(--line);border-radius:8px;
  padding:10px 12px;font-size:12px;line-height:1.55;overflow-x:auto;
  white-space:pre-wrap;color:var(--ink-soft)}

.sources,.method{padding:34px 0}
.sources h2,.method h2{font-size:18px;margin-bottom:6px}
.note{font-size:13px;color:var(--ink-soft);max-width:70ch}
.tablewrap{overflow-x:auto;margin-top:12px}
table{border-collapse:collapse;width:100%;font-size:13px;background:#fff;
  border:1px solid var(--line);border-radius:10px}
th,td{text-align:left;padding:8px 12px;border-bottom:1px solid var(--line)}
th{font-size:11px;text-transform:uppercase;letter-spacing:.08em;
  color:var(--ink-soft);font-weight:600}
tr.bad td{background:#c2453f0a}
footer{padding:30px 20px 60px;font-size:12px;color:var(--ink-soft)}
code{background:#00000008;padding:1px 5px;border-radius:4px;font-size:.92em}
.hide{display:none !important}

.banner{background:#7a2c17;color:#fff;padding:12px 0;font-size:14px;line-height:1.45}
.banner code{background:#ffffff26;color:#fff}
.banner b{letter-spacing:.01em}
.badge.demo{background:#7a2c1714;border-color:#7a2c1755;color:#7a2c17;font-weight:600}
.hi.hi-demo{background:#fdf6f4;border-style:dashed}

@media (max-width:760px){
  .hero{padding:28px 0 22px}
  .card{flex-direction:row;gap:12px;padding:14px}
  .score{min-width:50px}
  .score b{font-size:21px}
  .controls{position:static;padding:18px 20px}
  .count{margin-left:0}
  .bar{grid-template-columns:80px 1fr 34px}
}
@media print{
  .controls,.highlight-strip,.btn-del-one{display:none}
  .card{break-inside:avoid;box-shadow:none}
}
"""

JS = """
(function(){
  const q=document.getElementById('q'),
        c=document.getElementById('country'),
        b=document.getElementById('band'),
        n=document.getElementById('newonly'),
        e=document.getElementById('excl'),
        clearBtn=document.getElementById('clear-all'),
        count=document.getElementById('count');
  let cards=[...document.querySelectorAll('.card')];

  function apply(){
    const term=q.value.trim().toLowerCase();
    let shown=0;
    cards.forEach(card=>{
      const okText=!term||card.dataset.text.includes(term);
      const okC=!c.value||card.dataset.country===c.value;
      const okB=!b.value||card.dataset.band===b.value;
      const okN=!n.checked||card.dataset.new==='1';
      const okE=e.checked||card.dataset.excluded!=='1';
      const vis=okText&&okC&&okB&&okN&&okE;
      card.classList.toggle('hide',!vis);
      if(vis) shown++;
    });
    count.textContent=shown+' shown';
  }
  [q,c,b,n,e].forEach(el=>{
    el.addEventListener(el.tagName==='INPUT'&&el.type==='checkbox'?'change':'input',apply);
    el.addEventListener('change',apply);
  });

  function serverHint(){
    alert('Start the report server to delete recorded postings from the database:\\n\\npython3 tools/serve_report.py --port 8899\\n\\n(or run: python3 tools/jobfinder.py clear)');
  }

  if(clearBtn){
    clearBtn.addEventListener('click',async function(){
      if(window.location.protocol==='file:'){ serverHint(); return; }
      const total=clearBtn.dataset.total||'all';
      if(!window.confirm('Delete all '+total+' recorded job postings from the database? This cannot be undone.')) return;
      clearBtn.disabled=true;
      const prev=clearBtn.textContent;
      clearBtn.textContent='Deleting…';
      try{
        const res=await fetch('/api/postings/clear',{
          method:'POST',
          headers:{'Accept':'application/json'}
        });
        if(!res.ok) throw new Error('HTTP '+res.status);
        window.location.reload();
      }catch(err){
        clearBtn.disabled=false;
        clearBtn.textContent=prev;
        serverHint();
      }
    });
  }

  document.addEventListener('click',async function(ev){
    const btn=ev.target.closest('.btn-del-one');
    if(!btn) return;
    if(window.location.protocol==='file:'){ serverHint(); return; }
    const fp=btn.dataset.fp;
    if(!fp) return;
    btn.disabled=true;
    try{
      const res=await fetch('/api/postings/delete',{
        method:'POST',
        headers:{'Content-Type':'application/json','Accept':'application/json'},
        body:JSON.stringify({fingerprint:fp})
      });
      if(!res.ok) throw new Error('HTTP '+res.status);
      const card=btn.closest('.card');
      if(card){
        card.remove();
        cards=cards.filter(x=>x!==card);
      }
      if(clearBtn){
        const next=Math.max(0,(parseInt(clearBtn.dataset.total||'1',10)||1)-1);
        clearBtn.dataset.total=String(next);
        clearBtn.textContent='Delete recorded postings ('+next+')';
        if(next===0) clearBtn.disabled=true;
      }
      apply();
    }catch(err){
      btn.disabled=false;
      serverHint();
    }
  });

  apply();
})();
"""
