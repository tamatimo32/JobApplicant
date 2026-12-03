"""Verify that a fetched page is a real job posting and extract its content.

Listing pages often mix real vacancy links with company navigation headers,
department overviews, culture blurbs and employee testimonials ("Meet Sarah
Janssens"). Opening each candidate link and checking the destination page for
actual job-posting structure (JSON-LD ``JobPosting`` or generic vacancy
sections: responsibilities/role, requirements/profile, contract/offer, and
application instructions) keeps non-job pages out of the report and gives the
scorer the real job description instead of a link title alone.
"""

from __future__ import annotations

import re
import urllib.parse as up
from dataclasses import dataclass, field
from datetime import date
from typing import Optional

from . import html as H
from .dates import parse_date, parse_deadline, parse_posted_date
from .model import fold

# --------------------------------------------------------------------------- #
# role vocabulary (distinct from industry/topic nouns like "water" or "energy")
# --------------------------------------------------------------------------- #

ROLE_WORDS = re.compile(
    r"\b("
    # English roles & seniority
    r"intern|interns|internship|trainee|traineeship|graduate|junior|analyst|"
    r"consultant|officer|assistant|advisor|adviser|specialist|engineer|"
    r"bioengineer|researcher|scientist|coordinator|programme manager|"
    r"program manager|project manager|manager|director|associate|technician|"
    r"auditor|inspector|architect|planner|developer|administrator|official|"
    r"agent|expert|phd|postdoc|fellow|fellowship|apprentice|lecturer|"
    r"professor|counsel|jurist|lawyer|economist|statistician|volunteer|"
    r"head of|team lead|project lead|tech lead|delivery lead|program lead|"
    r"programme lead|lead|vice president|"
    # French
    r"stage|stagiaire|analyste|conseiller|conseillere|ingenieur|ingenieure|"
    r"bioingenieur|charge de mission|chargee de mission|charge de projet|"
    r"chargee de projet|chef de projet|gestionnaire|technicien|technicienne|"
    r"responsable|directeur|directrice|collaborateur|collaboratrice|"
    r"auditeur|auditrice|chercheur|chercheuse|doctorant|doctorante|"
    r"coordinateur|coordinatrice|alternant|alternance|apprenti|experte|"
    r"juriste|administrateur|economiste|"
    # Dutch
    r"deskundige|analist|adviseur|preventieadviseur|medewerker|stagiair|"
    r"onderzoeker|teamlead|projectleider|werfleider|projectcoordinator|"
    r"milieucoordinator|werfcoordinator|verantwoordelijke|bio ingenieur|"
    r"technicus|inspecteur|ontwerper|toezichter|meteropnemer|functionaris|"
    r"jobstudent|werkstudent|"
    # German
    r"praktikant|praktikantin|praktikum|berater|beraterin|ingenieurin|"
    r"referent|referentin|projektleiter|projektleiterin|sachbearbeiter|"
    r"sachbearbeiterin|mitarbeiter|mitarbeiterin|spezialist|koordinator|"
    r"leiter|leiterin"
    r")\b"
)

# Dutch and German compound role nouns ("milieudeskundige", "wateringenieur",
# "duurzaamheidsadviseur", "umweltingenieur", "datenanalyst"). The suffix MUST
# be an actual role noun, never a topic noun like "duurzaamheid".
ROLE_COMPOUND = re.compile(
    r"\b[a-z]{3,}(intern|trainee|analyst|analist|consultant|officer|"
    r"assistant|advisor|adviseur|specialist|engineer|ingenieur|researcher|"
    r"onderzoeker|coordinator|manager|deskundige|medewerker|stagiair|"
    r"stagiaire|technicien|technicus|responsable|gestionnaire|"
    r"verantwoordelijke|auditeur|berater|referent|leiter|praktikant|"
    r"mitarbeiter)\b"
)


def has_role_word(text: str) -> bool:
    f = fold(text)
    return bool(ROLE_WORDS.search(f) or ROLE_COMPOUND.search(f))


# --------------------------------------------------------------------------- #
# company headers, careers-hub titles, and non-posting URLs
# --------------------------------------------------------------------------- #

