"""Tests for ``contact``: job-page reading, RevenueBase client, ranking.

There is no network in CI and no API key in the repository, so the client takes
an injectable transport. Every test here runs against a stub, which means the
*request shape* is what gets asserted. That matters more than a live call would:
a wrong column name or filter operator is exactly the failure that costs the
user credits before they notice.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "tools"))

from job_finder import auth, contacts                            # noqa: E402
from job_finder.jobpage import (                                 # noqa: E402
    normalise_company, parse_job_url,
)
from job_finder.revenuebase import (                             # noqa: E402
    MissingKey, RevenueBaseClient, RevenueBaseError, cond, group,
    hired_level, is_first_line_hr, person_from_row, rank_people, tier_for,
)


from contextlib import contextmanager                          # noqa: E402


@contextmanager
def tempfile_dir_without_env():
    """A directory with no .env in it, for the missing-key test."""
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        yield Path(tmp) / ".env"


def stub(routes: dict):
    """A transport that answers by URL suffix and records what it was sent."""
    seen = []

    def transport(url, headers, body, timeout):
        payload = json.loads(body) if body else {}
        seen.append({"url": url, "headers": headers, "payload": payload})
        for suffix, (status, response) in routes.items():
            if url.endswith(suffix):
                return status, json.dumps(response)
        return 404, "{}"

    return transport, seen


class JobPageTest(unittest.TestCase):
    def test_employer_from_company_domain(self):
        page = parse_job_url(
            "https://careers.umicore.com/job/Brussels-ESG-Operations-Specialist/1407086133/",
            "ESG Operations Specialist Job Details | Umicore")
        self.assertEqual(page.employer, "Umicore")
        self.assertEqual(page.domain, "umicore.com")
        self.assertEqual(page.country, "Belgium")
        self.assertEqual(page.location, "Brussels")
        self.assertEqual(page.job_title, "ESG Operations Specialist")

    def test_employer_from_ats_tenant_is_high_confidence(self):
        page = parse_job_url(
            "https://neo2consultant.teamtailor.com/jobs/8741393-charge-e-de-mission")
        self.assertEqual(page.confidence, "high")
        self.assertIn(page.ats, ("teamtailor.com",))
        self.assertEqual(page.employer.lower().replace(" ", ""),
                         "neo2consultant")

    def test_ats_tenant_beats_the_path(self):
        """jobs.lever.co/company/123: the tenant is the employer, not 'company'."""
        page = parse_job_url("https://jobs.lever.co/Somecompany/abc123")
        self.assertEqual(page.employer, "Somecompany")

    def test_workable_tenant_comes_from_the_path(self):
        page = parse_job_url("https://apply.workable.com/green-stems/jobs/ABC/")
        self.assertEqual(page.employer, "Green Stems")

    def test_aggregator_never_becomes_the_employer(self):
        """A job board's own name is not the hiring company."""
        page = parse_job_url(
            "https://www.eurobrussels.com/job_display/299606/Policy_Trainee",
            "Policy Trainee (ENVI Committee) - Volt Europa, Brussels")
        self.assertEqual(page.employer, "")
        self.assertFalse(page.resolved)
        self.assertTrue(any("job board" in n for n in page.notes))

    def test_title_drops_location_and_gender_qualifiers(self):
        page = parse_job_url(
            "https://jobs.bureauveritas.com/gb/en/job/217659/x",
            "Ingénieur en décarbonation des industries - Stage (F-H-X) in "
            "COURBEVOIE, Ile-de-France, France | Bureau Veritas")
        self.assertEqual(page.job_title,
                         "Ingénieur en décarbonation des industries")

    def test_legal_suffix_is_stripped_but_the_entity_is_kept(self):
        """'Arcadis Belgium NV' is the Belgian entity; keep 'Belgium'."""
        self.assertEqual(normalise_company("Arcadis Belgium NV"), "Arcadis Belgium")
        self.assertEqual(normalise_company("Umicore S.A."), "Umicore")
        self.assertEqual(normalise_company("Acme GmbH"), "Acme")

    def test_accepts_a_url_without_a_scheme(self):
        page = parse_job_url("careers.umicore.com/job/x")
        self.assertEqual(page.employer, "Umicore")

    def test_rubbish_input_does_not_raise(self):
        for bad in ("", "not a url", "://", "https://"):
            page = parse_job_url(bad)
            self.assertIsInstance(page.employer, str)


