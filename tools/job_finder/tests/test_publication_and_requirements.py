"""Offline regressions for the old Greek/English-speaking advert and its causes.

HTML below is deliberately minimal test-only markup, not a captured vacancy.
"""

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path

from job_finder import html as H, report
from job_finder.adapters import Context, extract_postings
from job_finder.content import evaluate_job_page, page_posted_date
from job_finder.dates import parse_date
from job_finder.language_requirements import required_other_languages
from job_finder.model import Breakdown, Posting, Source
from job_finder.score import KeywordIndex, score
from job_finder.store import Store

TODAY = date(2026, 12, 3)
TITLE = "Junior Sustainability/ESG Consultant (Greek & English Speaking)"
# Wording observed on the page reported by the user, embedded in a unit fixture.
GREEK_REQUIREMENT = "Excellent written and verbal English and Greek"
BODY = ("<h2>Role and responsibilities</h2><p>Participate in projects and consultancy "
        "mandates related to sustainability. Conduct research and analysis.</p>"
        "<h2>Personal attributes and skills</h2><p>" + GREEK_REQUIREMENT + "</p>"
        "<p>Please send your cover letter and CV in English to careers@example.org.</p>")


class RequiredLanguagesTest(unittest.TestCase):
    def test_recognised_requirements_beyond_dutch_and_german(self):
        examples = [
            (GREEK_REQUIREMENT, ["Greek"]),
            ("Fluent in English and Spanish", ["Spanish"]),
            ("Arabic required", ["Arabic"]),
            ("You must speak Mandarin and English", ["Chinese"]),
            ("Maîtrise du grec obligatoire", ["Greek"]),
            ("Greek or Italian required", ["Greek", "Italian"]),
            ("Greek and English required", ["Greek"]),
            ("Excellent English, French and Greek", ["Greek"]),
            ("Greek preferred, Spanish required", ["Spanish"]),
            ("Greek required, Spanish optional", ["Greek"]),
            ("Excellent written and verbal English and German", ["German"]),
        ]
        for description, expected in examples:
            with self.subTest(description=description):
                self.assertEqual(required_other_languages("Analyst", description), expected)
                p = Posting(url="https://example.org/test", title="Analyst",
                            description=description, language="en", discovered_via="fixture")
                result = score(p, None, KeywordIndex([]), TODAY)
                self.assertTrue(result.excluded)
                self.assertIn(expected[0], result.exclude_reason)

    def test_title_language_list_is_a_requirement(self):
        self.assertEqual(required_other_languages(TITLE), ["Greek"])
        self.assertEqual(required_other_languages("Spanish-speaking analyst"), ["Spanish"])

    def test_optional_negated_alternative_and_incidental_mentions_are_kept(self):
        for description in (
                "Greek is an advantage", "Greek is preferred", "Greek is not required",
                "No Greek required", "Greek not needed", "Greek is a plus",
                "Greek or English required", "Fluent in English or Greek",
                "Excellent English and French or Greek", "English and French required",
                "English required. Greek is desirable.",
                "Greek clients. Excellent analysis skills required.",
                "Greek colleagues work in the Athens office."):
            with self.subTest(description=description):
                self.assertEqual(required_other_languages("Analyst", description), [])

    def test_negation_in_one_sentence_does_not_cancel_another(self):
        self.assertEqual(required_other_languages(
            "Analyst", "Greek is optional. Spanish required."), ["Spanish"])
        self.assertEqual(required_other_languages(
            "Analyst", "English is optional. Excellent written and verbal Greek required."),
            ["Greek"])