_HUB_WORDS = {
    # career / job nouns
    "career", "careers", "carriere", "carrieres", "karriere",
    "job", "jobs", "vacanc", "vacancy", "vacancies", "vacature", "vacatures",
    "emploi", "emplois", "offre", "offres", "stelle", "stellen",
    "stellenangebote", "stellenangebot", "offene",
    "opening", "openings", "position", "positions", "opportunity", "opportunities",
    "stage", "stages", "internship", "internships", "praktikum",
    # generic verbs & nav labels
    "work", "working", "werken", "travailler", "arbeite", "arbeiten",
    "join", "joining", "rejoindre", "rejoignez", "apply", "postuler", "solliciteren",
    "solliciteer", "bewerben", "spontaneous", "spontane", "spontanee", "unsolicited",
    "us", "nous", "ons", "uns", "team", "equipe", "teams",
    "our", "notre", "nos", "onze", "unsere", "unser", "your", "votre", "jouw", "je",
    "welcome", "welkom", "bienvenue", "willkommen",
    "home", "accueil", "startseite", "index", "portal", "hub", "overview",
    "about", "propos", "over", "uber", "discover", "decouvrez", "ontdek",
    "culture", "cultuur", "kultur", "values", "valeurs", "waarden",
    "life", "vie", "leven", "leben", "people", "mensen", "colleagues", "collegas",
    "talent", "talents", "toptalent", "early", "experienced", "candidates", "students",
    "search", "zoeken", "recherche", "suche", "results", "resultats",
    "all", "alle", "toutes", "tous", "current", "open", "available", "view",
    "see", "why", "pourquoi", "waarom", "warum", "contact", "news", "blog",
    "benefits", "avantages", "troeven", "diversity", "inclusion",
    "faq", "faqs", "rethink", "rethinking", "future", "avenir", "toekomst",
    "ambition", "ambitions", "curiosity", "difference", "journey", "aventure",
    "switch", "forward", "together", "samen", "ensemble", "growing", "grow",
    "passionate", "passion", "dream", "droom", "reve", "recrutement", "recruitment",
    "vacances", "academiques", "scientifiques",
    # prepositions, articles & corporate/geographic suffixes
    "at", "in", "for", "with", "to", "of", "and", "or", "the", "a", "an", "by",
    "chez", "pour", "avec", "dans", "en", "de", "du", "des", "la", "le", "les",
    "bij", "voor", "met", "op", "het", "een", "van", "naar",
    "bei", "fur", "mit", "und", "der", "die", "das",
    "belgium", "belgique", "belgie", "luxembourg", "luxemburg",
    "switzerland", "suisse", "schweiz", "australia", "new", "zealand", "uae",
    "dubai", "abu", "dhabi", "brussels", "bruxelles", "europe", "global",
    "international", "group", "groupe", "holding", "nv", "sa", "bv", "srl",
    "gmbh", "ag", "ltd", "inc", "be", "eu", "com", "org", "nl", "fr",
}

_SINGLE_GENERIC_TITLES = {
    "careers", "career", "jobs", "job", "vacancies", "vacancy", "vacatures",
    "vacature", "emploi", "emplois", "carriere", "carrieres", "karriere",
    "stellenangebote", "internships", "internship", "stage", "stages",
    "apply", "postuler", "solliciteren", "bewerben", "home", "accueil",
    "contact", "about", "team", "people", "culture", "benefits",
    "single position", "job details", "job description", "position details",
    "vacancy details", "functiedetails", "vacaturedetails",
    "detail de l offre", "stellenbeschreibung", "faqs", "faq",
}

_HUB_SLOGAN_RE = re.compile(
    r"\b("
    r"deel uit(?: te)? maken van|maken van ons team|faire partie de notre|"
    r"part of our team|join our team|rejoignez notre equipe|"
    r"rethink(?:ing)? your|shape the future|build the future|"
    r"frequently asked questions|veelgestelde vragen|foire aux questions|"
    r"spontane vacature|spontane sollicitatie|spontaneous application|"
    r"candidature spontanee|open sollicitatie|job alert|vacature alert|"
    r"every open position|every position currently open"
    r")\b"
)

_LEADING_LABEL_PREFIX = re.compile(
    r"^(?:vacature|vacancy(?:\s+title|\s+notice)?|job\s+opening|"
    r"offre\s+d['’ ]emploi|stellenangebot|postuler|apply|solliciteer)\s*[:–—-]\s*",
    re.IGNORECASE,
)

_TLD_SUFFIX = re.compile(r"\.(?:be|eu|com|org|net|nl|fr|de|lu|ch|io|co)\b", re.I)


def _strip_tld(name: str) -> str:
    return _TLD_SUFFIX.sub("", name or "")


def _employer_tokens(employer: str) -> set[str]:
    if not employer:
        return set()
    core = _strip_tld(re.sub(r"\s*\(.*?\)", " ", employer))
    return {t for t in fold(core).split() if len(t) >= 2}