class ClientTest(unittest.TestCase):
    def test_uses_the_x_key_header(self):
        transport, seen = stub({"/v2/contact/count":
                                (200, {"total": 1, "withEmail": 1})})
        client = RevenueBaseClient(api_key="secret", transport=transport)
        client.count(group(cond("COUNTRY_NAME_PER", "eq", "Belgium")))
        self.assertEqual(seen[0]["headers"]["X-Key"], "secret")
        self.assertNotIn("Authorization", seen[0]["headers"])

    def test_filter_shape_matches_the_documented_grammar(self):
        transport, seen = stub({"/v2/contact/count": (200, {"total": 0})})
        client = RevenueBaseClient(api_key="k", transport=transport)
        f = group(cond("COMPANY_NAME_ORG", "eq", "Umicore"),
                  cond("COUNTRY_NAME_PER", "eq", "Belgium"))
        client.count(f)
        sent = seen[0]["payload"]["filter"]
        self.assertEqual(sent["type"], "group")
        self.assertEqual(sent["op"], "AND")
        self.assertEqual(sent["children"][0]["type"], "condition")
        self.assertEqual(sent["children"][0]["operator"], "eq")
        self.assertEqual(sent["children"][0]["column"], "COMPANY_NAME_ORG")

    def test_missing_key_fails_before_any_request(self):
        client = RevenueBaseClient(api_key="", transport=lambda *a: (_ for _ in ()).throw(AssertionError("called")))
        with self.assertRaises(MissingKey):
            client.count(group())

    def test_http_error_carries_the_body(self):
        transport, _ = stub({"/v2/contact/count": (422, {"detail": "bad column"})})
        client = RevenueBaseClient(api_key="k", transport=transport)
        with self.assertRaises(RevenueBaseError) as ctx:
            client.count(group())
        self.assertEqual(ctx.exception.status, 422)
        self.assertIn("bad column", ctx.exception.body)

    def test_view_limit_is_clamped_to_the_documented_100(self):
        transport, seen = stub({"/v2/contact/view": (200, {"rows": []})})
        client = RevenueBaseClient(api_key="k", transport=transport)
        client.view(group(), limit=5000)
        self.assertEqual(seen[0]["payload"]["limit"], 100)

    def test_masked_email_is_not_reported_as_an_address(self):
        """The free endpoint returns placeholders; they are not contact details."""
        person = person_from_row({
            "FULL_NAME_PER": "Jane Doe",
            "EMAIL_ADDRESS_PER": "j***@acme.com",
            "hasEmail": True,
        })
        self.assertEqual(person.email, "")
        self.assertTrue(person.has_email)

    def test_view_columns_never_ask_for_email(self):
        from job_finder.revenuebase import VIEW_COLUMNS
        self.assertNotIn("EMAIL_ADDRESS_PER", VIEW_COLUMNS)


