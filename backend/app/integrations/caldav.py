"""A small CalDAV client (RFC 4791): iCloud, Fastmail, Nextcloud and other calendars that
Jarvis can read *and* change.

Written on httpx rather than a CalDAV library so that every request, including each
redirect (iCloud redirects to a per-user host), is checked against the public-address
rule, and the password is only ever sent to the account's own domain. Responses are
parsed with defusedxml; calendar data is untrusted.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import Any
from urllib.parse import urljoin, urlsplit
from xml.etree.ElementTree import Element

import defusedxml.ElementTree as SafeXml
import httpx
from icalendar import Calendar, Event

from app.api.errors import AppError
from app.integrations import ical
from app.tools.web import BlockedAddressError, check_url

ICLOUD_URL = "https://caldav.icloud.com/"
MAX_REDIRECTS = 5
MAX_RESPONSE_BYTES = 5 * 1024 * 1024
NS = {"d": "DAV:", "c": "urn:ietf:params:xml:ns:caldav"}
_XML_HEAD = '<?xml version="1.0"?>'
_XMLNS = 'xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"'

# Tests replace this with an httpx.MockTransport.
transport_override: httpx.AsyncBaseTransport | None = None


class CalDavError(AppError):
    status_code = 502
    code = "CALDAV_ERROR"
    message = "The calendar server couldn't complete that request."


@dataclass(frozen=True, slots=True)
class Account:
    url: str
    username: str
    password: str


@dataclass(frozen=True, slots=True)
class RemoteCalendar:
    href: str  # absolute URL of the calendar collection
    name: str


def _domain(host: str) -> str:
    """The registrable-ish domain used to decide where the password may go."""
    parts = host.lower().split(".")
    return ".".join(parts[-2:]) if len(parts) >= 2 else host.lower()


async def _request(
    account: Account,
    method: str,
    url: str,
    *,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    home = _domain(urlsplit(account.url).hostname or "")
    async with httpx.AsyncClient(
        timeout=20.0, follow_redirects=False, transport=transport_override
    ) as client:
        for _ in range(MAX_REDIRECTS + 1):
            parts = urlsplit(url)
            if parts.scheme != "https":
                raise CalDavError("Calendar servers must use https.")
            try:
                await check_url(url)
            except BlockedAddressError as exc:
                raise CalDavError("That calendar server's address isn't allowed.") from exc
            auth = (
                httpx.BasicAuth(account.username, account.password)
                if _domain(parts.hostname or "") == home
                else None
            )
            try:
                response = await client.request(
                    method, url, content=body, headers=headers or {}, auth=auth
                )
            except httpx.HTTPError as exc:
                raise CalDavError("The calendar server couldn't be reached.") from exc
            if response.is_redirect and "location" in response.headers:
                url = urljoin(url, response.headers["location"])
                continue
            if response.status_code == 401:
                raise CalDavError("The calendar server didn't accept that username and password.")
            if len(response.content) > MAX_RESPONSE_BYTES:
                raise CalDavError("The calendar server sent too much data.")
            return response
    raise CalDavError("The calendar server redirected too many times.")


def _xml(response: httpx.Response) -> Element:
    if response.status_code not in (200, 207):
        raise CalDavError(f"The calendar server returned {response.status_code}.")
    try:
        return SafeXml.fromstring(response.content)
    except SafeXml.ParseError as exc:
        raise CalDavError("The calendar server sent an unreadable reply.") from exc


def _first_href(root: Element, path: str) -> str | None:
    node = root.find(path, NS)
    return node.text.strip() if node is not None and node.text else None


async def _propfind(account: Account, url: str, props: str, depth: str) -> Element:
    body = f"{_XML_HEAD}<d:propfind {_XMLNS}><d:prop>{props}</d:prop></d:propfind>"
    response = await _request(
        account,
        "PROPFIND",
        url,
        body=body.encode(),
        headers={"Depth": depth, "Content-Type": "application/xml; charset=utf-8"},
    )
    return _xml(response)


async def discover(account: Account) -> list[RemoteCalendar]:
    """Sign in and list the account's event calendars (this also checks the password)."""
    root = await _propfind(account, account.url, "<d:current-user-principal/>", "0")
    principal = _first_href(root, ".//d:current-user-principal/d:href")
    if principal is None:
        raise CalDavError("That doesn't look like a CalDAV calendar server.")
    principal_url = urljoin(account.url, principal)
    root = await _propfind(account, principal_url, "<c:calendar-home-set/>", "0")
    home = _first_href(root, ".//c:calendar-home-set/d:href")
    if home is None:
        raise CalDavError("The calendar server didn't say where the calendars are.")
    home_url = urljoin(principal_url, home)
    root = await _propfind(
        account,
        home_url,
        "<d:displayname/><d:resourcetype/><c:supported-calendar-component-set/>",
        "1",
    )
    calendars: list[RemoteCalendar] = []
    for item in root.findall("d:response", NS):
        href = _first_href(item, "d:href")
        if href is None or item.find(".//d:resourcetype/c:calendar", NS) is None:
            continue
        components = {
            c.get("name", "").upper()
            for c in item.findall(".//c:supported-calendar-component-set/c:comp", NS)
        }
        if components and "VEVENT" not in components:
            continue  # reminders-only lists, for example
        name_node = item.find(".//d:displayname", NS)
        name = (name_node.text or "").strip() if name_node is not None else ""
        calendars.append(RemoteCalendar(urljoin(home_url, href), name or "Calendar"))
    if not calendars:
        raise CalDavError("No calendars were found in that account.")
    return calendars


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