class PublicationEvidenceTest(unittest.TestCase):
    def test_bare_date_after_heading_on_the_reported_style_of_page(self):
        page = H.parse(f"<h1>{TITLE}</h1><p>Aug 1, 2023</p>{BODY}")
        result = evaluate_job_page(page, today=TODAY)
        self.assertTrue(result.is_job, result.reason)
        self.assertEqual(result.posted, date(2023, 8, 1))
        self.assertEqual(required_other_languages(result.title, result.description), ["Greek"])

    def test_metadata_and_article_schema_use_publication_not_modification(self):
        variants = [
            '<meta property="article:published_time" content="2023-08-01T12:00:00Z">'
            '<meta property="article:modified_time" content="2026-12-02T12:00:00Z">',
            '<script type="application/ld+json">' + json.dumps({
                "@type": "BlogPosting", "datePublished": "2023-08-01",
                "dateModified": "2026-12-02"}) + '</script>',
            '<time class="entry-date published" datetime="2023-08-01">August 1, 2023</time>'
            '<time class="updated" datetime="2026-12-02">Updated recently</time>',
        ]
        for markup in variants:
            with self.subTest(markup=markup):
                self.assertEqual(page_posted_date(H.parse(markup), TODAY), date(2023, 8, 1))

    def test_modification_deadline_and_footer_dates_do_not_establish_age(self):
        for markup in (
                '<meta property="article:modified_time" content="2026-12-02">',
                '<time class="updated" datetime="2026-12-02">Updated 2026-12-02</time>',
                '<script type="application/ld+json">' + json.dumps({
                    "@type": "Article", "dateModified": "2026-12-02"}) + '</script>',
                '<h1>Analyst</h1><p>Deadline: December 15, 2026</p>'
                '<footer>December 2, 2026</footer>',
                '<h1>Analyst</h1><p>Experience since August 1, 2023 required.</p>'):
            with self.subTest(markup=markup):
                self.assertIsNone(page_posted_date(H.parse(markup), TODAY))

    def test_absolute_month_first_dates_keep_their_year(self):
        self.assertEqual(parse_date("Aug 1, 2023", TODAY), date(2023, 8, 1))
        self.assertEqual(parse_date("August 1 2023", TODAY), date(2023, 8, 1))

    def test_jsonld_posting_without_date_uses_article_publication(self):
        markup = '<meta property="article:published_time" content="2023-08-01">'
        markup += '<script type="application/ld+json">' + json.dumps({
            "@type": "JobPosting", "title": TITLE, "description": BODY}) + '</script>'
        page = H.parse(markup)
        self.assertEqual(evaluate_job_page(page, today=TODAY).posted, date(2023, 8, 1))
        source = Source("test", "Test", "company", "BE", "https://example.org", "",
                        "en", "", "", "open", "high", 1, "", "")
        postings, _ = extract_postings(markup, Context(
            source=source, base_url="https://example.org/job", today=TODAY, language="en"))
        self.assertEqual(postings[0].posted, date(2023, 8, 1))


class StrictSavedReportTest(unittest.TestCase):
    def test_old_unknown_and_required_language_rows_hidden_without_rescore(self):
        cases = [
            (TITLE, GREEK_REQUIREMENT, date(2023, 8, 1), False),
            ("Greek required body", GREEK_REQUIREMENT, TODAY, False),
            ("Other required language", "Spanish required", TODAY, True),
            ("Old English advert", "English required", date(2026, 11, 4), False),
            ("Unknown date advert", "English required", None, False),
            ("Bad date advert", "English required", None, False),
            ("Boundary English advert", "English required", date(2026, 11, 5), False),
            ("Recent French advert", "French required", TODAY, False),
            ("Optional Greek advert", "Greek is a plus. English required.", TODAY, False),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "jobs.db"
            store = Store(db)
            run = store.start_run("stale saved scores")
            for i, (title, description, posted, excluded) in enumerate(cases):
                p = Posting(url=f"https://example.org/{i}", title=title,
                            description=description, posted=posted, language="en",
                            fingerprint=str(i), discovered_via="fixture")
                store.upsert(p, run)
                store.save_score(p.fingerprint, Breakdown(total=100-i, band="A",
                                                         excluded=excluded))
            store.con.execute("UPDATE postings SET posted='not a date' WHERE title='Bad date advert'")
            store.con.commit()
            limited = store.ranked(limit=1, include_excluded=True,
                                   posted_on_or_after=date(2026, 11, 5),
                                   hide_language_requirements=True)
            self.assertEqual(limited[0]["title"], "Boundary English advert")
            store.close()
            for include_excluded in (False, True):
                doc = report.render(db, Path(tmp) / "report.html", today=TODAY,
                                    include_excluded=include_excluded).read_text()
                for title, *_ in cases[:6]:
                    self.assertNotIn(title, doc)
                for title, *_ in cases[6:]:
                    self.assertIn(title, doc)
            store = Store(db)
            self.assertEqual(store.stats()["postings"], len(cases))
            store.close()
