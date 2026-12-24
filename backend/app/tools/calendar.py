"""Calendar tools (BUILD_SPEC §22). Phase 4a.2: read-only, from iCal feeds.

Only calendars the member can see are consulted: their own connections plus family-wide
ones (RLS enforces the same). Microsoft calendars join this tool in Phase 4a.3.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import Any

import structlog
from pydantic import Field
from sqlalchemy import select, update

from app.database.entities import IntegrationConnection, Tenant
from app.integrations import ical, microsoft
from app.integrations.service import active_connections, open_secret
from app.tasks.recurrence import zone
from app.tenancy.catalogue import P
from app.tenancy.transactions import tenant_transaction
from app.tools.base import Risk, ToolArgs, ToolContext, ToolDefinition, ToolResult
from app.tools.email import graph_client, has_microsoft

logger = structlog.get_logger(__name__)


class ListEventsArgs(ToolArgs):
    start_date: date | None = Field(
        default=None, description="First day to show (YYYY-MM-DD). Defaults to today."
    )
    days: int = Field(default=1, ge=1, le=31, description="How many days to include")
    query: str | None = Field(
        default=None, max_length=100, description="Optional words to filter event titles"
    )


@dataclass(frozen=True, slots=True)
class Feed:
    connection: IntegrationConnection
    url: str


async def _feeds(tool_ctx: ToolContext) -> tuple[list[Feed], tzinfo]:
    async with tenant_transaction(tool_ctx.engine, tool_ctx.ctx) as session:
        connections = await active_connections(session, tool_ctx.ctx, "ical")
        tz_name = (
            await session.execute(
                select(Tenant.timezone).where(Tenant.id == tool_ctx.ctx.tenant_id)
            )
        ).scalar_one()
    feeds: list[Feed] = []
    for c in connections:
        secret = open_secret(tool_ctx.secrets, c)
        if secret and secret.get("url"):
            feeds.append(Feed(c, str(secret["url"])))
    return feeds, zone(tz_name)


async def _has_calendars(tool_ctx: ToolContext) -> bool:
    async with tenant_transaction(tool_ctx.engine, tool_ctx.ctx) as session:
        if await active_connections(session, tool_ctx.ctx, "ical"):
            return True
    return await has_microsoft(tool_ctx)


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
            "$select": "id,subject,start,end,isAllDay,location",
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
            )
        )
    return events


def _format(event: ical.CalendarEvent, tz: tzinfo) -> str:
    start = event.start.astimezone(tz)
    if event.all_day:
        when = f"{start:%a %d %b} (all day)"
    else:
        when = f"{start:%a %d %b %H:%M}-{event.end.astimezone(tz):%H:%M}"
    where = f" @ {event.location}" if event.location else ""
    ref = f" (id: {event.ref})" if event.ref else ""
    return f"- {when}: {event.title}{where} [{event.calendar}]{ref}"


async def list_events(tool_ctx: ToolContext, args: ListEventsArgs) -> ToolResult:
    feeds, tz = await _feeds(tool_ctx)
    outlook = await has_microsoft(tool_ctx)
    if not feeds and not outlook:
        return ToolResult(True, "No calendars are connected yet.")
    first = args.start_date or datetime.now(tz).date()
    window_start, window_end = ical.day_window(first, args.days, tz)
    events: list[ical.CalendarEvent] = []
    problems: list[str] = []
    if outlook:
        try:
            events += await _outlook_events(tool_ctx, window_start, window_end)
        except microsoft.MicrosoftError as exc:
            problems.append(f"Outlook: {exc.message}")
    for feed in feeds:
        try:
            text = await ical.feed_text(tool_ctx.ctx.tenant_id, feed.connection.id, feed.url)
            events += ical.events_between(
                text, window_start, window_end, feed.connection.display_name, tz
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
    if args.query:
        needle = args.query.lower()
        events = [e for e in events if needle in e.title.lower()]
    events.sort(key=lambda e: e.start)
    span = f"{window_start:%a %d %b}" + (
        f" to {window_end.date():%a %d %b}" if args.days > 1 else ""
    )
    lines = [f"Events for {span}:"] + ([_format(e, tz) for e in events] or ["(nothing scheduled)"])
    if problems:
        lines.append("Couldn't read: " + "; ".join(problems))
    return ToolResult(True, "\n".join(lines))


CALENDAR_LIST = ToolDefinition(
    name="calendar.list",
    version=1,
    description=(
        "List calendar events for a day or a range of days from the person's connected"
        " calendars and family calendars. Use for questions like 'what's on tomorrow'."
    ),
    input_model=ListEventsArgs,
    handler=list_events,
    permissions=(P.CALENDAR_READ,),
    risk=Risk.LOW,
    autonomous=True,
    data_scopes=("calendar",),
    available=_has_calendars,
    summarise=lambda a: f"Check the calendar ({a.days} day{'s' if a.days > 1 else ''})",
)


# --- Outlook calendar changes -------------------------------------------------------


class CreateEventArgs(ToolArgs):
    title: str = Field(min_length=1, max_length=200)
    start: datetime = Field(description="Start, local time, e.g. 2026-12-31T16:00")
    duration_minutes: int = Field(default=60, ge=5, le=60 * 24)
    location: str | None = Field(default=None, max_length=200)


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


async def create_event(tool_ctx: ToolContext, args: CreateEventArgs) -> ToolResult:
    graph = await graph_client(tool_ctx)
    if graph is None:
        return ToolResult.error("NOT_CONNECTED", "No Outlook calendar is connected.")
    tz, tz_name = await _tenant_zone(tool_ctx)
    start = args.start.astimezone(tz) if args.start.tzinfo else args.start
    try:
        created = await graph.request(
            "POST",
            "/me/events",
            body=_event_body(args.title, start, args.duration_minutes, args.location, tz_name),
        )
    except microsoft.MicrosoftError as exc:
        return ToolResult.error(exc.code, exc.message)
    return ToolResult(
        True,
        f"Added “{args.title}” on {start:%a %d %b %H:%M} to Outlook"
        f" (id: {microsoft.obj(created).get('id')}).",
    )


CALENDAR_CREATE = ToolDefinition(
    name="calendar.create",
    version=1,
    description="Add an event to the person's own Outlook calendar.",
    input_model=CreateEventArgs,
    handler=create_event,
    permissions=(P.CALENDAR_WRITE,),
    # Spec §22: creating low-risk personal events can be automatic.
    risk=Risk.MEDIUM,
    data_scopes=("calendar",),
    available=has_microsoft,
    summarise=lambda a: f"Add “{a.title}” at {a.start:%a %d %b %H:%M} to Outlook",
)


class UpdateEventArgs(ToolArgs):
    event_id: str = Field(min_length=10, max_length=300, description="Id from calendar_list")
    title: str | None = Field(default=None, max_length=200)
    start: datetime | None = None
    duration_minutes: int | None = Field(default=None, ge=5, le=60 * 24)
    location: str | None = Field(default=None, max_length=200)


async def update_event(tool_ctx: ToolContext, args: UpdateEventArgs) -> ToolResult:
    graph = await graph_client(tool_ctx)
    if graph is None:
        return ToolResult.error("NOT_CONNECTED", "No Outlook calendar is connected.")
    _tz, tz_name = await _tenant_zone(tool_ctx)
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
    if not patch:
        return ToolResult.error("NOTHING_TO_CHANGE", "Say what should change.")
    try:
        await graph.request("PATCH", f"/me/events/{args.event_id}", body=patch)
    except microsoft.MicrosoftError as exc:
        return ToolResult.error(exc.code, exc.message)
    return ToolResult(True, "The Outlook event was updated.")


CALENDAR_UPDATE = ToolDefinition(
    name="calendar.update",
    version=1,
    description="Change an Outlook event (title, time or place). The person confirms first.",
    input_model=UpdateEventArgs,
    handler=update_event,
    permissions=(P.CALENDAR_WRITE,),
    risk=Risk.HIGH,
    requires_confirmation=True,
    child_requires_approval=True,
    data_scopes=("calendar",),
    available=has_microsoft,
    summarise=lambda a: (
        "Change an Outlook event"
        + (f" to “{a.title}”" if a.title else "")
        + (f" at {a.start:%a %d %b %H:%M}" if a.start else "")
    ),
)


class DeleteEventArgs(ToolArgs):
    event_id: str = Field(min_length=10, max_length=300, description="Id from calendar_list")
    title: str = Field(
        min_length=1, max_length=200, description="The event's title, for the confirmation"
    )


async def delete_event(tool_ctx: ToolContext, args: DeleteEventArgs) -> ToolResult:
    graph = await graph_client(tool_ctx)
    if graph is None:
        return ToolResult.error("NOT_CONNECTED", "No Outlook calendar is connected.")
    try:
        await graph.request("DELETE", f"/me/events/{args.event_id}")
    except microsoft.MicrosoftError as exc:
        return ToolResult.error(exc.code, exc.message)
    return ToolResult(True, f"Deleted “{args.title}” from Outlook.")


CALENDAR_DELETE = ToolDefinition(
    name="calendar.delete",
    version=1,
    description="Delete an Outlook event. The person confirms first.",
    input_model=DeleteEventArgs,
    handler=delete_event,
    permissions=(P.CALENDAR_DELETE,),
    risk=Risk.HIGH,
    requires_confirmation=True,
    child_requires_approval=True,
    data_scopes=("calendar",),
    available=has_microsoft,
    summarise=lambda a: f"Delete “{a.title}” from Outlook",
)