def clean_title(text: str, employer: str = "") -> str:
    """Clean a scraped title while keeping legitimate hyphenated role names."""
    text = re.sub(r"\s+", " ", text or "").strip(" -|–—·•\n\t")
    if not text:
        return ""

    stripped_prefix = _LEADING_LABEL_PREFIX.sub("", text).strip()
    if len(stripped_prefix) >= 6:
        text = stripped_prefix

    emp_fold = fold(_strip_tld(re.sub(r"\s*\(.*?\)", "", employer))).strip() if employer else ""

    def _is_brand_or_hub_piece(piece: str) -> bool:
        fp = fold(_strip_tld(piece))
        if not fp:
            return True
        if emp_fold and (fp == emp_fold or emp_fold in fp and len(fp) <= len(emp_fold) + 12):
            return True
        toks = set(fp.split())
        return bool(toks) and toks.issubset(_HUB_WORDS)

    for sep in (" | ", " – ", " — ", " · "):
        if sep in text:
            parts = [p.strip() for p in text.split(sep) if p.strip()]
            if len(parts) >= 2:
                # If the first segment is just the company name ("Aquafin | Milieudeskundige")
                # and the second segment is not a hub label, take the second segment.
                if emp_fold and fold(parts[0]) == emp_fold and not _is_brand_or_hub_piece(parts[1]):
                    text = parts[1]
                    break
                if _is_brand_or_hub_piece(parts[-1]) and not _is_brand_or_hub_piece(parts[0]):
                    text = parts[0]
                    break
                if sep in (" | ", " · ") and len(parts[0]) > 12:
                    text = parts[0]
                    break

    # Strip trailing " - Employer" without harming "Junior Analyst - Renewable Fuels"
    if " - " in text and emp_fold:
        parts = [p.strip() for p in text.split(" - ") if p.strip()]
        if len(parts) >= 2 and fold(_strip_tld(parts[-1])) == emp_fold:
            text = " - ".join(parts[:-1])
        elif len(parts) >= 2 and fold(_strip_tld(parts[0])) == emp_fold:
            text = " - ".join(parts[1:])

    return text.strip(" -|–—·•\n\t")


def is_header_or_hub_title(title: str, employer: str = "") -> bool:
    """True when *title* is a company header, careers hub, or nav label."""
    f = fold(_strip_tld(title))
    if len(f) < 3:
        return True
    if f in _SINGLE_GENERIC_TITLES:
        return True
    if _HUB_SLOGAN_RE.search(f):
        return True

    if employer:
        emp_full = fold(_strip_tld(employer))
        emp_core = fold(_strip_tld(re.sub(r"\s*\(.*?\)", "", employer)))
        if f in {emp_full, emp_core}:
            return True

    emp_toks = _employer_tokens(employer)
    remaining = [w for w in f.split() if w not in emp_toks]
    if not remaining:
        return True
    # Every remaining word is a generic careers/navigation/company word
    if all(w in _HUB_WORDS for w in remaining):
        return True

    # Marketing headers like "Search 124 jobs", "42 vacatures", "Page not found"
    if re.match(r"^(\d+\s+)?(open\s+|available\s+)?(jobs?|vacancies|vacatures|offres?|positions?|results?|traineeships?)\b", f):
        return True
    # Question-form career splash titles ("Ready for your next step?", "Looking for a challenge?")
    if "?" in (title or "") and not has_role_word(title):
        return True
    if re.search(r"\b(page not found|404|not found|introuvable|niet gevonden|"
                 r"cookie policy|privacy policy|all rights reserved)\b", f):
        return True
    return False


_NON_POSTING_PATH = re.compile(
    r"/("
    r"about|about-us|over-ons|a-propos|uber-uns|who-we-are|"
    r"contact|contact-us|contactez-nous|"
    r"privacy|cookies?|terms|legal|mentions-legales|impressum|gdpr|sitemap|faqs?|"
    r"blog|news|actualites|nieuws|press|events|webinars|publications|media|"
    r"stor(y|ies)|testimonials?|temoignages?|getuigenissen?|ambassadors?|"
    r"our-people|people|our-team|meet-the-team|meet-our-people|equipe|ons-team|"
    r"werknemers|medewerkers|collaborateurs|mitarbeiter|"
    r"leadership|management-team|board|governance|directory|authors|speakers|"
    r"our-culture|culture|life-at[-a-z0-9]*|why-join[-a-z0-9]*|why-work[-a-z0-9]*|"
    r"waarom-werken[-a-z0-9]*|benefits|troeven[-a-z0-9]*|"
    r"values|diversity|inclusion|sustainability-report|annual-report|"
    r"career-advice|career-paths?|explore-our-careers|"
    r"services|products|solutions|projects|case-studies|clients|sectors|"
    r"login|log-in|signin|sign-in|register|signup|account|forgot-password|membership|"
    r"job-alerts?|jobalerts?|vacature-alerts?|alertes?-emploi|saved-jobs|saved-vacancies|talent-network|"
    r"job-fairs?|salon-emploi|career-events?|"
    r"post-a-job|post-job|ajouter-une-offre|recruiter|"
    r"spontaneous(?:-application)?|open-application|candidature-spontanee|spontaan-solliciteren"
    r")(/|$|\.)",
    re.IGNORECASE,
)

_ERROR_PAGE_URL = re.compile(
    r"(?:^|/)(?:error|errorpage|errors|notfound|not-found|page-not-found|404|500)(?:/|$|\?|\.[a-z0-9]{2,5}$)"
    r"|[?&](?:errortype|error_code|errorcode)=",
    re.IGNORECASE,
)


