# The job finder

Reads `google_drive/job_sources_registry.csv`, visits the sources, scores every
posting it finds, and writes one HTML page with the best ones at the top.

**Python 3.9+, standard library only.** No `pip install` and no API key.
The whole thing is about 7,000 lines across nineteen small modules. The one
optional extra is LinkedIn: it runs only when `.env` carries your own
credentials (see "LinkedIn, opt-in").

---

## Updating listing URLs from a CSV

The crawler already fetches `listing_url` in preference to a source's root
`url`. Careers-page discovery is used only when no listing URL is supplied.
Import the filled CSV once, then rebuild the registry:

```bash
python3 tools/sync_listings.py google_drive/job_sources_registry_filled.csv
python3 tools/build_job_sources_csv.py --check
python3 tools/build_job_sources_csv.py
python3 tools/jobfinder.py sources --country BE --category company
python3 tools/jobfinder.py crawl --countries BE --categories company --limit 5
```

`sync_listings.py` accepts a full registry or a minimal `id,listing_url` CSV
(UTF-8, with or without BOM). It matches stable registry IDs, not row order or
company names, and saves the URLs to **`data/job_finder/listings.csv`**, a tracked
build input. Every normal rebuild merges that file, so the imported URLs also
survive a fresh checkout. Import again whenever your CSV changes. Partial
imports update only nonempty URLs; blank cells do not erase existing values.
Duplicate IDs, unknown IDs and malformed URLs fail the import before writing.

The imported URL takes precedence over a listing defined in Python. Other
columns in the imported CSV do not change the Python registry metadata.
Keyword search shortcuts are preserved but remain scoring rows, not crawl
targets. Restricted-domain links are also preserved for manual use; the fetcher
still refuses Indeed, Glassdoor and Google Jobs unconditionally, and LinkedIn
until `.env` carries credentials (see "LinkedIn, opt-in"). A filled URL is not
a guarantee that a page exists, permits crawling or can be parsed.

For a one-off build without updating the tracked input:

```bash
python3 tools/build_job_sources_csv.py --listings /path/to/new.csv
```

That override lasts only for this build; use `sync_listings.py` for persistent
updates. Alternatively, use a complete CSV directly, without rebuilding:

```bash
python3 tools/jobfinder.py crawl --csv /path/to/new.csv --countries BE --limit 5
```

## Language and four-week posting-date filters

Every generated report hides Dutch- and German-language postings, even under
"Show excluded". It checks the posting text, falling back to the saved language
label when the text is inconclusive.

Separately, adverts requiring recognised languages outside English/French are
hidden, even if the advert itself is in English. For example, "Greek & English
Speaking" in a title or "Excellent written and verbal English and Greek" in the
requirements excludes the job. Greek, Spanish, Arabic, Italian and other common
language names (including several French aliases) are recognised. Optional
skills, explicit negations and accepted English/French alternatives are retained.
This is a vocabulary-based heuristic, not a guarantee for every possible wording
or language. Both language checks apply to stored descriptions before the report
limit, without a manual rescore. New crawls also record scoring exclusions.

Reports show only listings with a usable publication date **within the last four
weeks (28 days)**. Exactly 28 days old is included; older, missing and unparseable
dates are hidden, including in excluded results and highlights. For example, on
3 December 2026 the cutoff is 5 November, not a calendar month earlier.

The date extractor reads JobPosting `datePosted`, article publication metadata,
article `datePublished`, explicitly marked publication `<time>` elements, labelled
posting dates, and standalone full dates immediately after a job heading (such
as `Aug 1, 2023`). Modification dates, deadlines and footer dates do not establish
a new publication date. Recrawl to extract dates missing from older saved rows;
regenerating a report cannot retrieve metadata that was never stored. Some feeds
still supply approximate dates; verify questionable dates on the source page.

These are report filters, not destructive deletions: old and undated postings
remain in the database for history. Database-wide totals and crawl counts can
therefore include hidden jobs. Regenerate the report to apply current filters
even without another crawl. The same rules apply to imports and demo snapshots,
which can eventually yield an empty report.

### What “robots.txt disallows” means

The website publishes crawler-access rules in `/robots.txt`. This message means
those rules prohibit automated access to the requested URL, so the finder skips
it rather than bypassing the restriction. It does not mean the vacancy is closed
or that your setup is broken. Open the source manually in your browser to check
its vacancies.

## The shortest path

