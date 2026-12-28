"""Which links in an email the Inbox opens (no network)."""

import httpx
import pytest

from app.inbox import links
from app.inbox.links import clean_domain, pick_links
from app.tools import web

DOMAINS = ["swps.org.uk", "swpssport.org.uk"]


def test_domains_are_cleaned_from_what_parents_type() -> None:
    assert clean_domain("https://www.swps.org.uk/news/") == "swps.org.uk"
    assert clean_domain("SWPSSport.org.uk") == "swpssport.org.uk"
    assert clean_domain("sport.swps.org.uk") == "sport.swps.org.uk"
    assert clean_domain("localhost") is None
    assert clean_domain("192.168.1.10") is None
    assert clean_domain("not a website") is None


def test_only_links_on_listed_sites_and_not_actions() -> None:
    body = """Dear Parents, details: http://www.swpssport.org.uk/pu_MatchTeamSheet.asp?ID=1&FID=2.
    Newsletter: https://news.swps.org.uk/term-dates (and again https://news.swps.org.uk/term-dates).
    [Logo]<https://eu-api.mimecast.com/s/click/abc>
    Somewhere else: https://evil.example.com/swps.org.uk
    Unsubscribe: https://swps.org.uk/unsubscribe?u=1  Confirm: https://swps.org.uk/rsvp/yes
    Sign in: https://swps.org.uk/login"""
    assert pick_links(body, DOMAINS) == [
        "http://www.swpssport.org.uk/pu_MatchTeamSheet.asp?ID=1&FID=2",  # no trailing "."
        "https://news.swps.org.uk/term-dates",  # once
    ]
    assert pick_links(body, []) == []  # nothing listed: no links at all


def test_outlook_safe_links_are_unwrapped() -> None:
    wrapped = (
        "https://eur01.safelinks.protection.outlook.com/?url=https%3A%2F%2Fswps.org.uk%2Fletters"
        "%2Ftrip.pdf&data=05%7C01"
    )
    assert pick_links(f"See {wrapped} for the letter", DOMAINS) == [
        "https://swps.org.uk/letters/trip.pdf"
    ]


def test_at_most_three_links() -> None:
    body = " ".join(f"https://swps.org.uk/page{n}" for n in range(6))
    assert len(pick_links(body, DOMAINS)) == 3


def test_a_sites_front_page_is_skipped() -> None:
    body = "Sir William Perkins's School www.swps.org.uk <https://www.swps.org.uk/>"
    assert pick_links(body, DOMAINS) == []


async def test_a_page_with_a_sign_in_box_is_still_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sports sites show the fixture to everyone, with a sign-in box for the rest; a bare
    login page isn't read."""
    fixture = "Team Sheet Football Girls-U12A v Kingston Grammar School. Venue: Away. " * 20
    pages = {
        "https://swpssport.org.uk/teamsheet?ID=1": (
            f"<html><body><form><input type='password'></form><p>{fixture}</p></body></html>"
        ),
        "https://swpssport.org.uk/private?ID=2": (
            "<html><body><form>Sign in <input type='PASSWORD'></form></body></html>"
        ),
    }

    def site(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, html=pages[str(request.url)])

    async def public(_url: str) -> None:
        return None

    monkeypatch.setattr(links, "transport_override", httpx.MockTransport(site))
    monkeypatch.setattr(web, "check_url", public)
    read, private = await links.read_links(list(pages), DOMAINS)
    assert read.partly_login and not read.needs_login and "Venue: Away" in read.text
    assert private.needs_login and private.text == ""