def is_error_page_url(url: str) -> bool:
    """True when *url* points to an HTTP/CMS error or exception page."""
    if not url:
        return True
    try:
        sp = up.urlsplit(url)
    except ValueError:
        return True
    target = (sp.path or "/") + (("?" + sp.query) if sp.query else "")
    return bool(_ERROR_PAGE_URL.search(target))

# Bare careers/jobs hub paths with no specific job slug or id after them
_BARE_HUB_END = re.compile(
    r"^/(?:[a-z]{2}(?:-[a-z]{2})?/)?"
    r"(?:about(?:-us)?/)?"
    r"(?:careers?|jobs?|vacancies|vacatures?|werken-bij[-a-z0-9]*|"
    r"carrieres?|emplois?|offres?-d?-?emploi|karriere|stellenangebote?|"
    r"join-us|work-with-us|open-positions|job-search|search-jobs)"
    r"(?:/(?:index|home|search|all|overview|experienced-candidates))?/?$",
    re.IGNORECASE,
)

_JOB_QUERY_PARAM = re.compile(
    r"(?:^|&)(?:job[_-]?id|gh_jid|jid|id|position[_-]?id|req(?:uisition)?[_-]?id|vacancy[_-]?id|post[_-]?id)=[^&]+",
    re.IGNORECASE,
)

_BAD_EXT = re.compile(
    r"\.(?:jpg|jpeg|png|gif|svg|webp|ico|css|js|json|xml|zip|gz|mp4|mp3|ics)$",
    re.IGNORECASE,
)


def _norm_url(url: str) -> str:
    s = up.urlsplit(url)
    path = s.path.rstrip("/") or "/"
    return up.urlunsplit((s.scheme.lower(), s.netloc.lower().removeprefix("www."),
                          path, s.query, ""))


def is_non_posting_url(url: str, base_url: str = "") -> bool:
    """True when *url* points to site chrome, a hub root, or a non-job page."""
    if not url or not url.lower().startswith("http"):
        return True
    if is_error_page_url(url):
        return True
    parts = up.urlsplit(url)
    path = parts.path or "/"
    if _BAD_EXT.search(path):
        return True

    if base_url:
        nu, nb = _norm_url(url), _norm_url(base_url)
        if nu == nb:
            return True
        su, sb = up.urlsplit(nu), up.urlsplit(nb)
        # Parent/root breadcrumb of the listing page is never a child posting
        if su.netloc == sb.netloc and not parts.query:
            if sb.path.startswith(su.path.rstrip("/") + "/"):
                return True

    # Site root or bare language root (/en, /fr-be) without a job query param
    if re.match(r"^/(?:[a-z]{2}(?:-[a-z]{2})?/?)?$", path, re.I) and not _JOB_QUERY_PARAM.search(parts.query):
        return True

    if _NON_POSTING_PATH.search(path):
        return True

    if _BARE_HUB_END.match(path) and not _JOB_QUERY_PARAM.search(parts.query):
        return True

    return False


# --------------------------------------------------------------------------- #
# generic job-posting content signals ("keywords of a random job posting")
# --------------------------------------------------------------------------- #

