"""Read-only iCal (.ics) calendar feeds: iPhone/iCloud public calendars, schools, clubs.

Feed URLs are capability URLs (anyone with the link can read the calendar), so they are
stored encrypted like passwords. Fetching reuses the web tool's SSRF protection, and
the feed content is untrusted (event titles and descriptions can contain anything).
"""

import time
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo
from typing import Any, cast
from urllib.parse import urlsplit, urlunsplit

import httpx
import recurring_ical_events  # pyright: ignore[reportMissingTypeStubs]
from icalendar import Calendar

from app.tools.web import BlockedAddressError, check_url

MAX_FEED_BYTES = 5 * 1024 * 1024
CACHE_SECONDS = 600
MAX_EVENTS = 60


class FeedError(Exception):
    pass


def normalise_feed_url(raw: str) -> str:
    """Accept webcal:// (as iPhone shares them) and https://; nothing else."""
    url = raw.strip()
    parts = urlsplit(url)
    if parts.scheme == "webcal":
        parts = parts._replace(scheme="https")
    if parts.scheme != "https" or not parts.hostname:
        raise FeedError("Calendar links must start with webcal:// or https://")
    return urlunsplit(parts)


@dataclass(frozen=True, slots=True)
class CalendarEvent:
    title: str
    start: datetime
    end: datetime
    all_day: bool
    location: str
    calendar: str
    # Provider id for editable events (Outlook); None for read-only feeds.
    ref: str | None = None


async def download_feed(url: str) -> str:
    """Fetch a feed's text with SSRF protection. Replaced in tests."""
    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=False) as client:
            for _ in range(4):
                await check_url(url)
                response = await client.get(
                    url, headers={"User-Agent": "Jarvis-family-assistant/0.1"}
                )
                if response.is_redirect and "location" in response.headers:
                    url = str(response.next_request.url) if response.next_request else url
                    continue
                if response.status_code >= 400:
                    raise FeedError(f"The calendar returned {response.status_code}.")
                if len(response.content) > MAX_FEED_BYTES:
                    raise FeedError("The calendar is too large.")
                return response.text
    except BlockedAddressError as exc:
        raise FeedError(str(exc)) from exc
    except httpx.HTTPError as exc:
        raise FeedError("The calendar couldn't be reached.") from exc
    raise FeedError("The calendar redirected too many times.")


_cache: dict[tuple[uuid.UUID, uuid.UUID], tuple[float, str]] = {}


async def feed_text(tenant_id: uuid.UUID, connection_id: uuid.UUID, url: str) -> str:
    # Keyed by tenant *and* connection: cached data never crosses tenants (§47).
    key = (tenant_id, connection_id)
    cached = _cache.get(key)
    if cached and time.monotonic() - cached[0] < CACHE_SECONDS:
        return cached[1]
    text = await download_feed(url)
    _cache[key] = (time.monotonic(), text)
    return text


def forget(tenant_id: uuid.UUID, connection_id: uuid.UUID) -> None:
    _cache.pop((tenant_id, connection_id), None)


def _as_datetime(value: date | datetime, tz: tzinfo) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=tz)
    return datetime(value.year, value.month, value.day, tzinfo=tz)


def events_between(
    text: str, start: datetime, end: datetime, calendar_name: str, tz: tzinfo
) -> list[CalendarEvent]:
    try:
        calendar = Calendar.from_ical(text)
    except ValueError as exc:
        raise FeedError("That doesn't look like a calendar feed.") from exc
    raw_events = cast(list[Any], recurring_ical_events.of(calendar).between(start, end))
    events: list[CalendarEvent] = []
    for component in raw_events:
        dtstart = component.get("DTSTART")
        if dtstart is None:
            continue
        begin = dtstart.dt
        dtend = component.get("DTEND")
        finish = dtend.dt if dtend is not None else begin
        all_day = not isinstance(begin, datetime)
        events.append(
            CalendarEvent(
                title=str(component.get("SUMMARY", "(no title)"))[:200],
                start=_as_datetime(begin, tz),
                end=_as_datetime(finish, tz),
                all_day=all_day,
                location=str(component.get("LOCATION", ""))[:200],
                calendar=calendar_name,
            )
        )
    events.sort(key=lambda e: e.start)
    return events[:MAX_EVENTS]


def day_window(start_day: date, days: int, tz: tzinfo) -> tuple[datetime, datetime]:
    start = datetime(start_day.year, start_day.month, start_day.day, tzinfo=tz)
    return start, start + timedelta(days=days)