```bash
# 0. generate the registry from the tracked sources and listing URLs
python3 tools/build_job_sources_csv.py

# 1. a working example, no network: uses the two committed snapshots
python3 tools/jobfinder.py demo
python3 tools/jobfinder.py report --run 1 --open

# 2. the real thing, Belgium and Luxembourg job boards
python3 tools/jobfinder.py crawl --countries BE,LU --categories job_board
python3 tools/jobfinder.py report --run 1 --open

# 3. keep it fresh: run 2 shows what is new since run 1
python3 tools/jobfinder.py crawl --countries BE,LU
python3 tools/jobfinder.py report --run 2
```

`report` without `--run` uses the latest run.

---

## What it actually does

```
registry CSV ──► plan ──► fetch (cached, 1 req/host/1.5 s) ──► adapters
                                                                  │
      HTML report ◄── SQLite (dedupe + history) ◄── score out of 100 ┘
```

1. **Plan.** The registry has 827 sources. A run takes a subset: by country, by
   category, by priority. Indeed, Glassdoor and Google Jobs are filtered out at
   load, because their terms forbid it. LinkedIn is filtered out too — until
   `.env` carries credentials, in which case it is crawled as the account
   owner (see "LinkedIn, opt-in" below).
2. **Fetch.** Polite by construction: a real User-Agent naming the tool, one
   request per host at a time with a 1.5 second gap, `robots.txt` obeyed,
   responses cached on disk for 12 hours. (Authenticated LinkedIn requests
   are the documented exception on both the User-Agent and `robots.txt`;
   see "LinkedIn, opt-in".)
