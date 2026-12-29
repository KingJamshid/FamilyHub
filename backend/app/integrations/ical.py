"""Read-only iCal (.ics) calendar feeds: iPhone/iCloud public calendars, schools, clubs.

Feed URLs are capability URLs (anyone with the link can read the calendar), so they are
stored encrypted like passwords. Fetching reuses the web tool's SSRF protection, and
the feed content is untrusted (event titles and descriptions can contain anything).
"""

import asyncio
import re
import time
import uuid
from collections.abc import Collection, Sequence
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
    # One occurrence of a repeating series (deleting it by `ref` deletes the series).
    repeats: bool = False
    # One occurrence of a repeating series (deleting it by `ref` deletes the series).
    repeats: bool = False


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


def parse_feed(text: str) -> Calendar:
    try:
        return Calendar.from_ical(text)
    except ValueError as exc:
        raise FeedError("That doesn't look like a calendar feed.") from exc


# Parsed calendars, keyed by tenant *and* connection so cached data never crosses
# tenants (§47). Real family calendars can hold thousands of events (several MB), and
# parsing one takes seconds, so it is done once per CACHE_SECONDS, in a worker thread.
_cache: dict[tuple[uuid.UUID, uuid.UUID], tuple[float, Calendar]] = {}
_loading: dict[tuple[uuid.UUID, uuid.UUID], asyncio.Lock] = {}


async def load_calendar(tenant_id: uuid.UUID, connection_id: uuid.UUID, url: str) -> Calendar:
    key = (tenant_id, connection_id)
    async with _loading.setdefault(key, asyncio.Lock()):  # one download per feed at a time
        cached = _cache.get(key)
        if cached and time.monotonic() - cached[0] < CACHE_SECONDS:
            return cached[1]
        text = await download_feed(url)
        calendar = await asyncio.to_thread(parse_feed, text)
        _cache[key] = (time.monotonic(), calendar)
        return calendar


def forget(tenant_id: uuid.UUID, connection_id: uuid.UUID) -> None:
    _cache.pop((tenant_id, connection_id), None)


def stem(word: str) -> str:
    """Crude English stem so 'rowing' finds 'Rosa row pick up' and 'swims' finds 'swim'."""
    for suffix in ("ing", "es", "ed", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[: -len(suffix)]
    return word


WORD = re.compile(r"[a-z0-9]+")


def normalise(text: str) -> str:
    """Lower case, "pick up"/"pick-up" -> "pickup" (likewise drop off), no possessive 's."""
    t = text.lower().replace("\u2019", "'")  # curly apostrophe, as phones type it
    t = re.sub(r"\bpick[\s-]+up\b", "pickup", t)
    t = re.sub(r"\bdrop[\s-]+off\b", "dropoff", t)
    return re.sub(r"'s\b", "", t)


def words(text: str) -> list[str]:
    return WORD.findall(normalise(text))


def event_words(event: "CalendarEvent") -> list[str]:
    return words(f"{event.title} {event.location} {event.calendar}")


def hit(term: str, found: Sequence[str]) -> bool:
    """The word (or its stem) starts one of `found`, so 'rowing' matches 'Rosa row pick up'
    but not 'tomorrow'; or a longer form of one of them ('rows' finds 'row')."""
    root = stem(term)
    return any(w.startswith(root) or (len(w) >= 4 and term.startswith(w)) for w in found)


def mentions_all(event: "CalendarEvent", terms: Sequence[str]) -> bool:
    found = event_words(event)
    return all(hit(t, found) for t in terms)


def searchable(
    terms: Sequence[str], events: Sequence["CalendarEvent"], *, keep: Collection[str] = ()
) -> list[str]:
    """The words some entry actually contains, so a typo or a misspelt entry ("Isle of
    white" for "Isle of Wight") doesn't hide everything. Words in `keep` (names) stay."""
    vocabulary = [event_words(e) for e in events]
    return [t for t in terms if t in keep or any(hit(t, v) for v in vocabulary)]


def matches(event: "CalendarEvent", query: str) -> bool:
    """Every query word appears in the event (see `hit`)."""
    return mentions_all(event, words(query))


def _as_datetime(value: date | datetime, tz: tzinfo) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=tz)
    return datetime(value.year, value.month, value.day, tzinfo=tz)


def events_between(
    source: Calendar | str,
    start: datetime,
    end: datetime,
    calendar_name: str,
    tz: tzinfo,
    *,
    query: str | None = None,
    limit: int | None = MAX_EVENTS,
) -> list[CalendarEvent]:
    """Events in the window (recurrences expanded), filtered *before* the cap is applied
    (`limit=None`: no cap). CPU-heavy on big calendars: call it via asyncio.to_thread."""
    calendar = parse_feed(source) if isinstance(source, str) else source
    # Expanded occurrences don't say they repeat: their source entries do.
    series = {
        str(c.get("UID"))
        for c in cast(list[Any], cast(Any, calendar).walk("VEVENT"))
        if c.get("RRULE") is not None or c.get("RDATE") is not None
    }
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
                repeats=str(component.get("UID")) in series,
            )
        )
    if query:
        events = [e for e in events if matches(e, query)]
    events.sort(key=lambda e: e.start)
    return events if limit is None else events[:limit]


def span_days(event: CalendarEvent, tz: tzinfo) -> tuple[date, date]:
    """First and last day the event covers, locally. All-day ends are exclusive in
    calendars (a 30 Dec-2 Jan trip ends at midnight on 3 Jan), so that day isn't counted."""
    first = event.start.astimezone(tz).date()
    end = event.end.astimezone(tz)
    if event.end <= event.start:
        return first, first
    last = (end - timedelta(days=1)).date() if event.all_day else end.date()
    if not event.all_day and end.time() == datetime.min.time():
        last = (end - timedelta(days=1)).date()  # ends exactly at midnight
    return first, max(first, last)


def day_window(start_day: date, days: int, tz: tzinfo) -> tuple[datetime, datetime]:
    start = datetime(start_day.year, start_day.month, start_day.day, tzinfo=tz)
    return start, start + timedelta(days=days)
