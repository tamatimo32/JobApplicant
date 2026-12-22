"""Credentials for authenticated job sources, read from a local ``.env`` file.

LinkedIn is the one authenticated source today. It stays off by default —
same as before — until the operator drops credentials into ``.env`` at the
repository root (git-ignored; ``.env.example`` is the tracked template).
Once configured, LinkedIn is crawled *as the account owner*: one request per
host per 1.5 s, at most a handful of pages per source, the same politeness
every other source gets.

Design rules
------------
1. **Standard library only**, like the rest of the finder: a ~40-line
   ``KEY=VALUE`` reader instead of a ``python-dotenv`` dependency.
2. **Real environment variables win over the file**, so CI and shells can
   override without editing anything.
3. **Nothing secret is ever logged**, stored in the database, or written to
   the cache key. Error messages say *what* failed, never the value.
4. **Refusal lives in one place.** ``refusal()`` answers "may this URL be
   fetched at all?", and the fetcher, the registry planner and the CLI all
   ask it, so the three can never disagree about LinkedIn.

Credential styles, in order of robustness:

``LINKEDIN_LI_AT``       the ``li_at`` session cookie, copied from the
                         browser (Application → Cookies → li_at). Survives
                         the longest; recommended.
``LINKEDIN_COOKIE``      the whole ``Cookie`` request header pasted at once
                         (``li_at=...; JSESSIONID="ajax:..."``).
``LINKEDIN_EMAIL`` +
``LINKEDIN_PASSWORD``    an actual login per process. Works, but LinkedIn
                         shows captchas on new machines often enough that
                         the cookie is the practical answer.
"""

from __future__ import annotations

import http.cookiejar
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from . import config as C

ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = ROOT / ".env"

# LinkedIn refuses tool-branded User-Agents outright (it serves the login
# wall or a challenge), so authenticated LinkedIn traffic presents a normal
# browser UA. Volume is still policed by the shared per-host delay.
LINKEDIN_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


class LinkedInAuthError(RuntimeError):
    """Credentials exist but the session could not be established."""


# --------------------------------------------------------------------------- #
# .env reading
# --------------------------------------------------------------------------- #

_ENV_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$")
_ENV_CACHE: dict[str, str] | None = None


def load_env_file(path: Path | str = ENV_FILE) -> dict[str, str]:
    """Parse a ``.env`` file: ``KEY=VALUE`` lines, ``#`` comments, quotes.

    Deliberately tiny. Blank lines and comments are skipped, optional
    ``export`` prefixes are tolerated, and matching single or double quotes
    around the value are stripped. Unparsable lines are skipped rather than
    fatal: a stray space in an unrelated line must not break the crawler.
    """
    p = Path(path)
    if not p.exists():
        return {}
    out: dict[str, str] = {}
    for raw in p.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = _ENV_LINE.match(line)
        if not m:
            continue
        value = m.group(2).strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        out[m.group(1)] = value
    return out


def _file_env() -> dict[str, str]:
    global _ENV_CACHE
    if _ENV_CACHE is None:
        # Read ENV_FILE at call time, not as a bound default: tests point the
        # module at a temporary .env, and a default argument would ignore that
        # and silently fall back to the developer's real file.
        _ENV_CACHE = load_env_file(ENV_FILE)
    return _ENV_CACHE


def env(name: str) -> str:
    """One variable: process environment first, then the ``.env`` file."""
    value = os.environ.get(name, "")
    if value:
        return value
    return _file_env().get(name, "")


# --------------------------------------------------------------------------- #
# LinkedIn configuration
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class LinkedInConfig:
    email: str = ""
    password: str = ""
    li_at: str = ""
    jsessionid: str = ""
    cookie: str = ""          # a full Cookie header, pasted from the browser

    def cookies(self) -> dict[str, str]:
        """Cookies implied by the file, without doing any network I/O."""
        out: dict[str, str] = {}
        for part in (self.cookie or "").split(";"):
            part = part.strip()
            if "=" in part:
                k, v = part.split("=", 1)
                out[k.strip()] = v.strip()
        if self.li_at:
            out["li_at"] = self.li_at
        if self.jsessionid:
            v = self.jsessionid.strip()
            # The browser stores JSESSIONID with its quotes ("ajax:123");
            # accept both spellings and send the browser's.
            out["JSESSIONID"] = v if v.startswith('"') else f'"{v}"'
        return out

    @property
    def configured(self) -> bool:
        """True when there is something to authenticate with."""
        if self.cookies().get("li_at"):
            return True
        return bool(self.email and self.password)