JOB_SIGNAL_CATEGORIES: dict[str, list[tuple[str, re.Pattern]]] = {
    "role_mission": [
        (label, re.compile(pat)) for label, pat in [
            ("responsibilities", r"\b(key |main |your )?responsibilities\b"),
            ("your role", r"\b(your role|about the role|the role|role overview|role description|role accountabilities|key accountabilities|in this role)\b"),
            ("job description", r"\b(job description|position summary|position overview|job summary|what you will do|what you ll do|your tasks|key duties|main duties|duties and responsibilities)\b"),
            ("official notice", r"\b(vacancy notice|vacancy title|reference number|institution agency)\b"),
            ("reporting to", r"\b(you will be responsible|reporting to)\b"),
            ("vos missions", r"\b(vos missions|votre mission|missions principales|missions et responsabilites|description du poste|a propos du poste|le poste|vos responsabilites|taches principales|en quoi consiste le job)\b"),
            ("votre role", r"\b(votre role|vous serez charge|vous aurez pour mission|rattache a|rattache au)\b"),
            ("functieomschrijving", r"\b(jouw functie|functieomschrijving|functiebeschrijving|takenpakket|jouw taken|wat ga je doen|wat houdt de job in|de job in het kort|over de job|inhoud van de functie|taken en verantwoordelijkheden|je belangrijkste verantwoordelijkheden|verantwoordelijkheden|je staat in voor|over de functie|in deze functie)\b"),
            ("ihre aufgaben", r"\b(ihre aufgaben|deine aufgaben|aufgabenbereich|stellenbeschreibung|was sie erwartet|was dich erwartet|tatigkeitsbereich)\b"),
        ]
    ],
    "profile_requirements": [
        (label, re.compile(pat)) for label, pat in [
            ("requirements", r"\b(requirements|qualifications|minimum qualifications|preferred qualifications|qualifications experience|qualifications special skills|required skills|essential skills|eligibility and selection criteria|selection criteria)\b"),
            ("your profile", r"\b(your profile|candidate profile|who you are|what you bring|skills and experience)\b"),
            ("we are looking for", r"\b(we are looking for|what we are looking for|who we are looking for)\b"),
            ("degree / experience", r"\b(bachelor s degree|master s degree|degree in|years of experience|proven experience|fluent in|proficiency in)\b"),
            ("votre profil", r"\b(votre profil|profil recherche|competences requises|prerequis|nous recherchons|ce que nous recherchons|vous justifiez|vous disposez)\b"),
            ("diplome / experience", r"\b(diplome|bac \+|annees d experience|premiere experience|maitrise du|maitrise de)\b"),
            ("jouw profiel", r"\b(jouw profiel|je profiel|het profiel|gezocht profiel|ideale collega|ideale kandidaat|vereisten|functie eisen|wat verwachten wij|wij zoeken|we zoeken|wie zoeken wij|wie zoeken we|wie ben jij|wat breng je mee|wat je meebrengt|je beschikt over|vereist)\b"),
            ("diploma / ervaring", r"\b(diploma|masterdiploma|bachelordiploma|master|bachelor|jaren? ervaring|goede kennis van)\b"),
            ("ihr profil", r"\b(ihr profil|dein profil|anforderungsprofil|anforderungen|qualifikationen|was sie mitbringen|wir suchen|abgeschlossenes studium|berufserfahrung)\b"),
        ]
    ],
    "offer_contract": [
        (label, re.compile(pat)) for label, pat in [
            ("what we offer", r"\b(what we offer|we offer|our offer|competitive salary|salary package|remuneration)\b"),
            ("contract / hours", r"\b(full time|part time|permanent contract|fixed term|temporary contract|temporary agent|contract agent|contract staff|function group|place of employment|duty station|employment type|hybrid working)\b"),
            ("nous offrons", r"\b(nous offrons|ce que nous offrons|notre offre|nos avantages|package salarial|salaire attractif)\b"),
            ("cdi / cdd / temps plein", r"\b(cdi|cdd|temps plein|temps partiel|contrat a duree|cheques repas|lieu de travail|type de contrat)\b"),
            ("wij bieden", r"\b(wij bieden|wat wij jou bieden|wat wij bieden|wat we bieden|wat bieden wij|wat bieden we|ons aanbod|arbeidsvoorwaarden|verloning|loonpakket|salarispakket|marktconform)\b"),
            ("voltijds / contract", r"\b(voltijds|deeltijds|onbepaalde duur|bepaalde duur|vast contract|maaltijdcheques|bedrijfswagen|mobiliteitsbudget|plaats van tewerkstelling)\b"),
            ("wir bieten", r"\b(wir bieten|was wir bieten|unser angebot|vollzeit|teilzeit|unbefristet|befristet|festanstellung|arbeitsort)\b"),
        ]
    ],
    "apply_cta": [
        (label, re.compile(pat)) for label, pat in [
            ("apply", r"\b(apply now|apply online|apply for this|apply today|how to apply|submit your application|send your cv|send your resume|upload your cv|cover letter|motivation letter|application deadline|closing date|closing date for applications|eu cv online|recruitment process|equal opportunity employer)\b"),
            ("postuler", r"\b(postuler|postulez|candidatez|comment postuler|envoyer votre candidature|envoyez votre candidature|envoyez votre cv|envoyez nous votre cv|attendons votre cv|attendons vos candidatures|lettre de motivation|date limite de candidature|processus de recrutement|offre d emploi)\b"),
            ("solliciteren", r"\b(soll?iciteer|soll?iciteren|hoe solliciteren|stuur je cv|stuur jouw cv|mail je cv|bezorg ons je cv|motivatiebrief|sollicitatieprocedure|selectieprocedure|uiterste inschrijvingsdatum|reageer voor|interesse in deze functie)\b"),
            ("bewerben", r"\b(jetzt bewerben|online bewerben|bewerben sie sich|bewerbung|lebenslauf|motivationsschreiben|bewerbungsfrist|stellenanzeige)\b"),
        ]
    ],
}