class RankingTest(unittest.TestCase):
    """The order is the deliverable: HR first line, then the hiring team."""

    @staticmethod
    def row(name, title, level="Manager", email=True, linkedin=True):
        return person_from_row({
            "FULL_NAME_PER": name, "JOB_TITLE_PER": title,
            "JOB_LEVEL_PER": level, "hasEmail": email,
            "LINKEDIN_URL_PER": "https://linkedin.com/in/x" if linkedin else "",
        })

    def test_recruiter_outranks_the_hiring_manager(self):
        """The user asked for HR first, even though the manager is closer."""
        people = rank_people([
            self.row("Manager", "Sustainability Manager"),
            self.row("Recruiter", "Talent Acquisition Partner"),
        ])
        self.assertEqual(people[0].name, "Recruiter")

    def test_recruiter_outranks_a_very_senior_engineer(self):
        """No amount of seniority inside the team overtakes tier 1."""
        people = rank_people([
            self.row("CTO", "Chief Technology Officer", "c-suite"),
            self.row("Rec", "Recruiter", "mid"),
        ])
        self.assertEqual(people[0].name, "Rec")

    def test_first_line_recruiter_outranks_hr_leadership(self):
        people = rank_people([
            self.row("Head", "Head of Talent Acquisition", "Director"),
            self.row("Rec", "Recruiter", "mid"),
        ])
        self.assertEqual(people[0].name, "Rec")

    def test_hiring_team_outranks_unrelated_staff(self):
        people = rank_people([
            self.row("Facilities", "Facilities Coordinator"),
            self.row("Env", "Environmental Analyst", "Senior"),
        ])
        self.assertEqual(people[0].name, "Env")

    def test_sections_come_out_in_the_requested_order(self):
        people = rank_people([
            self.row("Facilities", "Facilities Coordinator"),
            self.row("Env", "Environmental Analyst", "Senior"),
            self.row("Head", "Head of People", "Director"),
            self.row("Rec", "Recruiter", "mid"),
        ])
        labels = [tier_for(p)[1] for p in people]
        self.assertEqual(labels, ["recruiter", "HR leadership", "hiring team",
                                  "elsewhere"])

    def test_reachable_person_outranks_an_identical_unreachable_one(self):
        people = rank_people([
            self.row("NoContact", "Recruiter", email=False, linkedin=False),
            self.row("HasContact", "Recruiter"),
        ])
        self.assertEqual(people[0].name, "HasContact")

    def test_hr_detection_covers_both_languages(self):
        self.assertTrue(is_first_line_hr("Chargé de recrutement"))
        self.assertTrue(is_first_line_hr("Talent Acquisition Partner"))
        self.assertFalse(is_first_line_hr("Sustainability Manager"))

    def test_hr_leadership_is_not_first_line(self):
        for title in ("Head of Talent Acquisition", "CHRO",
                      "Chief People Officer", "HR Director"):
            self.assertFalse(is_first_line_hr(title), title)
            self.assertNotEqual(tier_for(self.row("x", title))[0], 0, title)

    def test_junior_role_prefers_the_campus_recruiter(self):
        people = rank_people([
            self.row("Senior", "Senior Talent Acquisition Partner", "Senior"),
            self.row("Campus", "Campus Recruiter", "Manager"),
        ], job_title="Junior Sustainability Analyst")
        self.assertEqual(people[0].name, "Campus")

    def test_hired_level_reads_the_job_title(self):
        self.assertEqual(hired_level("Junior Sustainability Analyst"), "junior")
        self.assertEqual(hired_level("Intern - Environment"), "junior")
        self.assertEqual(hired_level("Senior ESG Manager"), "senior")
        self.assertEqual(hired_level("ESG Manager"), "mid")

    def test_rank_stays_in_the_band_of_its_section(self):
        people = rank_people([
            self.row("Facilities", "Facilities Coordinator"),
            self.row("Rec", "Recruiter"),
        ])
        by_name = {p.name: p.rank for p in people}
        self.assertGreater(by_name["Rec"], by_name["Facilities"])

    def test_every_row_explains_itself(self):
        people = rank_people([self.row("X", "Sustainability Manager")])
        self.assertTrue(people[0].why)


class ContactCommandTest(unittest.TestCase):
    ROUTES = {
        "/organization/resolve": (200, {"companies": [
            {"company_name": "Umicore", "headquarters_country": "Belgium",
             "similar_score": 0.97}]}),
        "/contact/count": (200, {"total": 214, "withEmail": 151}),
        "/contact/view": (200, {"rows": [
            {"FULL_NAME_PER": "Sofie Peeters",
             "JOB_TITLE_PER": "Talent Acquisition Partner",
             "JOB_LEVEL_PER": "Manager", "hasEmail": True,
             "LINKEDIN_URL_PER": "https://linkedin.com/in/sofie"}]}),
        "/contact/preview": (200, {"rows": [
            {"FULL_NAME_PER": "Sofie Peeters",
             "JOB_TITLE_PER": "Talent Acquisition Partner",
             "JOB_LEVEL_PER": "Manager", "hasEmail": True,
             "EMAIL_ADDRESS_PER": "sofie.peeters@umicore.com",
             "LINKEDIN_URL_PER": "https://linkedin.com/in/sofie"}]}),
    }

    def _client(self):
        transport, seen = stub(self.ROUTES)
        return RevenueBaseClient(api_key="k", transport=transport), seen

    def test_free_run_makes_no_paid_call(self):
        client, seen = self._client()
        code = contacts.run("https://careers.umicore.com/job/x/ESG-Operations-Specialist",
                            client=client)
        self.assertEqual(code, 0)
        called = " ".join(s["url"] for s in seen)
        self.assertNotIn("preview", called)

    def test_preview_run_reveals_the_email(self):
        client, seen = self._client()
        code = contacts.run("https://careers.umicore.com/job/x/ESG-Operations-Specialist",
                            client=client, preview=True)
        self.assertEqual(code, 0)
        self.assertTrue(any("preview" in s["url"] for s in seen))

    def test_unidentified_employer_stops_before_spending_credits(self):
        client, seen = self._client()
        code = contacts.run(
            "https://www.eurobrussels.com/job_display/1/Policy_Trainee",
            client=client)
        self.assertEqual(code, 2)
        self.assertEqual(seen, [])

    def test_company_override_rescues_an_aggregator_link(self):
        client, seen = self._client()
        code = contacts.run(
            "https://www.eurobrussels.com/job_display/1/Policy_Trainee",
            client=client, company="Umicore", country="Belgium")
        self.assertEqual(code, 0)
        self.assertTrue(any("resolve" in s["url"] for s in seen))

    def test_empty_audience_stops_with_advice(self):
        transport, _ = stub({"/organization/resolve": (200, {"companies": []}),
                             "/contact/count": (200, {"total": 0})})
        client = RevenueBaseClient(api_key="k", transport=transport)
        code = contacts.run("https://careers.umicore.com/job/x/ESG-Operations-Specialist",
                            client=client)
        self.assertEqual(code, 3)

    def test_csv_is_written_with_one_row_per_person(self):
        import tempfile
        client, _ = self._client()
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "people.csv"
            contacts.run("https://careers.umicore.com/job/x/ESG-Operations-Specialist",
                         client=client, out=out)
            text = out.read_text(encoding="utf-8")
        self.assertIn("name,title,level", text)
        self.assertIn("Sofie Peeters", text)