_CONFIG: LinkedInConfig | None = None
_SESSION: dict[str, str] | None = None


def linkedin_config() -> LinkedInConfig:
    """Cached configuration; process env wins over the ``.env`` file."""
    global _CONFIG
    if _CONFIG is None:
        _CONFIG = LinkedInConfig(
            email=env("LINKEDIN_EMAIL"),
            password=env("LINKEDIN_PASSWORD"),
            li_at=env("LINKEDIN_LI_AT"),
            jsessionid=env("LINKEDIN_JSESSIONID"),
            cookie=env("LINKEDIN_COOKIE"),
        )
    return _CONFIG


def reset(config: LinkedInConfig | None = None) -> None:
    """Forget the cached configuration and session.

    ``reset()`` alone re-reads ``.env`` on next use. Tests pass an explicit
    config so a developer's real credentials can never leak into assertions.
    """
    global _CONFIG, _SESSION
    _CONFIG = config
    _SESSION = None


def linkedin_ready() -> bool:
    return linkedin_config().configured


# --------------------------------------------------------------------------- #
# URL policy — the single source of truth
# --------------------------------------------------------------------------- #

def is_linkedin_url(url: str) -> bool:
    return "linkedin." in (url or "").lower()


def linkedin_guest_url(url: str) -> str:
    """The public guest search endpoint for a LinkedIn /jobs/search page.

    The full search page answers signed-in requests with a redirect and no
    cards, while ``/jobs-guest/...`` returns the result cards with no
    session at all (the endpoint JobSpy uses). ``""`` when *url* is not a
    LinkedIn search page, so the caller keeps the URL it was given.
    """
    try:
        parts = urllib.parse.urlsplit(url or "")
    except ValueError:
        return ""
    if "linkedin." not in (parts.netloc or "").lower():
        return ""
    path = (parts.path or "").rstrip("/")
    if not (path == "/jobs" or path.startswith("/jobs/search")):
        return ""
    return urllib.parse.urlunsplit((
        "https", "www.linkedin.com",
        "/jobs-guest/jobs/api/seeMoreJobPostings/search",
        parts.query, ""))


def refusal(url: str) -> str:
    """``""`` when the URL may be fetched, else why not.

    ``tos_restricted``  terms forbid it, always (Indeed, Glassdoor, Google
                        Jobs). Nothing in ``.env`` changes this.
    ``credentials``     LinkedIn without credentials: skipped by the
                        planner, refused by the fetcher, with a message
                        that says exactly what to do.
    """
    low = (url or "").lower()
    if any(bad in low for bad in C.NEVER_FETCH):
        return "tos_restricted"
    if is_linkedin_url(low) and not linkedin_ready() and not linkedin_guest_url(url):
        return "credentials"
    return ""


def can_login(url: str) -> bool:
    """Can this ``login_required`` row be opened with what we hold?

    True only for LinkedIn once credentials exist; every other
    ``login_required`` row (ADEM, for one) stays skipped exactly as before.
    """
    return is_linkedin_url(url) and linkedin_ready()


def robots_exempt(url: str) -> bool:
    """Signed-in LinkedIn traffic skips the robots.txt gate.

    The request carries the operator's own session at human volume (one per
    1.5 s, a few pages per source), i.e. it is the account holder reading
    their own job search, not an anonymous harvest. ``docs/JOB_FINDER.md``
    records this choice.
    """
    return is_linkedin_url(url) and linkedin_ready()


# --------------------------------------------------------------------------- #
# session: cookies in, or a login once per process
# --------------------------------------------------------------------------- #

def request_headers(url: str, base: dict[str, str]) -> dict[str, str]:
    """Copy of ``base`` with the LinkedIn session and browser UA applied.

    Raises :class:`LinkedInAuthError` when a password login is configured
    but fails (usually a captcha); callers turn that into a fetch error.
    """
    if not is_linkedin_url(url):
        return base
    headers = dict(base)
    headers["User-Agent"] = LINKEDIN_USER_AGENT
    cookies = linkedin_cookies()
    if cookies:
        headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
    return headers