# Explicit recruitment intent: never appears in employee bios or product pages
_RECRUITMENT_INTENT = re.compile(
    r"\b("
    r"responsibilities|your role|about the role|role description|role accountabilities|"
    r"job description|what you will do|duties and responsibilities|vacancy notice|vacancy title|"
    r"requirements|qualifications|your profile|candidate profile|who you are|selection criteria|"
    r"we are looking for|what we offer|permanent contract|fixed term|temporary agent|contract agent|contract staff|"
    r"apply now|apply online|apply for this|submit your application|send your cv|"
    r"how to apply|application deadline|closing date|eu cv online|"
    r"vos missions|votre mission|missions et responsabilites|description du poste|"
    r"votre profil|profil recherche|competences requises|nous recherchons|"
    r"nous offrons|package salarial|cdi|cdd|"
    r"postuler|postulez|candidatez|envoyer votre candidature|envoyez votre cv|"
    r"attendons votre cv|attendons vos candidatures|lettre de motivation|"
    r"jouw functie|functieomschrijving|takenpakket|de job in het kort|over de job|"
    r"je belangrijkste verantwoordelijkheden|wat houdt de job in|"
    r"jouw profiel|gezocht profiel|ideale collega|ideale kandidaat|wat je meebrengt|"
    r"masterdiploma|bachelordiploma|vereisten|vereist|"
    r"wij zoeken|we zoeken|wie zoeken wij|wie zoeken we|"
    r"wij bieden|wat wij jou bieden|wat wij bieden|wat we bieden|ons aanbod|"
    r"loonpakket|salarispakket|onbepaalde duur|bepaalde duur|"
    r"soll?iciteer|soll?iciteren|stuur je cv|stuur jouw cv|mail je cv|motivatiebrief|"
    r"ihre aufgaben|stellenbeschreibung|ihr profil|anforderungen|wir suchen|"
    r"wir bieten|unbefristet|jetzt bewerben|bewerbungsfrist"
    r")\b"
)

_CLOSED_OR_MISSING = re.compile(
    r"\b("
    r"job is no longer available|this job is no longer|position has been filled|"
    r"vacancy is closed|vacancy has expired|no longer accepting applications|"
    r"currently no open vacancies|no open vacancies|no open positions|"
    r"no current openings|no vacancies available|0 available traineeships?|"
    r"nothing at the moment|deadline passed|"
    r"cette offre n est plus disponible|offre expiree|poste pourvu|"
    r"aucune offre d emploi|aucune publication pour l instant|pas d offre disponible|"
    r"deze vacature bestaat niet meer|deze vacature is afgelopen|vacature niet gevonden|"
    r"geen vacatures gevonden|geen openstaande vacatures|momenteel geen vacatures|"
    r"momenteel hebben wij geen|"
    r"stelle ist nicht mehr verfugbar|derzeit keine offenen stellen|"
    r"404 not found|page not found|page introuvable|pagina niet gevonden"
    r")\b"
)

# Stopwords for lightweight language detection from actual job content
_LANG_STOPWORDS: dict[str, tuple[str, ...]] = {
    "en": ("the", "and", "with", "you", "your", "our", "for", "are", "will",
           "this", "role", "team", "work", "experience", "skills"),
    "fr": ("les", "des", "une", "dans", "pour", "avec", "vous", "votre",
           "nous", "notre", "sur", "poste", "equipe", "missions", "profil"),
    "nl": ("het", "een", "van", "voor", "met", "jouw", "onze", "wij", "ben",
           "naar", "deze", "functie", "werken", "ervaring", "profiel"),
    "de": ("und", "der", "die", "das", "mit", "fur", "sie", "ihre", "wir",
           "unser", "auf", "eine", "aufgaben", "erfahrung", "profil"),
}


def detect_language(text: str, html_lang: str = "", fallback: str = "") -> str:
    """Infer posting language (en/fr/nl/de) from body text or <html lang>."""
    if text and len(text) >= 100:
        words = fold(text[:3000]).split()
        counts = {lang: 0 for lang in _LANG_STOPWORDS}
        word_list = words[:500]
        for w in word_list:
            for lang, stops in _LANG_STOPWORDS.items():
                if w in stops:
                    counts[lang] += 1
        ranked = sorted(counts.items(), key=lambda kv: -kv[1])
        best_lang, best_n = ranked[0]
        second_n = ranked[1][1]
        if best_n >= 4 and best_n >= max(second_n * 1.4, second_n + 2):
            return best_lang

    hl = (html_lang or "").strip().lower()[:2]
    if hl in {"en", "fr", "nl", "de"}:
        return hl
    return fallback


def posting_language(description: str, language: str = "") -> str:
    """Prefer actual posting text to an adapter's possibly inherited label."""
    return detect_language(
        description or "", fallback=(language or "").strip().lower()[:2])


def match_job_signals(text: str) -> tuple[dict[str, list[str]], bool]:
    """Match generic job-posting phrases across the four structural buckets."""
    folded = fold(text[:10000])
    by_cat: dict[str, list[str]] = {}
    for cat, rules in JOB_SIGNAL_CATEGORIES.items():
        hits = [label for label, pat in rules if pat.search(folded)]
        if hits:
            by_cat[cat] = hits
    has_intent = bool(_RECRUITMENT_INTENT.search(folded))
    return by_cat, has_intent


@dataclass
class JobPageVerdict:
    is_job: bool
    reason: str = ""
    title: str = ""
    description: str = ""
    employer: str = ""
    location: str = ""
    country: str = ""
    language: str = ""
    salary: str = ""
    posted: Optional[date] = None
    deadline: Optional[date] = None
    matched_categories: list[str] = field(default_factory=list)
    matched_signals: list[str] = field(default_factory=list)
    used_jsonld: bool = False


