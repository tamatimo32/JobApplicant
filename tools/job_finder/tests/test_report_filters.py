"""Regression tests for current filters on new and previously stored jobs."""

import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from job_finder import report
from job_finder.fetch import Fetcher
from job_finder.model import Breakdown, Posting
from job_finder.score import KeywordIndex, score
from job_finder.store import Store


DUTCH = ("Wij zoeken een analist voor onze organisatie. Je werkt met het team "
         "aan jouw projecten. Voor deze functie ben je verantwoordelijk voor "
         "onze klanten. Wij bieden een functie met ervaring in het werken met data.")
GERMAN = ("Wir suchen eine Fachkraft für unser Team. Sie arbeiten mit Daten und "
          "auf Projekten für die Kunden. Ihre Aufgaben sind die Analyse und "
          "die Beratung. Wir bieten eine Stelle mit Erfahrung und Entwicklung.")
ENGLISH = ("We are looking for an analyst to join our team. You will work on "
           "the projects with our clients and support the data analysis. "
           "The role offers training and the opportunity to develop your skills.")
FRENCH = ("Nous recherchons un analyste pour notre équipe. Vous travaillez sur "
          "les projets avec les clients et les partenaires. Le poste comprend "
          "des missions de conseil et une formation pour développer votre profil.")
TODAY = date(2026, 12, 3)


class PostingLanguageTest(unittest.TestCase):
    def test_scoring_uses_text_instead_of_inherited_language(self):
        for description, expected in ((DUTCH, "nl"), (GERMAN, "de")):
            with self.subTest(language=expected):
                p = Posting(url="https://example.org/job", title="Data Analyst",
                            description=description, language="en")
                result = score(p, None, KeywordIndex([]), TODAY)
                self.assertEqual(p.language, expected)
                self.assertTrue(result.excluded)

    def test_mentions_of_languages_do_not_exclude_an_english_advert(self):
        p = Posting(url="https://example.org/job", title="Data Analyst",
                    description=ENGLISH + " Dutch and German are a plus.", language="en")
        self.assertFalse(score(p, None, KeywordIndex([]), TODAY).excluded)


class SavedPostingFilterTest(unittest.TestCase):
    def test_saved_languages_filtered_before_limit_and_even_when_showing_excluded(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "jobs.db"
            store = Store(db)
            run = store.start_run("legacy scores")
            # Insert stale scores directly, without running current scoring rules.
            cases = [
                ("Hidden Dutch body", DUTCH, "en", False),
                ("Hidden German body", GERMAN, "fr", False),
                ("Hidden Dutch label", "Short description", " nl-BE ", False),
                ("Hidden German label", "", "de-DE", True),
                ("Visible English", ENGLISH, "en", False),
                ("Visible French", FRENCH, "fr", False),
                ("Visible unknown", "", "", False),
            ]
            for i, (title, description, language, excluded) in enumerate(cases):
                p = Posting(url=f"https://example.org/{i}", title=title,
                            fingerprint=str(i), description=description,
                            language=language, posted=TODAY)
                store.upsert(p, run)
                store.save_score(p.fingerprint, Breakdown(total=100-i, band="A",
                                 excluded=excluded))
            rows = store.ranked(limit=1, hidden_languages=("nl", "de"))
            self.assertEqual([r["title"] for r in rows], ["Visible English"])
            store.close()
            for show_excluded in (False, True):
                html = report.render(db, Path(tmp) / "report.html", run_id=run,
                                     today=TODAY, include_excluded=show_excluded).read_text()
                for title, *_ in cases:
                    if title.startswith("Hidden"):
                        self.assertNotIn(title, html)
                    else:
                        self.assertIn(title, html)
            store = Store(db)
            self.assertEqual(store.stats()["postings"], len(cases))
            store.close()


class RobotsExplanationTest(unittest.TestCase):
    def test_get_and_post_still_respect_robots_without_fetching(self):
        with tempfile.TemporaryDirectory() as tmp:
            fetcher = Fetcher(Path(tmp))
            with patch.object(fetcher, "_allowed", return_value=False), patch(
                    "urllib.request.urlopen") as network:
                for response in (fetcher.get("https://example.org/jobs"),
                                 fetcher.post("https://example.org/api", {})):
                    self.assertFalse(response.ok)
                    self.assertIn("robots.txt disallows automated access", response.error)
                    self.assertIn("manually", response.error)
                network.assert_not_called()

    def test_report_explains_legacy_robots_errors(self):
        html = report._sources_section([dict(name="Example", error="robots.txt disallows")])
        self.assertIn("automated access", html)
        self.assertIn("not a closed", html)
        self.assertIn("does not bypass", html)
