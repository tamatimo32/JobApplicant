"""The ``contact`` command: one job URL in, a ranked list of people out.

The flow, and why it is in this order:

1. **Read the posting URL.** Cheap, offline. Gives the employer, the country and
   often the city, and tells us whether the URL is the employer's own site, an
   ATS tenant, or an aggregator that merely lists the job.
2. **Confirm the employer with RevenueBase's resolver.** A name typed by a human
   ("Bureau Veritas") and the canonical record are not always identical, and the
   contact filter is only as good as the company name in it. Resolving first also
   surfaces the industry and HQ country, which disambiguate "Arcadis" the design
   firm from "Arcadis" the anything-else.
3. **Count, free.** If the audience is 0 the filter is wrong and no credits
   should be spent discovering that.
4. **Show a free masked sample.** Names and titles are not masked; emails are.
   That is enough to check the list is the right *kind* of people.
5. **Only then preview, if asked.** ``--preview`` spends credits to reveal real
   emails and LinkedIn URLs.

Every step prints what it is about to send, so a wrong guess is visible before
it costs anything.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Optional

from . import auth
from .jobpage import JobPage, parse_job_url
from .revenuebase import (
    MissingKey, Person, RevenueBaseClient, RevenueBaseError,
    cond, group, person_from_row, rank_people, tier_for,
)

# Titles to look for, per country, in the language the company will post in.
# These are filters, not guesses: they widen the net for the *right* people.
TITLE_TERMS = {
    "Belgium": ("Talent Acquisition", "Recruiter", "HR Manager",
                "Sustainability", "Environment", "ESG", "HSE", "QHSE"),
    "Luxembourg": ("Talent Acquisition", "Recruiter", "HR Manager",
                   "Sustainability", "Environment", "ESG", "HSE"),
    "France": ("Talent Acquisition", "Chargé de recrutement", "RH",
               "Développement Durable", "Environnement", "RSE", "QHSE"),
    "Netherlands": ("Talent Acquisition", "Recruiter", "HR Manager",
                    "Duurzaamheid", "Milieu", "ESG", "HSE"),
    "default": ("Talent Acquisition", "Recruiter", "HR Manager",
                "Sustainability", "Environment", "ESG", "HSE"),
}


def terms_for(country: str) -> tuple[str, ...]:
    return TITLE_TERMS.get(country, TITLE_TERMS["default"])


def _eq_or_contains(column: str, value: str) -> dict:
    """Exact first: a company filter that also matches substrings is worse."""
    return cond(column, "eq", value)


def build_filter(page: JobPage, company: str, country: str,
                 titles: tuple[str, ...], city: str = "") -> dict:
    """Who to look for: at this company, in this country, in these functions.

    Deliberately *not* filtered on seniority beyond excluding executives, and
    deliberately not filtered on email presence: ``hasEmail`` is reported so the
    ranking can prefer people with one, but hiding everyone else would silently
    drop the hiring manager when the recruiter has no email on file.
    """
    children = [_eq_or_contains("COMPANY_NAME_ORG", company)]
    if country:
        children.append(cond("COUNTRY_NAME_PER", "eq", country))
    if city:
        # Only when the user asked for it: a detected city is a hint, an
        # explicit --city is an instruction, and honouring it can empty the list.
        children.append(cond("CITY_PER", "eq", city))
    children.append(group(*[cond("JOB_TITLE_PER", "contains", t) for t in titles],
                          op="OR"))
    return group(*children)


def run(url: str, api_key: str = "", country: str = "", company: str = "",
        city: str = "", titles: Optional[tuple[str, ...]] = None,
        preview: bool = False, limit: int = 25, as_json: bool = False,
    dry_run: bool = False,
        client: Optional[RevenueBaseClient] = None,
        out: Optional[Path] = None) -> int:
    """Return a process exit code. Kept free of argparse so it can be tested."""

    def say(msg: str = "") -> None:
        # flush so the header stays above anything written to stderr
        if not as_json:
            print(msg, flush=True)

    page = parse_job_url(url)
    employer = company or page.employer
    country = country or page.country

    say()
    say(f"job      {page.job_title or '(title not on the URL)'}")
    say(f"employer {employer or '(not identified, pass --company)'}")
    say(f"country  {country or '(not identified, pass --country)'}"
        + (f"   city {page.location}" if page.location else ""))
    say(f"source   {page.host}"
        + (f"  via {page.ats}" if page.ats else ""))
    for note in page.notes:
        say(f"         note: {note}")
    say()

    if not employer:
        print("I could not tell which company this posting is for, and a "
              "contact search without a company returns strangers.\n"
              "Re-run with --company \"Exact Company Name\".", file=sys.stderr)
        return 2

    if dry_run:
        # Everything below this point costs either time or credits, so a user
        # who is unsure about the parse can see the request first.
        planned = build_filter(page, employer, country,
                               titles or terms_for(country), city)
        say("dry run: nothing was sent, no key needed")
        say("filter that would be sent:")
        say(json.dumps(planned, indent=2, ensure_ascii=False))
        return 0

    if client is None:
        # auth.env() reads the process environment first, then the git-ignored
        # .env file, so a key kept in .env works without export.
        key = api_key or auth.env("REVENUEBASE_API_KEY")
        client = RevenueBaseClient(api_key=key)

    resolved_name = employer
    resolved_country = country
    try:
        matches = client.resolve_organization(employer, country=country)
        if matches:
            best = matches[0]
            resolved_name = (best.get("company_name")
                             or best.get("COMPANY_NAME") or employer)
            resolved_country = (best.get("headquarters_country")
                                or best.get("COUNTRY_NAME_ORG") or country)
            score = best.get("similar_score")
            say(f"resolved {resolved_name}"
                + (f" (similarity {score})" if score is not None else "")
                + (f", HQ {resolved_country}" if resolved_country else ""))
            for alt in matches[1:3]:
                name = alt.get("company_name") or alt.get("COMPANY_NAME")
                if name:
                    say(f"         also considered: {name}")
    except MissingKey:
        print("No RevenueBase API key found.\n"
              f"  looked in: the REVENUEBASE_API_KEY environment variable, "
              f"and {auth.ENV_FILE}\n"
              "  fix: add REVENUEBASE_API_KEY=... to .env, or pass --api-key\n"
              "  inspect: --dry-run prints the request without needing a key",
              file=sys.stderr, flush=True)
        return 1
    except RevenueBaseError as exc:
        say(f"resolver failed ({exc.status}), continuing with '{employer}'")

    filters = build_filter(page, resolved_name, resolved_country,
                           titles or terms_for(resolved_country),
                           city if city else "")

    if as_json:
        return _emit_json(page, resolved_name, resolved_country, filters,
                          client, preview, limit, out)

    try:
        counts = client.count(filters)
    except MissingKey:
        print("No RevenueBase API key found. Add REVENUEBASE_API_KEY=... "
              f"to {auth.ENV_FILE}, or pass --api-key.", file=sys.stderr, flush=True)
        return 1
    except RevenueBaseError as exc:
        print(f"count failed: {exc}", file=sys.stderr)
        return 1

    total = counts.get("total", 0)
    with_email = counts.get("withEmail", 0)
    say(f"\naudience {total} people, {with_email} with an email on file")
    if not total:
        say("\nNobody matched. The company name or country is probably not the "
            "one RevenueBase uses. Try --company with the legal name, or drop "
            "--country.")
        return 3

    try:
        rows = (client.preview(filters, limit=limit) if preview
                else client.view(filters, limit=min(limit, 100)))
    except RevenueBaseError as exc:
        print(f"contact search failed: {exc}", file=sys.stderr)
        return 1

    people = rank_people([person_from_row(r) for r in rows],
                         job_title=page.job_title)
    _print_table(people, preview=preview)

    if not preview:
        say("\nThis sample is free and masked: names and titles are real, emails "
            "are not.\nRe-run with --preview to reveal verified emails and "
            "LinkedIn URLs (this spends credits).")

    if out:
        _write_csv(people, out)
        say(f"\nwrote {out}")
    return 0


SECTION_TITLES = {
    "recruiter": "HR, first line: the people who read applications",
    "HR leadership": "HR leadership: owns the process, not the inbox",
    "hiring team": "The team you would join",
    "elsewhere": "Others with a matching title",
}


def _print_table(people: list[Person], preview: bool) -> None:
    """One section per band, in the order the user asked to see them."""
    print()
    header = f"{'#':>2}  {'rank':>4}  {'name':<24} {'title':<42} {'contact':<30}"
    current = None
    shown = 0
    for p in people:
        band, label = tier_for(p)
        if label != current:
            current = label
            title = SECTION_TITLES.get(label, label)
            print()
            print(title)
            print("-" * max(len(title), 40))
            print(header)
            print("-" * len(header))
        shown += 1
        contact = p.email or ("linkedin" if p.linkedin else
                              ("email on file" if p.has_email else "-"))
        print(f"{shown:>2}  {p.rank:>4}  {p.name[:24]:<24} {p.title[:42]:<42} "
              f"{contact[:30]:<30}")
        if p.linkedin and preview:
            print(f"{'':>34}{p.linkedin}")
        if p.why:
            print(f"{'':>34}{', '.join(p.why)}")
    if not people:
        print("No people matched.")


def _write_csv(people: list[Person], path: Path) -> None:
    import csv
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = list(people[0].to_row()) if people else [
        "name", "title", "level", "function", "company", "linkedin", "email",
        "city", "country", "has_email", "has_mobile", "rank", "why"]
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        for p in people:
            writer.writerow(p.to_row())


def _emit_json(page: JobPage, company: str, country: str, filters: dict,
               client: RevenueBaseClient, preview: bool, limit: int,
               out: Optional[Path]) -> int:
    """Machine-readable mode: the request and whatever rows we are allowed."""
    payload = {
        "job": {"url": page.url, "title": page.job_title},
        "employer": {"input": page.employer, "resolved": company,
                     "country": country, "confidence": page.confidence},
        "filter": filters,
    }
    try:
        payload["count"] = client.count(filters)
        rows = (client.preview(filters, limit=limit) if preview
                else client.view(filters, limit=min(limit, 100)))
        payload["people"] = [person_from_row(r).to_row() for r in rows]
    except RevenueBaseError as exc:
        payload["error"] = {"status": exc.status, "body": exc.body[:500]}
    text = json.dumps(payload, indent=2, ensure_ascii=False)
    if out:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + "\n", encoding="utf-8")
        print(f"wrote {out}")
    else:
        print(text)
    return 0