def _pick_ld_posting(items: list[dict], base_url: str,
                     candidate_title: str) -> Optional[dict]:
    if not items:
        return None
    if len(items) == 1:
        return items[0]
    if base_url:
        nb = _norm_url(base_url)
        for it in items:
            if it.get("url") and _norm_url(it["url"]) == nb:
                return it
    if candidate_title:
        fc = fold(candidate_title)
        for it in items:
            if fc and fold(it.get("title", "")) == fc:
                return it
    return None


_MAILTO_APPLY_TEXT = re.compile(
    r"\b(apply|postul\w*|candidat\w*|soll?iciteer\w*|soll?iciteren|bewerb\w*|cv|resume)\b"
)


def _has_mailto_apply(page: H.Page) -> bool:
    for a in page.anchors:
        if (a.href or "").strip().lower().startswith("mailto:"):
            if _MAILTO_APPLY_TEXT.search(fold(a.text or "")):
                return True
    return False


_NOTICE_LOCATION_RE = re.compile(
    r"(?:^|\n)\s*(?:location|place of employment|duty station|lieu de travail|"
    r"plaats(?:\s+van\s+tewerkstelling)?|standort)\s*[:\n]\s*([^\n]{2,80})",
    re.IGNORECASE,
)
_NOTICE_INSTITUTION_RE = re.compile(
    r"(?:^|\n)\s*(?:institution/agency|institution|agency|organisation|organization)\s*[:\n]\s*([^\n]{3,100})",
    re.IGNORECASE,
)


def _extract_notice_metadata(body: str) -> tuple[str, str]:
    """Extract explicit Location and Institution/Agency labels from structured notices."""
    head = body[:3000]
    loc = ""
    inst = ""
    m_loc = _NOTICE_LOCATION_RE.search(head)
    if m_loc:
        cand_loc = re.sub(r"\s+", " ", m_loc.group(1)).strip(" -|·•:,.")
        if cand_loc and len(cand_loc) <= 70 and not cand_loc.lower().startswith(("http", "apply")):
            loc = cand_loc
    m_inst = _NOTICE_INSTITUTION_RE.search(head)
    if m_inst:
        cand_inst = re.sub(r"\s+", " ", m_inst.group(1)).strip(" -|·•:,.")
        if cand_inst and len(cand_inst) <= 90 and not cand_inst.lower().startswith(("http", "an official")):
            inst = cand_inst
    return loc, inst


def _best_title(page: H.Page, candidate_title: str, employer: str) -> str:
    h1 = clean_title(page.h1, employer)
    h2 = clean_title(page.h2, employer)
    h3 = clean_title(page.h3, employer)
    cand = clean_title(candidate_title, employer)
    doc = clean_title(page.title, employer)

    for heading in (h1, doc, h2, h3):
        if heading and 4 <= len(heading) <= 140 and not is_header_or_hub_title(heading, employer):
            if not cand or is_header_or_hub_title(cand, employer):
                return heading
            fc = fold(cand)
            if (len(cand) > 100
                    or "read more" in fc or "read full" in fc
                    or "tell me more" in fc or "go to vacan" in fc
                    or "apply" in fc or "postul" in fc
                    or "bekijk" in fc or "lees meer" in fc
                    or "voir l" in fc):
                return heading
            # Real page headings preserve true accents and acronyms ("en CO2")
            # better than a provisional URL-slug title ("En Co2").
            if fold(heading) == fc:
                return heading
            if heading == h1 and has_role_word(h1):
                return h1
    if cand and not is_header_or_hub_title(cand, employer):
        return cand
    for fallback in (h1, doc, h2, h3):
        if fallback and not is_header_or_hub_title(fallback, employer):
            return fallback
    return ""


def page_posted_date(page: H.Page, today: Optional[date] = None) -> Optional[date]:
    """Publication evidence, never a modification, footer or arbitrary body date."""
    for key in ("article:published_time", "datepublished", "date", "pubdate",
                "publishdate", "dc.date.issued"):
        parsed = parse_date(page.meta.get(key, ""), today)
        if parsed:
            return parsed
    for item in page.ld_json:
        types = item.get("@type", [])
        types = types if isinstance(types, list) else [types]
        if any(t in {"Article", "BlogPosting", "NewsArticle", "WebPage"} for t in types):
            parsed = parse_date(str(item.get("datePublished") or ""), today)
            if parsed:
                return parsed
    for value in page.publication_times:
        parsed = parse_date(value, today)
        if parsed:
            return parsed
    body = page.main_text or page.text or ""
    labelled = parse_posted_date(body[:2500], today)
    if labelled:
        return labelled
    # WordPress-style articles put a bare full date immediately after the H1.
    # Require a complete date on its own line near that heading, not a date
    # elsewhere in requirements or copyright notices.
    lines = [line.strip() for line in body.splitlines() if line.strip()]
    heading = next((i for i, line in enumerate(lines[:20])
                    if page.h1 and fold(line) == fold(page.h1)), None)
    if heading is not None:
        for line in lines[heading+1:heading+5]:
            if re.fullmatch(r"(?:[A-Za-zÀ-ÿ.]+ \d{1,2},? \d{4}|"
                            r"\d{1,2} [A-Za-zÀ-ÿ.]+ \d{4}|"
                            r"\d{4}-\d{2}-\d{2}|\d{1,2}[/.]\d{1,2}[/.]\d{4})", line):
                parsed = parse_date(line, today)
                if parsed:
                    return parsed
    return None


