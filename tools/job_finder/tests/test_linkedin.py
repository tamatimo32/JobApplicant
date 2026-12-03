"""LinkedIn as an opt-in job source: credentials, gating, card parsing.

Run with:  python3 -m unittest discover -s tools/job_finder/tests -t tools

No network, no pytest, no fixtures that are not written out here. The login
flow itself is only exercised through its pure helpers (CSRF parsing, cookie
assembly); everything else is the policy that decides whether LinkedIn may be
fetched at all, and the parser that reads a search-results page.
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))

from job_finder import auth, registry as reg             # noqa: E402
from job_finder import queries as Q                      # noqa: E402
from job_finder.adapters import (                        # noqa: E402
    Context,
    _linkedin_search_url,
    extract_postings,
)
from job_finder.fetch import Fetcher                     # noqa: E402
from job_finder.model import Source                      # noqa: E402

QUERIES_FILE = ROOT / "data" / "job_finder" / "queries.json"

SEARCH_HTML = """<!DOCTYPE html>
<html lang="en"><head><title>sustainability jobs in Belgium | LinkedIn</title></head>
<body>
<ul class="jobs-search-results__list">
  <li class="jobs-search-results__list-item" data-entity-urn="urn:li:jobPosting:4010000001">
    <div class="base-card relative w-full" data-entity-urn="urn:li:jobPosting:4010000001">
      <a class="base-card__full-link absolute top-0 right-0 bottom-0 left-0 p-0 z-[2]"
         href="https://www.linkedin.com/jobs/view/junior-sustainability-analyst-4010000001/?refId=abc&amp;trackingId=xyz">
        <span class="sr-only">Junior Sustainability Analyst</span>
      </a>
      <div class="base-search-card flex-none">
        <div class="base-search-card__image-wrapper">
          <img class="artdeco-entity-image" alt="GreenConsult SA" src="x.png">
        </div>
        <div class="base-search-card__info">
          <h3 class="base-search-card__title"><span>Junior Sustainability Analyst</span></h3>
          <h4 class="base-search-card__subtitle">
            <a class="hidden-nested-link absolute top-0 right-0 bottom-0 left-0"
               href="/company/greenconsult-sa">GreenConsult SA</a>
          </h4>
          <div class="base-search-card__metadata">
            <span class="job-search-card__location">Brussels, Belgium</span>
            <time class="job-search-card__listdate" datetime="2026-11-28">2 days ago</time>
          </div>
        </div>
      </div>
    </div>
  </li>
  <li class="jobs-search-results__list-item" data-entity-urn="urn:li:jobPosting:4010000002">
    <div class="base-card" data-entity-urn="urn:li:jobBooking:ignored">
      <a class="base-card__full-link"
         href="https://www.linkedin.com/jobs/view/4010000002/?refId=dup">
        <span class="sr-only">ESG Reporting Intern</span>
      </a>
      <div class="base-search-card">
        <img class="artdeco-entity-image" alt="EuroMetrics vzw" src="y.png">
        <div class="base-search-card__info">
          <h3 class="base-search-card__title">ESG Reporting Intern</h3>
          <span class="job-search-card__location">Leuven, Belgium</span>
          <time class="job-search-card__listdate">4 days ago</time>
        </div>
      </div>
    </div>
  </li>
  <li class="jobs-search-results__list-item" data-entity-urn="urn:li:jobPosting:4010000002">
    <div class="base-card">
      <a class="base-card__full-link"
         href="https://www.linkedin.com/jobs/view/4010000002/?refId=dup2">
        <span class="sr-only">ESG Reporting Intern</span>
      </a>
    </div>
  </li>