class EnvFileTest(unittest.TestCase):
    """A key pasted into .env must work without being exported.

    This is how the feature was first used, and it failed: the code read
    os.environ directly while the rest of the repo reads .env through
    auth.env(). The bug is invisible on a machine where the variable happens
    to be exported, which is exactly why it needs a test.
    """

    def setUp(self):
        import os
        self._saved_os = os.environ.pop("REVENUEBASE_API_KEY", None)
        auth.reset()

    def tearDown(self):
        import os
        if self._saved_os is not None:
            os.environ["REVENUEBASE_API_KEY"] = self._saved_os
        auth.reset()

    def test_env_file_is_read_when_the_variable_is_not_exported(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text(
                "REVENUEBASE_API_KEY=rb_from_file\n", encoding="utf-8")
            auth.reset()
            auth._ENV_CACHE = None
            auth.ENV_FILE = env_path
            try:
                self.assertEqual(auth.env("REVENUEBASE_API_KEY"), "rb_from_file")
            finally:
                auth.ENV_FILE = auth.ENV_FILE

    def test_real_environment_wins_over_the_file(self):
        """CI and shells must be able to override without editing .env."""
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text("REVENUEBASE_API_KEY=from_file\n",
                                encoding="utf-8")
            auth._ENV_CACHE = None
            auth.ENV_FILE = env_path
            import os
            os.environ["REVENUEBASE_API_KEY"] = "from_shell"
            try:
                self.assertEqual(auth.env("REVENUEBASE_API_KEY"), "from_shell")
            finally:
                os.environ.pop("REVENUEBASE_API_KEY", None)

    def test_the_key_reaches_the_x_key_header(self):
        """End to end: .env -> run() -> header, with no client injected."""
        from job_finder import revenuebase
        sent = []

        def fake(url, headers, body, timeout):
            sent.append(headers.get("X-Key"))
            if url.endswith("/organization/resolve"):
                return 200, '{"companies": []}'
            if url.endswith("/contact/count"):
                return 200, '{"total": 1, "withEmail": 1}'
            return 200, '{"rows": []}'

        original = revenuebase._transport_urllib
        revenuebase._transport_urllib = fake
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text("REVENUEBASE_API_KEY=rb_e2e\n", encoding="utf-8")
            auth._ENV_CACHE = None
            auth.ENV_FILE = env_path
            try:
                code = contacts.run(
                    "https://careers.umicore.com/job/x/ESG-Operations-Specialist")
            finally:
                revenuebase._transport_urllib = original
        self.assertEqual(code, 0)
        self.assertTrue(sent)
        self.assertEqual(set(sent), {"rb_e2e"})

    def test_missing_key_message_names_the_file_it_looked_in(self):
        """The failure has to say where it looked, or the user cannot fix it."""
        import io
        import contextlib
        from job_finder import revenuebase
        auth._ENV_CACHE = None
        with tempfile_dir_without_env() as missing:
            auth.ENV_FILE = missing
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                contacts.run(
                    "https://careers.umicore.com/job/x/ESG-Operations-Specialist")
        self.assertIn("REVENUEBASE_API_KEY", err.getvalue())
        self.assertIn(".env", err.getvalue())


class TitleTermsTest(unittest.TestCase):
    def test_french_market_gets_french_terms(self):
        terms = contacts.terms_for("France")
        self.assertIn("Développement Durable", terms)

    def test_unknown_country_falls_back_to_english(self):
        self.assertIn("Sustainability", contacts.terms_for("Atlantis"))


if __name__ == "__main__":
    unittest.main()
