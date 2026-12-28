"""Opening links in emails for the Inbox (ADR 0010).

A school email often says little and links to the rest: a team sheet, a newsletter, a
letter as a PDF. Opening a link is an action, not just reading (it can confirm,
unsubscribe, or tell the sender the email was read), so it's tightly limited:

* only links to websites the family has listed (Inbox page: "Links Jarvis may open"),
  e.g. the school's own sites; with none listed, no links are opened;
* the real address, not a tracking redirect (Outlook "safe links" are unwrapped; other
  redirectors aren't listed, so they're never opened);
* nothing that looks like an action or a login (unsubscribe, confirm, RSVP, pay...);
* at most a few per email; public addresses only; every redirect is checked again and
  must stay on a listed site; no cookies, nothing sent but a plain GET;
* a page behind a login isn't read: Jarvis never logs in or keeps school passwords. The
  model is told it needed a login, so the suggestion can say so;
* the page's text is untrusted, like the email, and isn't stored.
"""

import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, urljoin, urlsplit

import httpx
import structlog
from bs4 import BeautifulSoup

from app.tools import web
from app.vault.ingestion import PDF_TYPE, UnreadableDocumentError, extract_text

logger = structlog.get_logger(__name__)

MAX_LINKS = 3
MAX_PAGE_BYTES = 5 * 1024 * 1024
MAX_PAGE_CHARS = 4000
MAX_REDIRECTS = 3
MAX_DOMAINS = 30
# A page asking for a password with less text than this is a login page; with more, it's
# a page with a sign-in box on it (sports sites show fixtures, but names need a login).
MIN_PAGE_CHARS = 400
TIMEOUT = 10.0
transport_override: httpx.AsyncBaseTransport | None = None  # tests

_URL = re.compile(r"https?://[^\s<>\"'\]\[)(]+", re.IGNORECASE)
# Links that act rather than inform, or lead to a login.
_ACTION = re.compile(
    r"unsubscribe|opt-?out|optout|confirm|accept|decline|rsvp|respond|login|log-?in|"
    r"sign-?in|signin|logout|sign-?out|password|reset|account|checkout|basket|cart|"
    r"payment|/pay\b|donate|delete|remove|cancel|vote|preferences|manage",
    re.IGNORECASE,
)
_LOGIN_PATH = re.compile(r"login|log-in|signin|sign-in|sso|oauth|authori[sz]e|/auth\b", re.I)
_TRAILING = ".,;:!?'\""
_SAFELINKS = "safelinks.protection.outlook.com"


@dataclass(frozen=True, slots=True)
class LinkedPage:
    url: str
    text: str  # empty when it couldn't be read
    needs_login: bool = False  # nothing read: it's behind a login
    partly_login: bool = False  # read, but it also asks to sign in (details may be hidden)


def clean_domain(value: str) -> str | None:
    """A website's domain as a parent typed it ("https://www.swps.org.uk/news" ->
    "swps.org.uk"), or None if it isn't one."""
    text = value.strip().lower()
    if "://" not in text:
        text = "http://" + text
    host = (urlsplit(text).hostname or "").removeprefix("www.")
    labels = host.split(".")
    if len(labels) < 2 or not all(re.fullmatch(r"[a-z0-9-]{1,63}", label) for label in labels):
        return None
    if labels[-1].isdigit():  # an IP address, not a website
        return None
    return host


def _listed(host: str, domains: list[str]) -> bool:
    host = host.lower().removeprefix("www.")
    return any(host == d or host.endswith("." + d) for d in domains)


def _unwrap(url: str) -> str:
    """Outlook's "safe links" wrap the real address; use that one."""
    parts = urlsplit(url)
    if (parts.hostname or "").endswith(_SAFELINKS):
        real = parse_qs(parts.query).get("url")
        if real:
            return real[0]
    return url