</ul>
</body></html>"""


def linkedin_ctx(base_url: str = "https://www.linkedin.com/jobs/search/"
                                 "?keywords=sustainability&location=Belgium",
                 **kw) -> Context:
    source = Source(
        id="aggregator-BE-linkedin-jobs-belgium", name="LinkedIn Jobs (Belgium)",
        category="aggregator", country="BE", url="https://www.linkedin.com/jobs",
        listing_url=base_url, language="en", sector="", size="",
        access="login_required", fit="high", priority=1, verified="", notes="")
    return Context(source=source, base_url=base_url,
                   today=date(2026, 11, 30), language="en", **kw)


def registry_row(access: str, listing: str = "") -> Source:
    return Source(
        id="aggregator-BE-linkedin-jobs-belgium", name="LinkedIn Jobs (Belgium)",
        category="aggregator", country="BE", url="https://www.linkedin.com/jobs",
        listing_url=listing, language="en", sector="", size="",
        access=access, fit="high", priority=1, verified="", notes="")


class EnvFileTest(unittest.TestCase):
    def test_env_file_parsing(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / ".env"
            p.write_text(
                "# a comment\n"
                "\n"
                "export EXPORTED=yes\n"
                'QUOTED="hello world"\n'
                "SINGLE='a=b'\n"
                "PLAIN=value\n"
                "EMPTY=\n"
                "NOT A PAIR\n",
                encoding="utf-8")
            got = auth.load_env_file(p)
        self.assertEqual(got, {
            "EXPORTED": "yes", "QUOTED": "hello world",
            "SINGLE": "a=b", "PLAIN": "value", "EMPTY": "",
        })

    def test_missing_env_file_is_empty_not_an_error(self):
        self.assertEqual(auth.load_env_file("/nonexistent/.env"), {})

    def test_process_environment_is_readable(self):
        os.environ["LINKEDIN_TEST_SENTINEL"] = "from-process"
        try:
            self.assertEqual(auth.env("LINKEDIN_TEST_SENTINEL"), "from-process")
        finally:
            del os.environ["LINKEDIN_TEST_SENTINEL"]


class GatingTest(unittest.TestCase):
    def tearDown(self):
        auth.reset()          # back to reading .env on disk

    def test_linkedin_is_refused_without_credentials(self):
        auth.reset(auth.LinkedInConfig())
        self.assertEqual(auth.refusal("https://www.linkedin.com/jobs/search"),
                         "credentials")
        with tempfile.TemporaryDirectory() as tmp:
            f = Fetcher(Path(tmp), offline=False, respect_robots=False)
            r = f.get("https://www.linkedin.com/jobs/view/1")
            self.assertFalse(r.ok)
            self.assertIn("credentials", r.error)
            self.assertEqual(f.stats["network"], 0)

    def test_linkedin_passes_the_gate_with_a_cookie(self):
        auth.reset(auth.LinkedInConfig(li_at="AQ_test_cookie"))
        self.assertEqual(auth.refusal("https://www.linkedin.com/jobs/search"), "")
        self.assertTrue(auth.linkedin_ready())
        with tempfile.TemporaryDirectory() as tmp:
            f = Fetcher(Path(tmp), offline=True)
            r = f.get("https://www.linkedin.com/jobs/search/?keywords=x")
            # The gate passed: what stops us now is the cache, not the domain.
            self.assertIn("offline", r.error)
            self.assertNotIn("refused", r.error)
            self.assertEqual(f.stats["network"], 0)

    def test_indeed_is_always_refused_even_with_linkedin_cookie(self):
        auth.reset(auth.LinkedInConfig(li_at="AQ_test_cookie"))
        self.assertEqual(auth.refusal("https://be.indeed.com/viewjob?jk=1"),
                         "tos_restricted")
        self.assertEqual(auth.refusal("https://www.glassdoor.com/Job/x.htm"),
                         "tos_restricted")

    def test_password_pair_also_opens_the_gate(self):
        auth.reset(auth.LinkedInConfig(email="me@example.org", password="pw"))
        self.assertTrue(auth.linkedin_ready())
        self.assertEqual(auth.refusal("https://www.linkedin.com/jobs"), "")

    def test_half_a_login_is_not_configured(self):
        auth.reset(auth.LinkedInConfig(email="me@example.org"))
        self.assertFalse(auth.linkedin_ready())
        auth.reset(auth.LinkedInConfig(cookie='li_at=AQ1; JSESSIONID="ajax:9"'))
        self.assertTrue(auth.linkedin_ready())
        self.assertEqual(auth.linkedin_config().cookies()["li_at"], "AQ1")

    def test_jsessionid_is_quoted_like_the_browser_sends_it(self):
        cfg = auth.LinkedInConfig(li_at="AQ", jsessionid="ajax:123")
        self.assertEqual(cfg.cookies()["JSESSIONID"], '"ajax:123"')
        cfg_q = auth.LinkedInConfig(li_at="AQ", jsessionid='"ajax:123"')
        self.assertEqual(cfg_q.cookies()["JSESSIONID"], '"ajax:123"')

    def test_robots_and_authwall_helpers_agree_with_the_gate(self):
        auth.reset(auth.LinkedInConfig())
        self.assertFalse(auth.robots_exempt("https://www.linkedin.com/jobs"))
        self.assertTrue(auth.looks_signed_out(
            "https://www.linkedin.com/authwall?trk=x"))
        self.assertFalse(auth.looks_signed_out("https://example.org/x"))
        auth.reset(auth.LinkedInConfig(li_at="AQ"))
        self.assertTrue(auth.robots_exempt("https://www.linkedin.com/jobs"))
        self.assertFalse(auth.looks_signed_out(
            "https://www.linkedin.com/jobs/view/1/", "<html>job page</html>"))
        self.assertTrue(auth.looks_signed_out(
            "https://www.linkedin.com/jobs/search/",
            '<html><body class="authwall">Sign in</body></html>'))


class RegistrySelectTest(unittest.TestCase):
    def tearDown(self):
        auth.reset()

    def test_linkedin_row_is_selected_only_with_credentials(self):
        auth.reset(auth.LinkedInConfig())
        row = registry_row("login_required")
        self.assertEqual(reg.select([row]), [])
        auth.reset(auth.LinkedInConfig(li_at="AQ_test_cookie"))
        self.assertEqual(reg.select([row]), [row])

    def test_open_row_pointing_at_linkedin_also_needs_credentials(self):
        row = registry_row("open",
                           listing="https://www.linkedin.com/jobs/search/?keywords=x")
        auth.reset(auth.LinkedInConfig())
        self.assertEqual(reg.select([row]), [])
        auth.reset(auth.LinkedInConfig(li_at="AQ_test_cookie"))
        self.assertEqual(reg.select([row]), [row])

    def test_other_login_rows_stay_skipped_with_linkedin_cookie(self):
        # ADEM needs its own credentials; a LinkedIn cookie unlocks nothing else.
        auth.reset(auth.LinkedInConfig(li_at="AQ_test_cookie"))
        adem = Source(id="pes-LU-adem", name="ADEM (JobBoard)", category="pes",
                      country="LU", url="https://adem.public.lu", listing_url="",
                      language="fr", sector="", size="", access="login_required",
                      fit="high", priority=1, verified="", notes="")
        self.assertEqual(reg.select([adem]), [])

    def test_include_restricted_shows_the_row_the_fetcher_still_refuses(self):
        auth.reset(auth.LinkedInConfig())
        row = registry_row("login_required")
        self.assertEqual(reg.select([row], include_restricted=True), [row])
        with tempfile.TemporaryDirectory() as tmp:
            f = Fetcher(Path(tmp), offline=False, respect_robots=False)
            r = f.get(row.target)
            self.assertFalse(r.ok)
            self.assertIn("refused", r.error.lower())


class QueriesTest(unittest.TestCase):
    def test_shipped_queries_include_linkedin(self):
        saved = Q.load(QUERIES_FILE)
        ids = {q.id for q in saved}
        wanted = {
            "linkedin-belgium-sustainability",
            "linkedin-belgium-entry-level",
            "linkedin-brussels-internships",
            "linkedin-luxembourg-sustainability",
        }
        self.assertTrue(wanted <= ids, sorted(wanted - ids))
        for q in saved:
            if q.id.startswith("linkedin-"):
                self.assertEqual(q.access, "login_required")
                self.assertIn("linkedin.com", q.url)
                self.assertIn(q.country, {"BE", "LU"})

    def test_login_query_becomes_a_login_source(self):
        q = Q.Query(id="t", url="https://www.linkedin.com/jobs/search/?x=1",
                    label="T", board="LinkedIn", country="BE", language="en",
                    access="login_required")
        s = q.as_source()
        self.assertEqual(s.access, "login_required")
        self.assertEqual(s.target, q.url)

    def test_open_is_the_default_access(self):
        q = Q.Query(id="t", url="https://example.org/jobs")
        self.assertEqual(q.access, "open")
        self.assertEqual(q.as_source().access, "open")

    def test_crawl_stops_with_instructions_when_a_query_needs_credentials(self):
        auth.reset(auth.LinkedInConfig())
        self.addCleanup(auth.reset)
        import jobfinder
        with self.assertRaises(SystemExit) as cm:
            jobfinder.main(["crawl", "--query", "linkedin-belgium-sustainability"])
        msg = str(cm.exception)
        self.assertIn("LinkedIn credentials are missing", msg)
        self.assertIn(".env.example", msg)


class SearchCardTest(unittest.TestCase):
    def test_url_detection_separates_search_from_view(self):
        self.assertTrue(_linkedin_search_url(
            "https://www.linkedin.com/jobs/search/?f_E=2"))
        self.assertTrue(_linkedin_search_url(
            "https://www.linkedin.com/jobs/search"))
        self.assertTrue(_linkedin_search_url("https://www.linkedin.com/jobs"))
        self.assertFalse(_linkedin_search_url(
            "https://www.linkedin.com/jobs/view/4010000001/"))
        self.assertFalse(_linkedin_search_url("https://example.org/jobs/search"))

    def test_search_page_cards_are_parsed(self):
        postings, adapter = extract_postings(SEARCH_HTML, linkedin_ctx())
        self.assertEqual(adapter, "linkedin")
        self.assertEqual(len(postings), 2)     # the duplicate card collapsed

        first = postings[0]
        self.assertEqual(first.title, "Junior Sustainability Analyst")
        self.assertEqual(first.employer, "GreenConsult SA")
        self.assertEqual(first.location, "Brussels, Belgium")
        self.assertEqual(first.country, "BE")
        self.assertEqual(first.posted, date(2026, 11, 28))
        # refId/trackingId dropped: one job, one URL, whatever the campaign tag
        self.assertEqual(
            first.url,
            "https://www.linkedin.com/jobs/view/"
            "junior-sustainability-analyst-4010000001/")
        self.assertEqual(first.adapter, "linkedin")
        self.assertEqual(first.source_name, "LinkedIn Jobs (Belgium)")

        second = postings[1]
        self.assertEqual(second.title, "ESG Reporting Intern")
        # no subtitle on this card: the company logo alt carries the employer
        self.assertEqual(second.employer, "EuroMetrics vzw")
        self.assertEqual(second.location, "Leuven, Belgium")
        self.assertEqual(second.posted, date(2026, 11, 26))  # "4 days ago"

    def test_view_page_still_goes_through_jsonld(self):
        html = """<html><body>
        <script type="application/ld+json">
        {"@type":"JobPosting","title":"Junior Carbon Analyst",
         "hiringOrganization":{"name":"Acme"},
         "datePosted":"2026-11-01",
         "jobLocation":{"address":{"addressLocality":"Brussels",
                                   "addressCountry":"BE"}},
         "description":"<p>GHG Protocol work for SME clients across Belgium.</p>"}
        </script>
        <a href="https://www.linkedin.com/jobs/view/similar-9/">Similar job</a>
        </body></html>"""
        postings, adapter = extract_postings(
            html, linkedin_ctx(
                base_url="https://www.linkedin.com/jobs/view/carbon-1/"))
        self.assertEqual(adapter, "jsonld")
        self.assertEqual(postings[0].title, "Junior Carbon Analyst")

    def test_empty_search_results_are_not_a_crash(self):
        html = ("<html><body><h1>No results found</h1>"
                "</body></html>")
        postings, adapter = extract_postings(html, linkedin_ctx())
        self.assertEqual(postings, [])
        self.assertNotEqual(adapter, "linkedin")

    def test_anchor_fallback_when_the_card_classes_are_gone(self):
        html = ('<html><body><ul>'
                '<li><a href="https://www.linkedin.com/jobs/view/'
                'water-policy-advisor-77/">Water Policy Advisor</a></li>'
                '</ul></body></html>')
        postings, adapter = extract_postings(html, linkedin_ctx())
        self.assertEqual(adapter, "linkedin")
        self.assertEqual(len(postings), 1)
        self.assertEqual(postings[0].title, "Water Policy Advisor")
        self.assertEqual(
            postings[0].url,
            "https://www.linkedin.com/jobs/view/water-policy-advisor-77/")

    def test_non_linkedin_search_page_is_untouched(self):
        html = ('<html><body><h3 class="base-search-card__title">Fake</h3>'
                '<a href="https://example.org/jobs/view/1/">Fake</a>'
                '</body></html>')
        ctx = Context(source=Source(
            id="job_board-BE-x", name="X", category="job_board", country="BE",
            url="https://example.org", listing_url="https://example.org/jobs",
            language="en", sector="", size="", access="open", fit="high",
            priority=1, verified="", notes=""),
            base_url="https://example.org/jobs/search", today=date(2026, 11, 30))
        postings, adapter = extract_postings(html, ctx)
        self.assertNotEqual(adapter, "linkedin")


class CsrfTest(unittest.TestCase):
    def test_csrf_is_found_in_both_attribute_orders(self):
        a = ('<input type="hidden" name="loginCsrfParam-login" '
             'value="11111111-2222-3333-4444-555555555555">')
        b = ('<input type="hidden" value="99999999-8888-7777-6666-555555555555" '
             'name="loginCsrfParam-login">')
        self.assertEqual(auth.parse_login_csrf(a),
                         "11111111-2222-3333-4444-555555555555")
        self.assertEqual(auth.parse_login_csrf(b),
                         "99999999-8888-7777-6666-555555555555")

    def test_no_form_is_an_empty_string_not_a_guess(self):
        self.assertEqual(auth.parse_login_csrf("<html><body>hi</body></html>"), "")


if __name__ == "__main__":
    unittest.main()