async def events(
    account: Account,
    calendar: RemoteCalendar,
    start: datetime,
    end: datetime,
    tz: tzinfo,
    *,
    query: str | None = None,
) -> list[ical.CalendarEvent]:
    body = (
        f"{_XML_HEAD}<c:calendar-query {_XMLNS}>"
        "<d:prop><d:getetag/><c:calendar-data/></d:prop>"
        '<c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT">'
        f'<c:time-range start="{_stamp(start)}" end="{_stamp(end)}"/>'
        "</c:comp-filter></c:comp-filter></c:filter></c:calendar-query>"
    )
    response = await _request(
        account,
        "REPORT",
        calendar.href,
        body=body.encode(),
        headers={"Depth": "1", "Content-Type": "application/xml; charset=utf-8"},
    )
    root = _xml(response)
    found: list[ical.CalendarEvent] = []
    for item in root.findall("d:response", NS):
        href = _first_href(item, "d:href")
        data = item.find(".//c:calendar-data", NS)
        if href is None or data is None or not data.text:
            continue
        try:
            for event in ical.events_between(data.text, start, end, calendar.name, tz, query=query):
                found.append(
                    ical.CalendarEvent(
                        event.title,
                        event.start,
                        event.end,
                        event.all_day,
                        event.location,
                        event.calendar,
                        ref=f"caldav:{urljoin(calendar.href, href)}",
                        repeats=event.repeats,
                    )
                )
        except ical.FeedError:
            continue  # one unreadable event mustn't hide the rest
    return found


def build_event(
    title: str,
    start: datetime | date,
    end: datetime | date,
    location: str | None,
    uid: str | None = None,
    rrule: dict[str, Any] | None = None,
    exdates: list[datetime] | list[date] | None = None,
) -> tuple[str, bytes]:
    """An iCalendar event; dates (not datetimes) make it all-day, `end` exclusive. A
    repeating one has `rrule` (e.g. {"freq": "weekly", "until": ...}) and `exdates`."""
    cal: Any = Calendar()  # icalendar is only partly typed
    cal.add("prodid", "-//Jarvis//Family assistant//EN")
    cal.add("version", "2.0")
    event: Any = Event()
    uid = uid or f"{uuid.uuid4()}@jarvis"
    event.add("uid", uid)
    event.add("dtstamp", datetime.now(UTC))
    event.add("dtstart", start)
    event.add("dtend", end)
    event.add("summary", title)
    if location:
        event.add("location", location)
    if rrule:
        event.add("rrule", rrule)
    if exdates:
        event.add("exdate", exdates)
    cal.add_component(event)
    return uid, cal.to_ical()


async def create(
    account: Account,
    calendar: RemoteCalendar,
    title: str,
    start: datetime | date,
    minutes: int,
    location: str | None,
    end: datetime | date | None = None,
    rrule: dict[str, Any] | None = None,
    exdates: list[datetime] | list[date] | None = None,
) -> str:
    """Add an event; `end` (exclusive, a date for an all-day event) overrides `minutes`."""
    uid, body = build_event(
        title,
        start,
        end if end is not None else start + timedelta(minutes=minutes),
        location,
        rrule=rrule,
        exdates=exdates,
    )
    href = urljoin(
        calendar.href if calendar.href.endswith("/") else calendar.href + "/", f"{uid}.ics"
    )
    response = await _request(
        account,
        "PUT",
        href,
        body=body,
        headers={"Content-Type": "text/calendar; charset=utf-8", "If-None-Match": "*"},
    )
    if response.status_code not in (200, 201, 204):
        raise CalDavError(f"The calendar server refused the new event ({response.status_code}).")
    return f"caldav:{href}"


async def fetch_event(account: Account, href: str) -> tuple[str, str | None]:
    response = await _request(account, "GET", href)
    if response.status_code == 404:
        raise CalDavError("That event no longer exists.")
    if response.status_code >= 400:
        raise CalDavError(f"The calendar server returned {response.status_code}.")
    return response.text, response.headers.get("etag")


async def update(account: Account, href: str, changes: dict[str, Any]) -> None:
    """Change title/start/end/location of a stored event (the whole series if it repeats)."""
    text, etag = await fetch_event(account, href)
    cal: Any = Calendar.from_ical(text)
    for component in cal.walk("VEVENT"):
        for key, value in changes.items():
            if key in component:
                del component[key]
            if value is not None:
                component.add(key, value)
        break
    headers = {"Content-Type": "text/calendar; charset=utf-8"}
    if etag:
        headers["If-Match"] = etag  # don't overwrite a change made meanwhile
    response = await _request(account, "PUT", href, body=cal.to_ical(), headers=headers)
    if response.status_code == 412:
        raise CalDavError("The event changed on the server; try again.")
    if response.status_code not in (200, 201, 204):
        raise CalDavError(f"The calendar server refused the change ({response.status_code}).")


async def delete(account: Account, href: str) -> None:
    response = await _request(account, "DELETE", href)
    if response.status_code not in (200, 204, 404):
        raise CalDavError(f"The calendar server refused to delete it ({response.status_code}).")
