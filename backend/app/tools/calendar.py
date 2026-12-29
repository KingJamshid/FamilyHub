"""Calendar tools (BUILD_SPEC §22). Phase 4a.2: read-only, from iCal feeds.

Only calendars the member can see are consulted: their own connections plus family-wide
ones (RLS enforces the same). Microsoft calendars join this tool in Phase 4a.3.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta, tzinfo
from datetime import time as clock
from typing import Any, Literal, cast

import structlog
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select, update

from app.database.entities import IntegrationConnection, Tenant
from app.integrations import caldav, event_cache, family, google, ical, microsoft
from app.integrations.service import (
    microsoft_connection,
    open_secret,
)
from app.tasks.recurrence import zone
from app.tenancy.catalogue import P
from app.tenancy.transactions import tenant_transaction
from app.tools.base import Risk, ToolArgs, ToolContext, ToolDefinition, ToolResult
from app.tools.email import graph_client

logger = structlog.get_logger(__name__)

MAX_LIST_DAYS = 31
# Searching, or listing one named calendar (cleaning it up), looks up to two years ahead.
MAX_SEARCH_DAYS = 730
DEFAULT_SEARCH_DAYS = 730
MAX_SEARCH_RESULTS = 15
MAX_CALENDAR_RESULTS = 60
# Events from today for this many days are cached per member (see upcoming_events).
CACHE_DAYS = 180
CACHE_WAIT_SECONDS = 45.0


class ListEventsArgs(ToolArgs):
    start_date: date | None = Field(
        default=None, description="First day to show (YYYY-MM-DD). Defaults to today."
    )
    days: int | None = Field(
        default=None,
        ge=1,
        le=MAX_SEARCH_DAYS,
        description=(
            "How many days to include. Defaults to 1, or to 730 (two years) when searching"
            " or listing one calendar. Up to 31 for a full listing of every calendar."
        ),
    )
    calendar: str | None = Field(
        default=None,
        max_length=100,
        description=(
            "Only events in the calendar with this name, e.g. 'Schools' (the name in [ ] after"
            " each event). Lists everything in it, up to two years ahead: use this to review"
            " or clean up a calendar."
        ),
    )
    query: str | None = Field(
        default=None,
        max_length=100,
        description=(
            "Words to search for in event titles and places, e.g. 'Rosa rowing' or"
            " 'dentist'. Use this for 'when is ... next' questions."
        ),
    )


@dataclass(frozen=True, slots=True)
class Feed:
    connection: IntegrationConnection
    url: str


async def _family_calendar(tool_ctx: ToolContext) -> family.FamilyAccounts:
    async with tenant_transaction(tool_ctx.engine, tool_ctx.ctx) as session:
        return await family.family_accounts(session, tool_ctx.ctx)


def _chosen(accounts: family.FamilyAccounts, kind: str) -> IntegrationConnection | None:
    """The family's calendar account, if it's of this kind (one calendar per family)."""
    return accounts.calendar if accounts.calendar and accounts.calendar.kind == kind else None


def _ticked(accounts: family.FamilyAccounts, key: str) -> bool:
    """Whether a calendar of the family's account counts as the family's."""
    return accounts.calendars is None or key in accounts.calendars


async def _feeds(tool_ctx: ToolContext) -> tuple[list[Feed], tzinfo]:
    async with tenant_transaction(tool_ctx.engine, tool_ctx.ctx) as session:
        accounts = await family.family_accounts(session, tool_ctx.ctx)
        tz_name = (
            await session.execute(
                select(Tenant.timezone).where(Tenant.id == tool_ctx.ctx.tenant_id)
            )
        ).scalar_one()
    chosen = _chosen(accounts, "ical")
    connections = [chosen] if chosen is not None else []
    feeds: list[Feed] = []
    for c in connections:
        secret = open_secret(tool_ctx.secrets, c)
        if secret and secret.get("url"):
            feeds.append(Feed(c, str(secret["url"])))
    return feeds, zone(tz_name)


@dataclass(frozen=True, slots=True)
class DavAccount:
    """The family's CalDAV account (e.g. iCloud) and the family's calendars in it."""

    connection: IntegrationConnection
    account: caldav.Account
    calendars: list[caldav.RemoteCalendar]

    @property
    def default(self) -> caldav.RemoteCalendar:
        wanted = self.connection.config.get("default_calendar")
        return next((c for c in self.calendars if c.href == wanted), self.calendars[0])


async def _dav_accounts(tool_ctx: ToolContext) -> list[DavAccount]:
    chosen = await _family_calendar(tool_ctx)
    connection = _chosen(chosen, "caldav")
    accounts: list[DavAccount] = []
    for c in [connection] if connection is not None else []:
        secret = open_secret(tool_ctx.secrets, c)
        calendars = [
            caldav.RemoteCalendar(str(x["href"]), str(x["name"]))
            for x in cast(list[dict[str, Any]], c.config.get("calendars") or [])
            if _ticked(chosen, str(x["href"]))
        ]
        if secret and calendars:
            account = caldav.Account(
                str(secret["url"]), str(secret["username"]), str(secret["password"])
            )
            accounts.append(DavAccount(c, account, calendars))
    return accounts


def _dav_for_ref(accounts: list[DavAccount], ref: str) -> tuple[DavAccount, str] | None:
    """Only events inside the member's own calendars: a model-supplied id can't point a
    change (made with their password) anywhere else."""
    href = ref.removeprefix("caldav:")
    for dav in accounts:
        if any(href.startswith(c.href) and href != c.href for c in dav.calendars):
            return dav, href
    return None


@dataclass(frozen=True, slots=True)
class GoogleAccount:
    client: google.GoogleClient
    calendars: list[dict[str, str]]  # {id, name, primary}
    connection: IntegrationConnection

    def owns(self, calendar_id: str) -> bool:
        return any(c["id"] == calendar_id for c in self.calendars)


async def _google_account(tool_ctx: ToolContext) -> GoogleAccount | None:
    chosen = await _family_calendar(tool_ctx)
    connection = _chosen(chosen, "google")
    if connection is None:
        return None
    calendars = [
        {str(k): str(v) for k, v in c.items()}
        for c in cast(list[dict[str, Any]], connection.config.get("calendars") or [])
        if _ticked(chosen, str(c.get("id")))
    ]
    if not calendars:
        return None
    client = google.GoogleClient(
        tool_ctx.settings, tool_ctx.secrets, tool_ctx.ctx, tool_ctx.engine, connection.id
    )
    return GoogleAccount(client, calendars, connection)


def _google_ref(ref: str) -> tuple[str, str] | None:
    """("calendar id", "event id") from "google:<calendar>:<event>"."""
    body = ref.removeprefix("google:")
    if body == ref or ":" not in body:
        return None
    calendar_id, event_id = body.rsplit(":", 1)
    return (calendar_id, event_id) if calendar_id and event_id else None


def _google_when(value: dict[str, Any], tz: tzinfo) -> tuple[datetime, bool]:
    if value.get("dateTime"):
        return datetime.fromisoformat(str(value["dateTime"])), False
    day = date.fromisoformat(str(value.get("date", "1970-01-01")))
    return datetime(day.year, day.month, day.day, tzinfo=tz), True


async def _google_events(
    account: GoogleAccount, start: datetime, end: datetime, tz: tzinfo
) -> list[ical.CalendarEvent]:
    events: list[ical.CalendarEvent] = []
    for cal in account.calendars:
        data = await account.client.request(
            "GET",
            google.calendar_path(cal["id"], "events"),
            params={
                "timeMin": start.astimezone(UTC).isoformat(),
                "timeMax": end.astimezone(UTC).isoformat(),
                "singleEvents": "true",  # repeats expanded by Google
                "orderBy": "startTime",
                "maxResults": 250,
            },
        )
        for item in google.objects(google.obj(data).get("items")):
            begin, all_day = _google_when(google.obj(item.get("start")), tz)
            finish, _ = _google_when(google.obj(item.get("end")), tz)
            events.append(
                ical.CalendarEvent(
                    title=str(item.get("summary") or "(no title)")[:200],
                    start=begin,
                    end=finish,
                    all_day=all_day,
                    location=str(item.get("location") or "")[:200],
                    calendar=cal["name"],
                    ref=f"google:{cal['id']}:{item.get('id')}",
                    repeats=bool(item.get("recurringEventId")),
                )
            )
    return events


async def _outlook_calendar(tool_ctx: ToolContext) -> bool:
    """Whether the family's calendar is its Outlook account's."""
    return _chosen(await _family_calendar(tool_ctx), "microsoft") is not None


async def _has_calendars(tool_ctx: ToolContext) -> bool:
    return (await _family_calendar(tool_ctx)).calendar is not None


async def _has_writable(tool_ctx: ToolContext) -> bool:
    """Parents can change the family calendar (a read-only calendar link can't be)."""
    if not family.can_change_calendar(tool_ctx.ctx):
        return False
    calendar = (await _family_calendar(tool_ctx)).calendar
    return calendar is not None and calendar.kind in ("caldav", "google", "microsoft")


def _graph_time(value: dict[str, Any]) -> datetime:
    # Requested in UTC via the Prefer header; Graph omits the offset.
    stamp = str(value.get("dateTime", ""))[:19]
    return datetime.fromisoformat(stamp).replace(tzinfo=UTC)


async def _outlook_events(
    tool_ctx: ToolContext, start: datetime, end: datetime
) -> list[ical.CalendarEvent]:
    graph = await graph_client(tool_ctx)
    if graph is None:
        return []
    data = await graph.request(
        "GET",
        "/me/calendarView",
        params={
            "startDateTime": start.astimezone(UTC).isoformat(),
            "endDateTime": end.astimezone(UTC).isoformat(),
            "$select": "id,subject,start,end,isAllDay,location,type",
            "$top": 100,
        },
        headers={"Prefer": 'outlook.timezone="UTC"'},
    )
    events: list[ical.CalendarEvent] = []
    for item in microsoft.objects(microsoft.obj(data).get("value")):
        events.append(
            ical.CalendarEvent(
                title=str(item.get("subject") or "(no title)")[:200],
                start=_graph_time(microsoft.obj(item.get("start"))),
                end=_graph_time(microsoft.obj(item.get("end"))),
                all_day=bool(item.get("isAllDay")),
                location=str(microsoft.obj(item.get("location")).get("displayName", ""))[:200],
                calendar="Outlook",
                ref=str(item.get("id")),
                repeats=item.get("type") in ("occurrence", "exception"),
            )
        )
    return events


def _format(event: ical.CalendarEvent, tz: tzinfo) -> str:
    start, end = event.start.astimezone(tz), event.end.astimezone(tz)
    first, last = ical.span_days(event, tz)
    days = (last - first).days + 1
    if event.all_day and days > 1:
        when = f"{first:%a %d %b %Y} to {last:%a %d %b %Y} (all day, {days} days)"
    elif event.all_day:
        when = f"{start:%a %d %b %Y} (all day)"
    elif days > 1:
        when = f"{start:%a %d %b %Y %H:%M} to {end:%a %d %b %Y %H:%M}"
    else:
        when = f"{start:%a %d %b %Y %H:%M}-{end:%H:%M}"
    where = f" @ {event.location}" if event.location else ""
    ref = f" (id: {event.ref})" if event.ref else ""
    repeats = " (repeats)" if event.repeats else ""
    return f"- {when}: {event.title}{where} [{event.calendar}]{repeats}{ref}"


@dataclass(frozen=True, slots=True)
class Gathered:
    events: list[ical.CalendarEvent]
    problems: list[str]
    connected: bool  # False when the member has no calendars at all


async def gather_events(
    tool_ctx: ToolContext,
    window_start: datetime,
    window_end: datetime,
    tz: tzinfo,
    *,
    query: str | None = None,
    limit: int | None = ical.MAX_EVENTS,
) -> Gathered:
    """Events from every calendar this member may see (their own accounts and feeds plus
    family-wide feeds), soonest first. Shared by the tool and the calendar pre-search."""
    feeds, _ = await _feeds(tool_ctx)
    # Seen by the whole family: family-shared feeds only, none of the person's accounts.
    outlook = await _outlook_calendar(tool_ctx)
    dav_accounts = await _dav_accounts(tool_ctx)
    google_account = await _google_account(tool_ctx)
    if not feeds and not outlook and not dav_accounts and google_account is None:
        return Gathered([], [], connected=False)
    events: list[ical.CalendarEvent] = []
    problems: list[str] = []
    if outlook:
        try:
            events += await _outlook_events(tool_ctx, window_start, window_end)
        except microsoft.MicrosoftError as exc:
            problems.append(f"Outlook: {exc.message}")
    if google_account is not None:
        try:
            events += await _google_events(google_account, window_start, window_end, tz)
        except google.GoogleError as exc:
            problems.append(f"Google: {exc.message}")
    for dav in dav_accounts:
        for remote in dav.calendars:
            try:
                events += await caldav.events(
                    dav.account, remote, window_start, window_end, tz, query=query
                )
            except caldav.CalDavError as exc:
                problems.append(f"{remote.name}: {exc.message}")
    for feed in feeds:
        try:
            calendar = await ical.load_calendar(
                tool_ctx.ctx.tenant_id, feed.connection.id, feed.url
            )
            # Expanding recurrences is CPU work; keep it off the event loop.
            events += await asyncio.to_thread(
                ical.events_between,
                calendar,
                window_start,
                window_end,
                feed.connection.display_name,
                tz,
                query=query,
                limit=limit,
            )
            status, error = "active", None
        except ical.FeedError as exc:
            problems.append(f"{feed.connection.display_name}: {exc}")
            status, error = "error", str(exc)[:200]
        async with tenant_transaction(tool_ctx.engine, tool_ctx.ctx) as session:
            await session.execute(
                update(IntegrationConnection)
                .where(IntegrationConnection.id == feed.connection.id)
                .values(status=status, last_error=error, last_synced_at=datetime.now(tz))
            )
    events.sort(key=lambda e: e.start)
    return Gathered(unique(events), problems, connected=True)


def unique(events: Sequence[ical.CalendarEvent]) -> list[ical.CalendarEvent]:
    """One copy of an entry that's in two connected calendars (the same iCloud calendar
    shared as a feed *and* through the account): same title, times and all-day flag.
    The editable copy (with an id) is kept."""
    kept: dict[tuple[str, datetime, datetime, bool], ical.CalendarEvent] = {}
    for e in events:
        key = (" ".join(e.title.lower().split()), e.start, e.end, e.all_day)
        if key not in kept or (kept[key].ref is None and e.ref is not None):
            kept[key] = e
    return sorted(kept.values(), key=lambda e: e.start)


async def calendar_zone(tool_ctx: ToolContext) -> tzinfo:
    return (await _tenant_zone(tool_ctx))[0]


async def upcoming_events(
    tool_ctx: ToolContext, today: date, tz: tzinfo, *, budget: float
) -> event_cache.Entry | None:
    """The member's events from today for CACHE_DAYS, from the per-member cache (shared by
    this tool and the calendar pre-search), or None if not ready within `budget`."""

    async def load() -> event_cache.Entry:
        start, end = ical.day_window(today, CACHE_DAYS, tz)
        gathered = await gather_events(tool_ctx, start, end, tz, limit=None)
        return event_cache.Entry(
            time.monotonic(), today, gathered.events, gathered.problems, gathered.connected
        )

    # Family-only results are the same for every member, and kept apart from personal ones.
    key = (
        tool_ctx.ctx.tenant_id,
        tool_ctx.ctx.tenant_id if tool_ctx.family_only else tool_ctx.ctx.membership_id,
    )
    return await event_cache.get(key, today, load, budget=budget)


async def list_events(tool_ctx: ToolContext, args: ListEventsArgs) -> ToolResult:
    tz = await calendar_zone(tool_ctx)
    first = args.start_date or datetime.now(tz).date()
    query = (args.query or "").strip() or None
    only = (args.calendar or "").strip().lower() or None
    if only and args.start_date is None:
        # Reviewing a calendar: last year's entries too, then two years ahead.
        first = first - timedelta(days=366)
    # Searching or one calendar looks well ahead; a full listing is kept to a month.
    days = (
        (args.days or DEFAULT_SEARCH_DAYS) if query or only else min(args.days or 1, MAX_LIST_DAYS)
    )
    if only and args.start_date is None and args.days is None:
        days += 366
    window_start, window_end = ical.day_window(first, days, tz)
    today = datetime.now(tz).date()
    cached = None
    if today <= first and (first - today).days + days <= CACHE_DAYS:
        cached = await upcoming_events(tool_ctx, today, tz, budget=CACHE_WAIT_SECONDS)
    if cached is not None:
        connected, problems = cached.connected, cached.problems
        events = [e for e in cached.events if e.start < window_end and e.end > window_start]
    else:
        gathered = await gather_events(tool_ctx, window_start, window_end, tz, limit=None)
        connected, events, problems = gathered.connected, gathered.events, gathered.problems
    if not connected:
        return ToolResult(True, "No calendars are connected yet.")
    last_day = window_end.date() - timedelta(days=1)
    span = f"{window_start:%a %d %b %Y}" + (f" to {last_day:%a %d %b %Y}" if days > 1 else "")
    notes: list[str] = []
    limit = MAX_SEARCH_RESULTS
    if only:
        names = sorted({e.calendar for e in events})
        events = [e for e in events if only in e.calendar.lower()]
        limit = MAX_CALENDAR_RESULTS
        if not events:
            notes.append(
                f"(No calendar called “{args.calendar}” has events; calendars:"
                f" {', '.join(names) or 'none'}.)"
            )
    if query:
        asked = ical.words(query)
        # A misspelt entry ("Isle of white") or a word no entry uses mustn't hide the rest.
        used = ical.searchable(asked, events) or asked
        if left_out := [w for w in asked if w not in used]:
            notes.append(
                f"(No entry mentions “{' '.join(left_out)}”, so the search used"
                f" “{' '.join(used)}”.)"
            )
        events = [e for e in events if ical.mentions_all(e, used)]
        header = f"Events matching “{query}” from {span} (soonest first):"
        empty = "(no matching events)"
    elif only:
        header, empty = f"Events in “{args.calendar}” from {span}:", "(nothing in it)"
    else:
        header, empty = f"Events for {span}:", "(nothing scheduled)"
    if (query or only) and len(events) > limit:
        notes.append(f"(Showing the first {limit} of {len(events)}; ask for later dates for more.)")
        events = events[:limit]
    lines = [header, *notes] + ([_format(e, tz) for e in events] or [empty])
    if problems:
        lines.append("Couldn't read: " + "; ".join(problems))
    return ToolResult(True, "\n".join(lines))


CALENDAR_LIST = ToolDefinition(
    name="calendar.list",
    version=1,
    description=(
        "Look up the family's calendars (the person's own and the shared family ones)."
        " Use it for ANY question about plans, events, activities or when or where"
        " something happens: 'what's on tomorrow' (start_date, days) or 'when is Rosa"
        " rowing next' (query='Rosa rowing'). Never say you don't know a date before"
        " checking here."
    ),
    input_model=ListEventsArgs,
    handler=list_events,
    permissions=(P.CALENDAR_READ,),
    risk=Risk.LOW,
    autonomous=True,
    data_scopes=("calendar",),
    available=_has_calendars,
    # Big family feeds take a few seconds to download and parse on first use.
    timeout_seconds=60,
    summarise=lambda a: (
        f"Search the calendar for “{a.query}”"
        if a.query
        else f"Check the calendar ({a.days or 1} day{'s' if (a.days or 1) > 1 else ''})"
    ),
)


# --- Changing calendars (Outlook and CalDAV/iCloud) --------------------------------


class NewEvent(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    start: datetime | None = Field(
        default=None, description="Start, local time, e.g. 2026-12-31T16:00 (timed events)"
    )
    duration_minutes: int = Field(default=60, ge=5, le=60 * 24)
    day: date | None = Field(
        default=None,
        description="An all-day event: its first day (YYYY-MM-DD), instead of start",
    )
    end_day: date | None = Field(
        default=None, description="An all-day event's last day (inclusive), if more than one"
    )
    location: str | None = Field(default=None, max_length=200)
    repeat: Literal["daily", "weekly"] | None = Field(
        default=None,
        description="Repeats daily or weekly (on the start's weekday), from the first date",
    )
    repeat_until: date | None = Field(
        default=None, description="The last day it can happen on (needed with repeat)"
    )
    skip_days: list[date] = Field(
        default_factory=list[date],
        max_length=120,
        description="Days it doesn't happen on (e.g. half-term week), YYYY-MM-DD",
    )

    @model_validator(mode="after")
    def _when(self) -> "NewEvent":
        if (self.start is None) == (self.day is None):
            raise ValueError("Give start (a timed event) or day (an all-day event).")
        if self.end_day is not None and (self.day is None or self.end_day < self.day):
            raise ValueError("end_day is for all-day events, on or after day.")
        first = self.day or (self.start.date() if self.start else None)
        if self.repeat and (self.repeat_until is None or (first and self.repeat_until < first)):
            raise ValueError("A repeating event needs repeat_until, on or after its first day.")
        if (self.repeat_until or self.skip_days) and not self.repeat:
            raise ValueError("repeat_until and skip_days are for repeating events.")
        return self


class CreateEventArgs(ToolArgs):
    """One event (its fields here) or several (`events`): one confirmation for all."""

    title: str | None = Field(default=None, min_length=1, max_length=200)
    start: datetime | None = Field(
        default=None, description="Start, local time, e.g. 2026-12-31T16:00 (timed events)"
    )
    duration_minutes: int = Field(default=60, ge=5, le=60 * 24)
    day: date | None = Field(
        default=None,
        description=(
            "An all-day event (holidays, term dates, birthdays): its first day (YYYY-MM-DD),"
            " instead of start"
        ),
    )
    end_day: date | None = Field(
        default=None,
        description="An all-day event's last day (inclusive), e.g. a half-term week",
    )
    location: str | None = Field(default=None, max_length=200)
    repeat: Literal["daily", "weekly"] | None = Field(
        default=None,
        description=(
            "Repeats daily or weekly (on the start's weekday): one repeating event instead of"
            " many, e.g. a weekly club for a school term"
        ),
    )
    repeat_until: date | None = Field(
        default=None, description="The last day it can happen on (needed with repeat)"
    )
    skip_days: list[date] = Field(
        default_factory=list[date],
        max_length=120,
        description="Days a repeating event doesn't happen on (e.g. half-term), YYYY-MM-DD",
    )
    events: list[NewEvent] = Field(
        default_factory=list[NewEvent],
        max_length=40,
        description="Several events to add at once (up to 40), e.g. a year of term dates",
    )
    calendar: str | None = Field(
        default=None,
        max_length=80,
        description=(
            "Which calendar, by name (e.g. 'Home', 'Outlook'). Leave out for their main one."
        ),
    )

    @model_validator(mode="after")
    def _some(self) -> "CreateEventArgs":
        if self.title is not None:
            NewEvent.model_validate(self._single())  # the same rules for one event
        elif not self.events:
            raise ValueError("Give one event (title and start or day), or events.")
        return self

    def _single(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "start": self.start,
            "duration_minutes": self.duration_minutes,
            "day": self.day,
            "end_day": self.end_day,
            "location": self.location,
            "repeat": self.repeat,
            "repeat_until": self.repeat_until,
            "skip_days": self.skip_days,
        }

    def items(self) -> list[NewEvent]:
        single = [NewEvent.model_validate(self._single())] if self.title is not None else []
        return single + list(self.events)


def _when_text(event: NewEvent, tz: tzinfo) -> str:
    if event.repeat:
        first = event.day or (event.start.date() if event.start else None)
        assert first is not None  # noqa: S101 - NewEvent requires start or day
        every = "every day" if event.repeat == "daily" else f"every {first:%A}"
        at = f" at {_local(event.start, tz):%H:%M}" if event.start else " (all day)"
        until = f" until {event.repeat_until:%a %d %b %Y}" if event.repeat_until else ""
        skips = (
            f", not on {', '.join(f'{d:%d %b}' for d in sorted(event.skip_days))}"
            if event.skip_days
            else ""
        )
        return f"{every}{at} from {first:%a %d %b %Y}{until}{skips}"
    if event.day is not None:
        last = event.end_day or event.day
        if last == event.day:
            return f"{event.day:%a %d %b %Y} (all day)"
        return f"{event.day:%a %d %b %Y} to {last:%a %d %b %Y} (all day)"
    assert event.start is not None  # noqa: S101 - NewEvent requires start or day
    return f"{_local(event.start, tz):%a %d %b %Y %H:%M}"


def _ical_rrule(event: NewEvent, tz: tzinfo) -> dict[str, Any] | None:
    """iCalendar's repeat rule: UNTIL is a date for all-day events, else the end of the
    last day in UTC."""
    if not event.repeat or event.repeat_until is None:
        return None
    until: date | datetime = event.repeat_until
    if event.start is not None:
        until = datetime.combine(event.repeat_until, clock(23, 59, 59), tzinfo=tz).astimezone(UTC)
    return {"freq": event.repeat, "until": until}


def _skipped(event: NewEvent, tz: tzinfo) -> list[datetime] | list[date]:
    """The skipped occurrences: whole days, or the start time on each skipped day."""
    if event.start is None:
        return sorted(event.skip_days)
    start = _local(event.start, tz)
    return [datetime.combine(d, start.timetz()) for d in sorted(event.skip_days)]


def _rrule_text(event: NewEvent, tz: tzinfo, tz_name: str) -> list[str]:
    """The same as RRULE/EXDATE lines (Google)."""
    rule = _ical_rrule(event, tz)
    if rule is None:
        return []
    until = rule["until"]
    stamp = until.strftime("%Y%m%dT%H%M%SZ") if isinstance(until, datetime) else f"{until:%Y%m%d}"
    lines = [f"RRULE:FREQ={str(rule['freq']).upper()};UNTIL={stamp}"]
    skipped = _skipped(event, tz)
    if skipped and event.start is not None:
        lines.append(f"EXDATE;TZID={tz_name}:" + ",".join(f"{d:%Y%m%dT%H%M%S}" for d in skipped))
    elif skipped:
        lines.append("EXDATE;VALUE=DATE:" + ",".join(f"{d:%Y%m%d}" for d in skipped))
    return lines


def _outlook_recurrence(event: NewEvent, first: date) -> dict[str, Any] | None:
    if not event.repeat or event.repeat_until is None:
        return None
    pattern: dict[str, Any] = {"type": event.repeat, "interval": 1}
    if event.repeat == "weekly":
        pattern["daysOfWeek"] = [f"{first:%A}".lower()]
    return {
        "pattern": pattern,
        "range": {
            "type": "endDate",
            "startDate": first.isoformat(),
            "endDate": event.repeat_until.isoformat(),
        },
    }


async def _tenant_zone(tool_ctx: ToolContext) -> tuple[tzinfo, str]:
    async with tenant_transaction(tool_ctx.engine, tool_ctx.ctx) as session:
        name = (
            await session.execute(
                select(Tenant.timezone).where(Tenant.id == tool_ctx.ctx.tenant_id)
            )
        ).scalar_one()
    return zone(name), name


def _event_body(
    title: str, start: datetime, minutes: int, location: str | None, tz_name: str
) -> dict[str, Any]:
    end = start + timedelta(minutes=minutes)
    body: dict[str, Any] = {
        "subject": title,
        "start": {"dateTime": start.replace(tzinfo=None).isoformat(), "timeZone": tz_name},
        "end": {"dateTime": end.replace(tzinfo=None).isoformat(), "timeZone": tz_name},
    }
    if location:
        body["location"] = {"displayName": location}
    return body


def _all_day_body(
    title: str, first: date, last: date, location: str | None, tz_name: str
) -> dict[str, Any]:
    """Outlook's all-day event: midnight to midnight, the end exclusive."""
    after = last + timedelta(days=1)
    body: dict[str, Any] = {
        "subject": title,
        "isAllDay": True,
        "start": {"dateTime": f"{first.isoformat()}T00:00:00", "timeZone": tz_name},
        "end": {"dateTime": f"{after.isoformat()}T00:00:00", "timeZone": tz_name},
    }
    if location:
        body["location"] = {"displayName": location}
    return body


def _local(moment: datetime, tz: tzinfo) -> datetime:
    return moment.astimezone(tz) if moment.tzinfo else moment.replace(tzinfo=tz)


Target = tuple[
    str, Any
]  # ("outlook", None) | ("dav", (DavAccount, RemoteCalendar)) | ("google", id)


@dataclass(frozen=True, slots=True)
class WritableCalendar:
    """A calendar this member can add events to, from their own accounts."""

    key: str  # "dav:<connection>:<href>" | "google:<connection>:<id>" | "outlook:<connection>"
    name: str
    account: str  # e.g. "iCloud calendar", "Google (sam@gmail.com)"
    connection_id: str
    target: Target
    is_default: bool = False


async def writable_calendars(tool_ctx: ToolContext) -> list[WritableCalendar]:
    """The family calendars parents can add to, default first (Connections). Children
    can't add. Reads only stored settings (no network)."""
    if not family.can_change_calendar(tool_ctx.ctx):
        return []
    found: list[WritableCalendar] = []
    chosen: str | None = None
    for dav in await _dav_accounts(tool_ctx):
        if dav.connection.config.get("preferred"):
            chosen = f"dav:{dav.connection.id}:{dav.default.href}"
        for remote in [dav.default, *(c for c in dav.calendars if c != dav.default)]:
            found.append(
                WritableCalendar(
                    f"dav:{dav.connection.id}:{remote.href}",
                    remote.name,
                    dav.connection.display_name,
                    str(dav.connection.id),
                    ("dav", (dav, remote)),
                )
            )
    account = await _google_account(tool_ctx)
    if account is not None:
        wanted = account.connection.config.get("default_calendar")
        ordered = sorted(
            account.calendars, key=lambda c: (c["id"] != wanted, c["primary"] != "True")
        )
        if account.connection.config.get("preferred"):
            chosen = f"google:{account.connection.id}:{ordered[0]['id']}"
        found += [
            WritableCalendar(
                f"google:{account.connection.id}:{c['id']}",
                c["name"],
                account.connection.display_name,
                str(account.connection.id),
                ("google", c["id"]),
            )
            for c in ordered
        ]
    async with tenant_transaction(tool_ctx.engine, tool_ctx.ctx) as session:
        outlook = (
            await microsoft_connection(session, tool_ctx.ctx)
            if await _outlook_calendar(tool_ctx)
            else None
        )
    if outlook is not None:
        key = f"outlook:{outlook.id}"
        if outlook.config.get("preferred"):
            chosen = key
        found.append(
            WritableCalendar(
                key, "Outlook", outlook.display_name, str(outlook.id), ("outlook", None)
            )
        )
    if not found:
        return []
    first = next((c for c in found if c.key == chosen), found[0])
    rest = [c for c in found if c is not first]
    return [replace(first, is_default=True), *rest]


def writable_summary(calendars: Sequence[WritableCalendar]) -> str | None:
    """For the model: where new events can go, and how to pick."""
    if not calendars:
        return None
    names = ", ".join(c.name + (" (default)" if c.is_default else "") for c in calendars)
    return (
        f"Calendars you can add events to: {names}. Pick the one that clearly fits (e.g."
        " school events in a school calendar); otherwise use the default. Say which"
        " calendar you used."
    )


async def _create_one(
    tool_ctx: ToolContext, chosen: WritableCalendar, event: NewEvent, tz: tzinfo, tz_name: str
) -> ToolResult:
    name, (kind, target) = chosen.name, chosen.target
    when = _when_text(event, tz)
    first = event.day
    last = event.end_day or event.day
    start = _local(event.start, tz) if event.start is not None else None
    try:
        if kind == "outlook":
            graph = await graph_client(tool_ctx)
            if graph is None:
                return ToolResult.error("NOT_CONNECTED", "No Outlook calendar is connected.")
            body = (
                _all_day_body(event.title, first, last, event.location, tz_name)
                if first is not None and last is not None
                else _event_body(
                    event.title,
                    start or datetime.now(tz),
                    event.duration_minutes,
                    event.location,
                    tz_name,
                )
            )
            day_one = first or (start.date() if start else datetime.now(tz).date())
            if recurrence := _outlook_recurrence(event, day_one):
                body["recurrence"] = recurrence
            created = await graph.request("POST", "/me/events", body=body)
            ref = str(microsoft.obj(created).get("id"))
            if recurrence and event.skip_days:
                await _outlook_skip(graph, ref, event, tz)
        elif kind == "google":
            account = await _google_account(tool_ctx)
            if account is None:
                return ToolResult.error("NOT_CONNECTED", "No Google calendar is connected.")
            if first is not None and last is not None:
                span = {
                    "start": {"date": first.isoformat()},
                    "end": {"date": (last + timedelta(days=1)).isoformat()},
                }
            else:
                timed = _event_body(
                    event.title,
                    start or datetime.now(tz),
                    event.duration_minutes,
                    event.location,
                    tz_name,
                )
                span = {"start": timed["start"], "end": timed["end"]}
            created = await account.client.request(
                "POST",
                google.calendar_path(str(target), "events"),
                body={
                    "summary": event.title,
                    **span,
                    **({"location": event.location} if event.location else {}),
                    **({"recurrence": _rrule_text(event, tz, tz_name)} if event.repeat else {}),
                },
            )
            ref = f"google:{target}:{google.obj(created).get('id')}"
        else:
            dav, remote = target
            if first is not None and last is not None:
                ref = await caldav.create(
                    dav.account,
                    remote,
                    event.title,
                    first,
                    0,
                    event.location,
                    end=last + timedelta(days=1),
                    rrule=_ical_rrule(event, tz),
                    exdates=_skipped(event, tz),
                )
            else:
                ref = await caldav.create(
                    dav.account,
                    remote,
                    event.title,
                    start or datetime.now(tz),
                    event.duration_minutes,
                    event.location,
                    rrule=_ical_rrule(event, tz),
                    exdates=_skipped(event, tz),
                )
    except (caldav.CalDavError, google.GoogleError, microsoft.MicrosoftError) as exc:
        return ToolResult.error(exc.code, exc.message)
    return ToolResult(
        True,
        f"Added “{event.title}” on {when} to {name} (id: {ref}).",
        done=f"Added “{event.title}” on {when} to {name}",
    )


async def _outlook_skip(graph: Any, series_id: str, event: NewEvent, tz: tzinfo) -> None:
    """Outlook can't be told skipped days up front: delete those occurrences."""
    first, last = min(event.skip_days), max(event.skip_days)
    data = await graph.request(
        "GET",
        f"/me/events/{series_id}/instances",
        params={
            "startDateTime": datetime.combine(first, clock(0), tzinfo=tz)
            .astimezone(UTC)
            .isoformat(),
            "endDateTime": datetime.combine(last + timedelta(days=1), clock(0), tzinfo=tz)
            .astimezone(UTC)
            .isoformat(),
            "$select": "id,start",
        },
        headers={"Prefer": 'outlook.timezone="UTC"'},
    )
    skip = set(event.skip_days)
    for item in microsoft.objects(microsoft.obj(data).get("value")):
        when = _graph_time(microsoft.obj(item.get("start"))).astimezone(tz).date()
        if when in skip:
            await graph.request("DELETE", f"/me/events/{item.get('id')}")


def _changes_calendar[A: ToolArgs](
    handler: Callable[[ToolContext, A], Awaitable[ToolResult]],
) -> Callable[[ToolContext, A], Awaitable[ToolResult]]:
    """After adding, changing or deleting events, forget the family's cached calendar,
    or the next listing shows it as it was."""

    async def run(tool_ctx: ToolContext, args: A) -> ToolResult:
        try:
            return await handler(tool_ctx, args)
        finally:
            event_cache.forget_tenant(tool_ctx.ctx.tenant_id)

    return run


async def create_event(tool_ctx: ToolContext, args: CreateEventArgs) -> ToolResult:
    tz, tz_name = await _tenant_zone(tool_ctx)
    calendars = await writable_calendars(tool_ctx)
    if not calendars:
        return ToolResult.error("NOT_CONNECTED", "No calendar Jarvis can add to is connected.")
    chosen = calendars[0]
    if args.calendar:
        wanted = args.calendar.strip().lower()
        matched = [c for c in calendars if c.name.lower() == wanted]
        if not matched:
            names = ", ".join(dict.fromkeys(c.name for c in calendars))
            return ToolResult.error(
                "UNKNOWN_CALENDAR",
                f"There's no calendar called “{args.calendar}”. Choose from: {names}.",
            )
        chosen = matched[0]
    items = args.items()
    results = [(e, await _create_one(tool_ctx, chosen, e, tz, tz_name)) for e in items]
    if len(results) == 1:
        return results[0][1]
    added = [r for _, r in results if r.ok]
    failed = [f"“{e.title}” ({r.content})" for e, r in results if not r.ok]
    lines = [f"Added {len(added)} of {len(results)} events to {chosen.name}:"]
    lines += [f"- {r.content}" for r in added]
    if failed:
        lines.append("Not added: " + "; ".join(failed))
    return ToolResult(
        bool(added),
        "\n".join(lines),
        done=f"Added {len(added)} of {len(results)} events to {chosen.name}",
    )


def _summarise_create(args: CreateEventArgs) -> str:
    items = args.items()
    where = args.calendar or "your default calendar"
    if len(items) == 1 and items[0].repeat:
        event = items[0]
        return f"Add “{event.title}” {_when_text(event, UTC)} to {where}"
    if len(items) == 1:
        event = items[0]
        when = (
            f"{event.day:%a %d %b %Y}"
            + (
                f" to {event.end_day:%a %d %b %Y}"
                if event.end_day and event.end_day != event.day
                else ""
            )
            + " (all day)"
            if event.day
            else f"{event.start:%a %d %b %H:%M}"
            if event.start
            else ""
        )
        return f"Add “{event.title}” on {when} to {where}"
    shown = ", ".join(f"“{e.title}”" for e in items[:4])
    more = f" and {len(items) - 4} more" if len(items) > 4 else ""
    return f"Add {len(items)} events to {where}: {shown}{more}"


CALENDAR_CREATE = ToolDefinition(
    name="calendar.create",
    version=3,
    description=(
        "Add events to one of the person's own calendars (iPhone/iCloud, Google or Outlook)."
        " Holidays, term dates and other whole days are all-day: give `day` (and `end_day`"
        " for several days), not a start time. Something that happens every week or day"
        " (a club, lessons, a lift) is ONE repeating event: `repeat` 'weekly' with"
        " `repeat_until` and any `skip_days` (holidays), not many separate events. To add"
        " several (e.g. a year of term dates, or a week of clubs), pass them all in `events`"
        " in ONE call; the person confirms them together."
        " Afterwards say only what the result says was added."
    ),
    input_model=CreateEventArgs,
    handler=_changes_calendar(create_event),
    permissions=(P.CALENDAR_WRITE,),
    risk=Risk.MEDIUM,
    # The family chose to confirm every new event (spec §22 allows either).
    requires_confirmation=True,
    data_scopes=("calendar",),
    available=_has_writable,
    summarise=_summarise_create,
)


class UpdateEventArgs(ToolArgs):
    event_id: str = Field(min_length=10, max_length=600, description="Id from calendar_list")
    title: str | None = Field(default=None, max_length=200)
    start: datetime | None = None
    duration_minutes: int | None = Field(default=None, ge=5, le=60 * 24)
    location: str | None = Field(default=None, max_length=200)


async def _update_dav(tool_ctx: ToolContext, args: UpdateEventArgs, tz: tzinfo) -> ToolResult:
    found = _dav_for_ref(await _dav_accounts(tool_ctx), args.event_id)
    if found is None:
        return ToolResult.error("UNKNOWN_EVENT", "That event isn't in one of your calendars.")
    dav, href = found
    changes: dict[str, Any] = {}
    if args.title:
        changes["summary"] = args.title
    if args.start:
        start = _local(args.start, tz)
        changes["dtstart"] = start
        changes["dtend"] = start + timedelta(minutes=args.duration_minutes or 60)
        changes["duration"] = None  # DTEND replaces any DURATION
    if args.location is not None:
        changes["location"] = args.location or None
    try:
        await caldav.update(dav.account, href, changes)
    except caldav.CalDavError as exc:
        return ToolResult.error(exc.code, exc.message)
    return ToolResult(True, "The event was updated.")


async def _google_target(
    tool_ctx: ToolContext, event_id: str
) -> tuple[GoogleAccount, str, str] | ToolResult:
    account = await _google_account(tool_ctx)
    ref = _google_ref(event_id)
    if account is None or ref is None or not account.owns(ref[0]):
        return ToolResult.error("UNKNOWN_EVENT", "That event isn't in one of your calendars.")
    return account, ref[0], ref[1]


async def _update_google(tool_ctx: ToolContext, args: UpdateEventArgs, tz_name: str) -> ToolResult:
    found = await _google_target(tool_ctx, args.event_id)
    if isinstance(found, ToolResult):
        return found
    account, calendar_id, event_id = found
    patch: dict[str, Any] = {}
    if args.title:
        patch["summary"] = args.title
    if args.start:
        body = _event_body("", args.start, args.duration_minutes or 60, None, tz_name)
        patch["start"], patch["end"] = body["start"], body["end"]
    if args.location is not None:
        patch["location"] = args.location
    try:
        await account.client.request(
            "PATCH", google.calendar_path(calendar_id, "events", event_id), body=patch
        )
    except google.GoogleError as exc:
        return ToolResult.error(exc.code, exc.message)
    return ToolResult(True, "The Google Calendar event was updated.")


async def update_event(tool_ctx: ToolContext, args: UpdateEventArgs) -> ToolResult:
    tz, tz_name = await _tenant_zone(tool_ctx)
    if not (args.title or args.start or args.location is not None):
        return ToolResult.error("NOTHING_TO_CHANGE", "Say what should change.")
    if args.event_id.startswith("caldav:"):
        return await _update_dav(tool_ctx, args, tz)
    if args.event_id.startswith("google:"):
        return await _update_google(tool_ctx, args, tz_name)
    graph = await graph_client(tool_ctx)
    if graph is None:
        return ToolResult.error("NOT_CONNECTED", "No Outlook calendar is connected.")
    patch: dict[str, Any] = {}
    if args.title:
        patch["subject"] = args.title
    if args.start:
        patch |= {
            k: v
            for k, v in _event_body(
                "", args.start, args.duration_minutes or 60, None, tz_name
            ).items()
            if k in ("start", "end")
        }
    if args.location is not None:
        patch["location"] = {"displayName": args.location}
    try:
        await graph.request("PATCH", f"/me/events/{args.event_id}", body=patch)
    except microsoft.MicrosoftError as exc:
        return ToolResult.error(exc.code, exc.message)
    return ToolResult(True, "The Outlook event was updated.")


CALENDAR_UPDATE = ToolDefinition(
    name="calendar.update",
    version=2,
    description=(
        "Change an event in one of the person's own calendars (title, time or place), by its"
        " id from calendar_list. The person confirms first."
    ),
    input_model=UpdateEventArgs,
    handler=_changes_calendar(update_event),
    permissions=(P.CALENDAR_WRITE,),
    risk=Risk.HIGH,
    requires_confirmation=True,
    child_requires_approval=True,
    data_scopes=("calendar",),
    available=_has_writable,
    summarise=lambda a: (
        "Change a calendar event"
        + (f" to “{a.title}”" if a.title else "")
        + (f" at {a.start:%a %d %b %H:%M}" if a.start else "")
    ),
)


class EventToDelete(BaseModel):
    event_id: str | None = Field(
        default=None,
        max_length=600,
        description=(
            "The event's id exactly as calendar_list showed it after “id:”. If you no longer"
            " have it, leave it out and give the title and date: never make one up."
        ),
    )
    title: str = Field(min_length=1, max_length=200, description="The event's title")
    day: date | None = Field(
        default=None, description="The day the event starts (YYYY-MM-DD), to find it by title"
    )


class DeleteEventArgs(ToolArgs):
    """One event (event_id, title) or several (events): the person confirms them together."""

    event_id: str | None = Field(
        default=None,
        max_length=600,
        description="Id from calendar_list (exactly as shown after “id:”; never make one up)",
    )
    title: str | None = Field(
        default=None, min_length=1, max_length=200, description="The event's title"
    )
    day: date | None = Field(
        default=None, description="The day it starts (YYYY-MM-DD), to find it by title"
    )
    events: list[EventToDelete] = Field(
        default_factory=list[EventToDelete],
        max_length=25,
        description="Several events to delete at once (up to 25), instead of event_id/title",
    )

    @model_validator(mode="after")
    def _some(self) -> "DeleteEventArgs":
        if not self.targets():
            raise ValueError("Give event_id and title, or events.")
        return self

    def targets(self) -> list[EventToDelete]:
        single = (
            [EventToDelete(event_id=self.event_id, title=self.title or "event", day=self.day)]
            if self.event_id or self.title
            else []
        )
        return single + list(self.events)


async def _delete_one(tool_ctx: ToolContext, event_id: str, title: str) -> ToolResult:
    if event_id.startswith("google:"):
        found = await _google_target(tool_ctx, event_id)
        if isinstance(found, ToolResult):
            return found
        account, calendar_id, google_id = found
        try:
            await account.client.request(
                "DELETE", google.calendar_path(calendar_id, "events", google_id)
            )
        except google.GoogleError as exc:
            return ToolResult.error(exc.code, exc.message)
        return ToolResult(True, f"Deleted “{title}” from Google Calendar.")
    if event_id.startswith("caldav:"):
        found = _dav_for_ref(await _dav_accounts(tool_ctx), event_id)
        if found is None:
            return ToolResult.error("UNKNOWN_EVENT", "That event isn't in one of your calendars.")
        dav, href = found
        try:
            await caldav.delete(dav.account, href)
        except caldav.CalDavError as exc:
            return ToolResult.error(exc.code, exc.message)
        return ToolResult(True, f"Deleted “{title}”.")
    graph = await graph_client(tool_ctx)
    if graph is None:
        return ToolResult.error(
            "UNKNOWN_EVENT",
            "That isn't an event id from calendar_list. Search for the event with"
            " calendar_list and use the id it shows.",
        )
    try:
        await graph.request("DELETE", f"/me/events/{event_id}")
    except microsoft.MicrosoftError as exc:
        return ToolResult.error(exc.code, exc.message)
    return ToolResult(True, f"Deleted “{title}” from Outlook.")


def _known_id(event_id: str | None) -> bool:
    """An id a calendar gave: ours carry a prefix; Outlook's start AAMk/AQMk."""
    return bool(event_id) and str(event_id).startswith(("caldav:", "google:", "AAMk", "AQMk"))


def _words(text: str) -> set[str]:
    return {w for w in ical.words(text) if len(w) > 2}


async def _find_by_title(tool_ctx: ToolContext, target: EventToDelete) -> str | ToolResult:
    """The id of the one event matching the title (and the start day, if given): what the
    model can still name after its tool results have gone from the chat."""
    tz = await calendar_zone(tool_ctx)
    today = datetime.now(tz).date()
    first = target.day or today - timedelta(days=31)
    days = 1 if target.day else MAX_SEARCH_DAYS + 31
    start, end = ical.day_window(first, days, tz)
    events = (await gather_events(tool_ctx, start, end, tz, limit=None)).events
    asked = _words(target.title)
    # Every word of the event's title is in what was asked ("School holidays" for "School
    # holidays: 31 May to 4 June").
    matches = [
        e
        for e in events
        if e.ref
        and (not target.day or ical.span_days(e, tz)[0] == target.day)
        and (title := _words(e.title))
        and title <= asked
    ]
    if len(matches) > 1:
        # A day written into the title ("School ends: Fri 9 Jul 2027") settles a tie.
        said = target.title.lower()
        dated = [
            e
            for e in matches
            if (d := ical.span_days(e, tz)[0]) and f"{d.day} {d:%b}".lower() in said
        ]
        matches = dated or matches
    if len(matches) == 1 and matches[0].ref:
        return matches[0].ref
    if not matches:
        return ToolResult.error(
            "UNKNOWN_EVENT",
            f"No event called “{target.title}”"
            + (f" on {target.day:%a %d %b %Y}" if target.day else "")
            + " was found. Use calendar_list to find it.",
        )
    listed = "; ".join(_format(e, tz).removeprefix("- ") for e in matches[:5])
    return ToolResult.error(
        "AMBIGUOUS_EVENT",
        f"More than one event matches “{target.title}”: {listed}. Give its day, or its id.",
    )


async def delete_event(tool_ctx: ToolContext, args: DeleteEventArgs) -> ToolResult:
    targets = args.targets()
    results: list[tuple[EventToDelete, ToolResult]] = []
    for t in targets:
        event_id = t.event_id if _known_id(t.event_id) else None
        if event_id is None:
            found = await _find_by_title(tool_ctx, t)
            if isinstance(found, ToolResult):
                results.append((t, found))
                continue
            event_id = found
        results.append((t, await _delete_one(tool_ctx, event_id, t.title)))
    if len(results) == 1:
        return results[0][1]
    done = [t.title for t, r in results if r.ok]
    failed = [f"“{t.title}” ({r.content})" for t, r in results if not r.ok]
    lines = [f"Deleted {len(done)} of {len(results)}: " + ", ".join(f"“{d}”" for d in done)]
    if failed:
        lines.append("Not deleted: " + "; ".join(failed))
    return ToolResult(bool(done), "\n".join(lines))


def _summarise_delete(args: DeleteEventArgs) -> str:
    targets = args.targets()
    if len(targets) == 1:
        return f"Delete “{targets[0].title}” from your calendar"
    shown = ", ".join(f"“{t.title}”" for t in targets[:5])
    more = f" and {len(targets) - 5} more" if len(targets) > 5 else ""
    return f"Delete {len(targets)} events from your calendar: {shown}{more}"


CALENDAR_DELETE = ToolDefinition(
    name="calendar.delete",
    version=4,
    description=(
        "Delete events from the person's calendars. Give each event's id as calendar_list"
        " showed it, or, if you no longer have the id (e.g. it was listed in an earlier"
        " message), its title and the day it starts (`day`): never make an id up. To delete"
        " several, pass them all in `events` in one call; the person confirms them together."
        " An event marked (repeats) is one of a series: deleting it deletes the whole series"
        " (say so first). Afterwards say only what the result says was deleted."
    ),
    input_model=DeleteEventArgs,
    handler=_changes_calendar(delete_event),
    permissions=(P.CALENDAR_DELETE,),
    risk=Risk.HIGH,
    requires_confirmation=True,
    child_requires_approval=True,
    data_scopes=("calendar",),
    available=_has_writable,
    summarise=_summarise_delete,
)