def pick_links(text: str, domains: list[str]) -> list[str]:
    """The links in an email worth opening: on a listed site, not an action, no repeats."""
    if not domains:
        return []
    found: list[str] = []
    for match in _URL.finditer(text):
        url = _unwrap(match.group(0).rstrip(_TRAILING))
        parts = urlsplit(url)
        if not parts.hostname or not _listed(parts.hostname, domains):
            continue
        if parts.path in ("", "/") and not parts.query:
            continue  # the site's front page (e.g. in the signature): nothing specific
        if _ACTION.search(f"{parts.path}?{parts.query}"):
            continue
        if url not in found:
            found.append(url)
        if len(found) == MAX_LINKS:
            break
    return found


def _html_text(html: str | bytes) -> tuple[str, bool]:
    """The page's text, and whether it asks for a password. Given bytes, the encoding is
    taken from the page itself."""
    soup = BeautifulSoup(html, "html.parser")
    login = soup.find("input", attrs={"type": re.compile("^password$", re.I)}) is not None
    for tag in soup(["script", "style", "noscript", "svg", "nav", "footer", "form"]):
        tag.decompose()
    return " ".join(soup.get_text(" ").split()), login


async def _read(client: httpx.AsyncClient, url: str, domains: list[str]) -> LinkedPage:
    start = url
    for _ in range(MAX_REDIRECTS + 1):
        await web.check_url(url)
        async with client.stream("GET", url) as response:
            if response.is_redirect and "location" in response.headers:
                url = urljoin(url, response.headers["location"])
                parts = urlsplit(url)
                # Sent off to sign in, or off the listed sites: don't follow.
                if not _listed(parts.hostname or "", domains) or _LOGIN_PATH.search(parts.path):
                    return LinkedPage(start, "", needs_login=True)
                continue
            if response.status_code in (401, 403):
                return LinkedPage(start, "", needs_login=True)
            if response.status_code >= 400:
                return LinkedPage(start, "")
            kind = response.headers.get("content-type", "").split(";")[0].strip().lower()
            if kind not in ("text/html", "application/xhtml+xml", "text/plain", PDF_TYPE):
                return LinkedPage(start, "")
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) > MAX_PAGE_BYTES:
                    return LinkedPage(start, "")  # too big to be a letter or a team sheet
            if kind == PDF_TYPE:
                text = " ".join((await extract_text(bytes(body), PDF_TYPE)).split())
                return LinkedPage(start, text[:MAX_PAGE_CHARS])
            declared = "charset=" in response.headers.get("content-type", "").lower()
            if kind == "text/plain":
                decoded = bytes(body).decode(response.encoding or "utf-8", errors="replace")
                return LinkedPage(start, " ".join(decoded.split())[:MAX_PAGE_CHARS])
            text, login = _html_text(
                bytes(body).decode(response.encoding or "utf-8", errors="replace")
                if declared
                else bytes(body)
            )
            if login and len(text) < MIN_PAGE_CHARS:
                return LinkedPage(start, "", needs_login=True)
            return LinkedPage(start, text[:MAX_PAGE_CHARS], partly_login=login)
    return LinkedPage(start, "")


async def read_links(urls: list[str], domains: list[str]) -> list[LinkedPage]:
    """Each link's page text (or that it needed a login). A page that can't be read is
    noted as unread; it never stops the email itself being read."""
    pages: list[LinkedPage] = []
    options: dict[str, Any] = {"transport": transport_override} if transport_override else {}
    async with httpx.AsyncClient(
        timeout=TIMEOUT,
        follow_redirects=False,
        headers={"User-Agent": web.USER_AGENT},
        **options,
    ) as client:
        for url in urls[:MAX_LINKS]:
            try:
                pages.append(await _read(client, url, domains))
            except (web.BlockedAddressError, httpx.HTTPError, UnreadableDocumentError):
                logger.warning("inbox_link_unreadable", host=urlsplit(url).hostname)
                pages.append(LinkedPage(url, ""))
    return pages
