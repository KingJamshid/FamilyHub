"""Calendar tools (BUILD_SPEC §22). Phase 4a.2: read-only, from iCal feeds.

Only calendars the member can see are consulted: their own connections plus family-wide
ones (RLS enforces the same). Microsoft calendars join this tool in Phase 4a.3.
"""

from dataclasses import dataclass
from datetime import date, datetime, tzinfo

import structlog
from pydantic import Field
from sqlalchemy import select, update

from app.database.entities import IntegrationConnection, Tenant
from app.integrations import ical
from app.integrations.service import active_connections, open_secret
from app.tasks.recurrence import zone
from app.tenancy.catalogue import P
from app.tenancy.transactions import tenant_transaction
from app.tools.base import Risk, ToolArgs, ToolContext, ToolDefinition, ToolResult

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
        return bool(await active_connections(session, tool_ctx.ctx, "ical"))


def _format(event: ical.CalendarEvent, tz: tzinfo) -> str:
    start = event.start.astimezone(tz)
    if event.all_day:
        when = f"{start:%a %d %b} (all day)"
    else:
        when = f"{start:%a %d %b %H:%M}-{event.end.astimezone(tz):%H:%M}"
    where = f" @ {event.location}" if event.location else ""
    return f"- {when}: {event.title}{where} [{event.calendar}]"


async def list_events(tool_ctx: ToolContext, args: ListEventsArgs) -> ToolResult:
    feeds, tz = await _feeds(tool_ctx)
    if not feeds:
        return ToolResult(True, "No calendars are connected yet.")
    first = args.start_date or datetime.now(tz).date()
    window_start, window_end = ical.day_window(first, args.days, tz)
    events: list[ical.CalendarEvent] = []
    problems: list[str] = []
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