def evaluate_job_page(page: H.Page, *, base_url: str = "",
                      candidate_title: str = "", employer: str = "",
                      fallback_lang: str = "",
                      today: Optional[date] = None) -> JobPageVerdict:
    """Inspect a parsed HTML page and decide whether it is a single real job."""
    today = today or date.today()
    body = (page.main_text or page.text or "").strip()

    # 1. Closed / expired / 404 / error-URL check on URL, title and opening text
    if base_url and is_error_page_url(base_url):
        return JobPageVerdict(False, reason="error page URL")
    head_blob = fold(f"{page.title} {page.h1} {page.h2} {body[:800]}")
    if _CLOSED_OR_MISSING.search(head_blob):
        return JobPageVerdict(False, reason="closed or missing vacancy")

    # 2. Structured schema.org/JobPosting on the detail page
    ld_items = H.job_postings(page, base_url)
    if len(ld_items) > 1:
        chosen_ld = _pick_ld_posting(ld_items, base_url, candidate_title)
        if chosen_ld is None:
            return JobPageVerdict(False, reason="multi-job index page")
    else:
        chosen_ld = ld_items[0] if ld_items else None

    if chosen_ld is not None:
        ld_emp = chosen_ld.get("employer") or employer
        ld_title = clean_title(chosen_ld.get("title") or candidate_title, ld_emp)
        if not ld_title or is_header_or_hub_title(ld_title, ld_emp):
            return JobPageVerdict(False, reason="header title in JSON-LD")
        desc = (chosen_ld.get("description") or body).strip()
        if len(desc) < 60:
            return JobPageVerdict(False, reason="empty JSON-LD description")
        lang = detect_language(
            desc, chosen_ld.get("language") or page.lang, fallback_lang)
        return JobPageVerdict(
            is_job=True,
            reason="verified via schema.org JobPosting",
            title=ld_title,
            description=desc[:8000],
            employer=ld_emp,
            location=chosen_ld.get("location") or page.meta.get("og:locality", ""),
            language=lang,
            salary=chosen_ld.get("salary") or "",
            posted=(parse_date(chosen_ld.get("date_posted", ""), today)
                    or page_posted_date(page, today)),
            deadline=parse_date(chosen_ld.get("valid_through", ""), today),
            matched_categories=["jsonld"],
            matched_signals=["schema.org/JobPosting"],
            used_jsonld=True,
        )

    # 3. Resolve and validate the job title
    title = _best_title(page, candidate_title, employer)
    if not title or is_header_or_hub_title(title, employer):
        return JobPageVerdict(False, reason="company or careers header")

    if len(body) < 140:
        return JobPageVerdict(False, reason="page has too little content")

    # 4. Match generic job-posting structure ("random job posting keywords")
    by_cat, has_intent = match_job_signals(body)
    if _has_mailto_apply(page):
        by_cat.setdefault("apply_cta", []).append("mailto apply")
        has_intent = True
    cats = list(by_cat.keys())
    signals = [s for group in by_cat.values() for s in group]

    if not has_intent:
        return JobPageVerdict(
            False, reason="no job-posting recruitment or role signals")

    role_in_title = has_role_word(title)
    strong_enough = (
        len(cats) >= 2
        or (len(cats) == 1 and len(signals) >= 2 and role_in_title)
    )
    if not strong_enough:
        return JobPageVerdict(
            False, reason="insufficient job-posting structure",
            matched_categories=cats, matched_signals=signals)

    notice_loc, notice_inst = _extract_notice_metadata(body)
    resolved_loc = page.meta.get("og:locality", "") or notice_loc
    resolved_emp = notice_inst or employer
    deadline = parse_deadline(body[:4000], today)
    if deadline and deadline < today:
        return JobPageVerdict(False, reason="application deadline passed")

    lang = detect_language(body, page.lang, fallback_lang)
    return JobPageVerdict(
        is_job=True,
        reason=f"verified job content ({', '.join(cats)})",
        title=title,
        description=body[:8000],
        employer=resolved_emp,
        location=resolved_loc,
        language=lang,
        posted=page_posted_date(page, today),
        deadline=deadline,
        matched_categories=cats,
        matched_signals=signals,
    )