def linkedin_cookies() -> dict[str, str]:
    """The session to send, logging in at most once per process."""
    global _SESSION
    if _SESSION is not None:
        return _SESSION
    cfg = linkedin_config()
    if not cfg.configured:
        raise LinkedInAuthError(
            "no credentials (copy .env.example to .env and fill it in)")
    have = cfg.cookies()
    if have.get("li_at"):
        _SESSION = have
        return have
    _SESSION = login(cfg.email, cfg.password)
    return _SESSION


_CSRF_PATTERNS = (
    re.compile(r'name="loginCsrfParam[^"]*"\s+value="([^"]+)"'),
    re.compile(r'value="([^"]+)"\s+name="loginCsrfParam[^"]*"'),
    re.compile(r"name='loginCsrfParam[^']*'\s+value='([^']+)'"),
)


def parse_login_csrf(page_html: str) -> str:
    """The hidden ``loginCsrfParam`` value on linkedin.com/login."""
    for pattern in _CSRF_PATTERNS:
        m = pattern.search(page_html or "")
        if m:
            return m.group(1)
    return ""


def _jar_cookies(jar: http.cookiejar.CookieJar) -> dict[str, str]:
    return {c.name: c.value for c in jar if c.value}


def login(email: str, password: str) -> dict[str, str]:
    """POST the login form once. Returns the cookies, or raises.

    LinkedIn answers a wrong password, a new machine or a changed form with
    a captcha page rather than an error code, so success is decided by
    whether ``li_at`` came back — and the failure message points at the
    cookie alternative, which is the one that reliably works.
    """
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(jar))
    headers = {
        "User-Agent": LINKEDIN_USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }

    try:
        req = urllib.request.Request(
            "https://www.linkedin.com/login", headers=headers)
        with opener.open(req, timeout=C.REQUEST_TIMEOUT) as resp:
            page_html = resp.read().decode("utf-8", "replace")
    except Exception as e:                                      # noqa: BLE001
        raise LinkedInAuthError(
            f"could not open linkedin.com/login ({type(e).__name__})") from e

    csrf = parse_login_csrf(page_html)
    if not csrf:
        raise LinkedInAuthError(
            "no login form on linkedin.com/login (blocked or redesigned); "
            "set LINKEDIN_LI_AT in .env instead")

    body = urllib.parse.urlencode({
        "session_key": email,
        "session_password": password,
        "loginCsrfParam": csrf,
        "trk": "homepage",
    }).encode("utf-8")
    headers = dict(headers)
    headers.update({
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        "Referer": "https://www.linkedin.com/login",
        "Origin": "https://www.linkedin.com",
    })
    try:
        req = urllib.request.Request(
            "https://www.linkedin.com/checkpoint/lg/login-submit",
            data=body, headers=headers)
        with opener.open(req, timeout=C.REQUEST_TIMEOUT) as resp:
            final = resp.geturl()
            resp.read(4096)
    except urllib.error.HTTPError as e:
        raise LinkedInAuthError(
            f"login submit failed (HTTP {e.code}); "
            "set LINKEDIN_LI_AT in .env instead") from e
    except Exception as e:                                      # noqa: BLE001
        raise LinkedInAuthError(
            f"login submit failed ({type(e).__name__}); "
            "set LINKEDIN_LI_AT in .env instead") from e

    cookies = _jar_cookies(jar)
    if cookies.get("li_at"):
        return cookies
    low_final = (final or "").lower()
    if "captcha" in low_final or "challenge" in low_final:
        raise LinkedInAuthError(
            "LinkedIn wants a captcha on this machine; "
            "set LINKEDIN_LI_AT in .env instead")
    raise LinkedInAuthError(
        "login rejected (no session cookie came back); "
        "set LINKEDIN_LI_AT in .env instead")


def looks_signed_out(url: str, text: str = "") -> bool:
    """True when a LinkedIn response is an authwall / login bounce.

    Those come back as HTTP 200, so status codes alone cannot catch them.
    The page must never reach the cache: a stale authwall would shadow a
    later, successful fetch for the whole TTL.
    """
    if not is_linkedin_url(url):
        return False
    low_url = (url or "").lower()
    if "authwall" in low_url or low_url.rstrip("/").endswith("/login") \
            or "/checkpoint/" in low_url:
        return True
    head = (text or "")[:6000].lower()
    return "authwall" in head