3. **Parse.** Four adapters, tried in order:

   | adapter | when it fires | what it gives |
   | --- | --- | --- |
   | `jsonld` | the page embeds schema.org `JobPosting` | title, employer, town, dates, full description. The best case, and most ATS platforms do this. |
   | `eurobrussels` | anchors contain `/job_display/` | the card structure of that board, employer and town included |
   | `links` | posting-shaped anchors, multi-line cards, or CTA buttons pointing to job-detail slugs | candidate title and URL, then followed and verified on the detail page |
   | `single` | a direct job URL or careers page with one verified role | `<h1>` / `<h2>` / `<title>` and verified job body text |
   | `eightfold` | Eightfold AI PCSX shell (`?domain=` / `pcsxConfig`) | `/api/pcsx/search` + `/api/pcsx/position_details` JSON with full descriptions |
   | `sitemal-xml` | SAP SuccessFactors RMK widget shell (`rmkcdn.successfactors.com` / `/go/...`) | `/sitemal.xml` job feed filtered by brand/country, verified on each SSR `/job/...` detail page |

   For link-based listings (`links`, `eurobrussels`, `untalent`, `eu-careers`,
   or JSON-LD stubs without a body), `crawl` ranks candidates by keyword,
   target geography and junior/intern fit first, then opens up to
   `--max-details` (default 25) candidate URLs per source and checks the
   destination page for `schema.org/JobPosting` or real job-posting structure
   (role/responsibilities, profile/requirements, contract/offer, and
   application instructions in EN/FR/NL/DE). Official structured endpoints are
   supported out of the box without a headless browser:
   - **EU Institutions & Agencies**: official EU Careers RSS (`/node/244/rss_en`)
     and HTML portal (`/jobs_en`), Council of the EU, Committee of the Regions,
     EEAS, EEA, and EuroBrussels `eu_institutions` (with EU Staff Regulations
     grade detection: `AD 5`, `FG IV`, `AST 1–3`, Blue Book/Schuman traineeships
     vs `AD 8+` senior / `AD 12+` director).
   - **United Nations & International Organisations**: official UN Careers
     Inspira RSS (`/jobfeed?language=en`), `robots.txt`-compliant UNTalent SSR
     feeds (Belgium/Brussels, European environment, global environment
     internships, UNEP, UNDP, FAO, UNOPS, WFP, UNV), UNICEF PageUp, and UNFCCC
     Bonn notices (with UN Common System grade detection: `I-1`, `P-1/P-2`,
     `NO-A/B`, `JPO`, `IPSA-6–8` vs `P-4+` / `D-1/D-2`).
   - **Enterprise ATS & Career APIs**: Eightfold AI PCSX, SAP SuccessFactors
     RMK `/sitemal.xml` (`.com` & `.eu`), Recruitee (`/api/offers/`),
     Jibe/iCIMS (`/api/jobs`), Greenhouse (`/v1/boards/<slug>/jobs`),
     Workday CXS (POST `/wday/cxs/{tenant}/{site}/jobs`, descriptions from
     each job's `application/json` detail), Remotive, RemoteOK, and XML
     vacancy sitemaps (`/sitemap/vacancies`).

   `jobfinder.py` automatically rebuilds `google_drive/job_sources_registry.csv`
   whenever `data/job_finder/listings.csv` or `data/job_sources/*.py` is newer,
   and `--countries BE` automatically includes EU & UN international
   institution portals alongside Belgian sources (or use `--countries EU`,
   `--countries UN`, or `--query eu-careers-all --query un-careers-feed`).
4. **Deduplicate.** Fingerprint is title + employer + country, folded for
   accents. Not the URL: the same job is routinely published at three URLs.
5. **Score.** See [SCORING.md](SCORING.md). Additive out of 100, with the
   arithmetic stored per posting.
6. **Report.** One self-contained HTML file. No CDN, no build step, works
   offline, readable on a phone.

---

## Queries: which search to run, not just which site

The registry says which sites exist. A board with filters has many searches
inside it, and each is a different question: "environment" and "0-2 years
experience" return different postings with different scoring context.

`data/job_finder/queries.json` is the list of saved searches:

```json
{
  "id": "eurobrussels-energy",
  "board": "EuroBrussels",
  "label": "Energy jobs",
  "url": "https://www.eurobrussels.com/jobs/energy",
  "country": "BE",
  "language": "en",
  "sector": "energy",
  "why": "clean energy, renewables, efficiency and Fit for 55 files"
}
```

`country`, `language` and `sector` are what a posting inherits when the page
does not say, and they feed the location and employer components of the score.
Without them, a listing found under `/jobs/energy` scores as an unknown
employer in an unknown country.

```bash
python3 tools/jobfinder.py queries --verbose        # what is saved
python3 tools/jobfinder.py crawl --query energy --query internships
```

Overlapping queries are fine and expected: the same vacancy appears under
several filters, and the fingerprint collapses them, keeping the copy that was
scored first.

---

## LinkedIn, opt-in through `.env`

LinkedIn is a registry source like any other — `login_required`, on the
GLOBAL row and on the Belgium and Luxembourg keyword-search rows — and it
stays out of every run until credentials exist. The whole policy lives in
one place, `tools/job_finder/auth.py`, and every layer asks it the same
question, so the planner, the fetcher and the CLI can never disagree:

| layer | without `.env` credentials | with credentials |
| --- | --- | --- |
| planner (`registry.select`) | LinkedIn rows skipped; a note is printed when they were in scope | selected like any board, `L` flag in `sources` |
| fetcher (`fetch.get`) | `refused: LinkedIn needs credentials …`, no request made | sent with your session cookie |
| `crawl --query linkedin-…` | stops **before the first request**, with instructions | runs |
| `verify` | link counts as `error`, no request made | HEAD with the session |

Setting it up:

```bash
cp .env.example .env        # then fill it in; .env is git-ignored
```

Three credential styles, in order of robustness (details in `.env.example`):

1. **`LINKEDIN_LI_AT`** — the session cookie copied from your own browser
   (DevTools → Application → Cookies → linkedin.com). Recommended: it
   survives the longest and never triggers a captcha.
2. **`LINKEDIN_COOKIE`** — the whole `Cookie` request header pasted at once.
3. **`LINKEDIN_EMAIL` + `LINKEDIN_PASSWORD`** — a real login, once per
   process. LinkedIn answers a new machine with a captcha often enough that
   the crawler detects it, says so, and points you at style 1.

Real environment variables win over the file, nothing secret is ever
logged or stored, and without credentials nothing at all changes: the
default clone behaves exactly as it did before `.env.example` existed.

Once configured:

- **Saved searches.** `data/job_finder/queries.json` carries four LinkedIn
  queries, each marked `"access": "login_required"`:

  | id | what it runs |
  | --- | --- |
  | `linkedin-belgium-sustainability` | `keywords=sustainability`, Belgium |
  | `linkedin-belgium-entry-level` | `keywords=environment ESG`, Belgium, entry-level filter (`f_E=2`) |
  | `linkedin-brussels-internships` | `keywords=sustainability internship`, Brussels, internship filter (`f_E=1`) |
  | `linkedin-luxembourg-sustainability` | `keywords=sustainability`, Luxembourg |

  ```bash
  python3 tools/jobfinder.py crawl --query linkedin-belgium-sustainability
  ```

- **Registry rows.** `--countries BE` now includes the Belgium row (and
  `--countries LU` the Luxembourg one), and the ~130 company rows whose
  imported `listing_url` is a LinkedIn keyword search become crawl targets
  too — same delay, same scoring, same report.

- **Parsing.** Search-result cards are read from the raw markup by a
  dedicated branch in `adapters.extract_postings`, because the generic
  reader cannot see them: LinkedIn's full-card links are empty overlays
  with no text, and the card structure lives in class names. Each
  `/jobs/view/…` detail page is then opened and verified exactly like any
  other candidate link — LinkedIn embeds `schema.org/JobPosting` there — so
  a LinkedIn posting scores with its real description, dates and employer,
  not just a card title. Duplicate cards collapse on the job id, and
  `refId`/`trackingId` are stripped so one job has one URL.

- **Manners.** Everything else still applies: one request per 1.5 s per
  host, at most `--max-details` (default 25) detail pages per source, a 12 h
  cache. Two deliberate differences, both only ever active with
  credentials: authenticated LinkedIn traffic carries a browser User-Agent
  (the site rejects tool-branded ones outright) and skips the `robots.txt`
  gate (it is the account holder reading their own job search, not an
  anonymous harvest). An authwall or login bounce comes back as HTTP 200,
  so the fetcher detects it by URL and page markers, reports
  `linkedin: session rejected (authwall) — refresh LINKEDIN_LI_AT in .env`,
  and never caches it — a stale authwall must not shadow a later good
  fetch.

Indeed, Glassdoor and Google Jobs remain refused unconditionally: no
credential changes that.

## Commands

| command | what it does |
| --- | --- |
| `crawl` | fetch sources, score, store. `--countries BE,LU`, `--categories job_board,company`, `--priorities 1`, `--limit N`, `--offline`, `--query ID` |
| `queries` | list the saved searches in `data/job_finder/queries.json` |
| `demo` | offline run against the two committed snapshots |
| `import` | score pages you saved by hand: `--dir ~/Downloads/jobs` |
| `report` | write `out/opportunities.html`. `--run N`, `--show-excluded`, `--hide-dead`, `--open` |
| `verify` | HEAD every posting URL and record ok / redirect / gone / error. `--limit N`, `--max-age 7`, `--only-unchecked` |
| `explain` | print the arithmetic for one posting: `explain "carbon"` |
| `sources` | list what a crawl would visit before committing to it |
| `rescore` | re-score everything already stored with the current rules, no crawl — run it after changing `config.py` / `score.py` |
| `stats` | what is in the database and when each run happened |
| `clear` | delete all recorded job postings, scores and run history |

Global: `--db path` (default `data/job_finder/opportunities.db`). When served
via `python3 tools/serve_report.py --port 8899`, the HTML toolbar also provides
a **Delete recorded postings** button (plus per-card **Delete**) to clear the
database from the browser.

---

## Links go stale, and the report says so

A vacancy that has been filled is usually taken down, so a URL that worked
last week returns 404 this week. Three guards, because a ranked list of dead
links is worse than no list:

1. **Postings the last crawl did not see are inactive** and drop out of the
   report. `Store.ranked()` filters on `active` by default.
2. **`jobfinder verify`** HEADs each URL and stores one of four words:

   | status | meaning | what the report does |
   | --- | --- | --- |
   | `ok` | 200 | nothing |
   | `redirect` | 3xx | badges it |
   | `gone` | 404 or 410 | badges it, and `--hide-dead` removes it |
   | `error` | unreachable, timeout, TLS failure | nothing: a network problem is not a dead job |

   That last distinction matters. A machine behind a proxy that blocks the
   site will get `error` for everything; it must not conclude that every
   vacancy has closed.
3. **`report --hide-dead`** drops the 404s from the page while keeping them in
   the database, so history survives.

Run `verify` weekly, before `report`.

## Demonstration data is labelled, everywhere

A fixture is fine for a test and unacceptable in a report someone might act
on. Every posting carries a `discovered_via` value, and the report treats them
differently:

| | where it came from | in the report |
| --- | --- | --- |
| `crawl` | fetched from the live site | a normal, clickable card |
| `import` | a page you saved by hand | badged "Imported from a saved page" |
| `snapshot` | a page committed to this repo | badged "Demo data · real posting, captured page"; the link is kept because the URL did exist |
| `fixture` | written by a developer, never fetched | badged "Demo data · invented posting", **never a link** |

When **every** visible posting is a snapshot or fixture, a dark banner appears
above the fold. Its wording depends on which: a snapshot report says the page
was captured rather than crawled and that vacancies may have closed; a fixture
report says the links are not real. Fictional postings are never rendered as
hyperlinks and never appear as clickable cards in the "start here" strip. A
dead link (`link_status = gone`) also stops being clickable, so a filled
vacancy is visibly closed rather than quietly wrong.

This exists because of a real failure. An early demo fixture invented a
Sustenuto vacancy with a plausible URL (`sustenuto.com/careers/sustainability-
analyst-brussels`), it scored 99 and sat at the top of the report, and a reader
clicked it and got a 404. Two things were wrong: the URL was fabricated, and
nothing on the page said so. The fixture has been deleted and replaced with
captured EuroBrussels pages carrying real job ids. The labelling is the part
that prevents a repeat, because the next fixture someone writes will have the
same problem.

## When the crawler cannot reach a site

Corporate networks, some countries and most locked-down laptops block scripted
requests. The tool then reports the failure per source and carries on. Three
answers, in order of preference:

1. **Save the page and import it.**
   `Ctrl+S` on a board listing, then
   `python3 tools/jobfinder.py import --dir ~/Downloads/jobs`.
   Accepted: `.html`, `.htm`, `.mhtml` (Chrome's "single file"), `.txt`.
   Name the file after the source (`EuroBrussels.html`, or
   `company-BE-sustenuto__careers.html`) and it inherits that row's country,
   sector and language. Otherwise it lands under a generic "hand-saved" source.
2. **Paste the description.** A `.txt` whose first line is the job title and
   whose body is the posting works with the same scoring.
3. **Read the report anyway.** The ranking is unchanged; only the discovery is
   manual.

---

## Where things live

```
tools/jobfinder.py              command line
tools/serve_report.py           regenerate-on-request server for the preview
tools/job_finder/
  config.py                     every weight and threshold, documented
  score.py                      the arithmetic
  seniority.py                  what level a posting asks for, and why
  adapters.py                   page → candidate postings
  content.py                    detail-page verification and job text reader
  html.py                       tiny HTML and JSON-LD reader (stdlib only)
  dates.py                      "posted 6 days ago" → a date
  fetch.py                      polite HTTP + disk cache
  auth.py                       .env credentials; the LinkedIn policy
  crawl.py                      the pipeline
  store.py                      SQLite schema and queries
  importer.py                   hand-saved pages
  report.py                     the HTML
  tests/                        105 tests, no network
data/job_finder/
  demo/                         two captured EuroBrussels pages + manifest.json
                                recording the URL and date of each capture
  opportunities.db              created on first run
  cache/                        raw pages, 12 hour TTL
docs/SCORING.md                 why the numbers are what they are
```

Nothing here writes to `google_drive/`, and `.gitignore` already covers
`out/*.pdf`; `out/opportunities.html` is generated and can be ignored or kept
as you prefer.

---

## Design decisions worth knowing

**Standard library only.** A job-hunting tool that needs a working `pip`
before it will open a spreadsheet is a tool that fails exactly when the
machine is locked down.

**Keywords are registry rows, not a config list.** The same CSV says where to
look and what to keep, so the two can never drift apart, and a new keyword is a
one-line change that survives a rebuild.

**SQLite, not JSON.** "New since last week" needs identity and history. JSON
files give you neither once the file is regenerated.

**Exclusions are visible.** Four conditions remove a posting entirely rather
than just lowering its score. The report has a toggle that shows them, because
a ranking that silently hides things cannot be argued with.

**Scoring is not clever.** No embeddings, no LLM, no scores that cannot be
reproduced with a calculator. Phrase counting is dumber than a language model
and much easier to trust, and the matched phrases are printed on every card so
a wrong call is visible instead of mysterious.

---

## Known limits

* **JavaScript-only career portals cannot be rendered.** Standard-library HTTP
  sees the raw HTML response; boards that render vacancies exclusively in
  client-side JavaScript produce no links unless saved by hand (`import`).
* **Robots and terms are respected, which costs coverage.** Indeed, Glassdoor
  and Google Jobs are excluded by design, and LinkedIn only runs with your own
  session in `.env`. That is still most of the market.
* **Dutch- and German-language postings are hidden on purpose**, including
  under "Show excluded". Language detection uses a lightweight text heuristic;
  short or ambiguous descriptions fall back to the saved language label.
  Recognised mandatory languages beyond English/French are hidden too.
  PhD roles and academic internships requiring university enrolment are also
  excluded. These other exclusions remain available under "Show excluded"
  when they pass the language and age filters.
  To relax a scoring exclusion, change `EXCLUDE_IF` in `config.py` and run
  `python3 tools/jobfinder.py rescore`; report-level language and age filters
  still apply.
* **The demo snapshot is a snapshot.** It is two pages captured on 12 November
  2026, kept so the tests and the demo do not depend on the internet.
