"""Reminders, task due-date nudges and the morning briefing (BUILD_SPEC §68.14, ADR 0008).

Each scheduled reminder has one pending job (job_queue) due at `remind_at`. The job runs
as the member who *set* the reminder, so it is refused automatically if they have since
left the family. It delivers through the free-channel layer to the member it's *for*
(a parent may remind a child), then schedules the next occurrence for repeats.

Reminders found far too late (the server was off) are marked missed rather than sent
hours afterwards; repeating ones skip ahead to their next future time.
"""

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import structlog
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.api.errors import AppError, NotFoundError, PermissionDeniedError
from app.audit.service import record
from app.config.settings import Settings
from app.database.entities import Reminder, Task, TaskAssignee, Tenant, TenantMembership, User
from app.messaging.bridges import Channels
from app.messaging.delivery import deliver
from app.scheduler.jobs import enqueue
from app.tasks.recurrence import next_occurrence, validate_rule, zone
from app.tenancy.catalogue import P
from app.tenancy.context import TenantContext
from app.tenancy.permissions import require

logger = structlog.get_logger(__name__)

REMINDER_JOB = "reminders.deliver"
MAX_LATENESS = timedelta(hours=6)
MAX_TEXT = 300

REPEATS: dict[str, str | None] = {
    "none": None,
    "daily": "FREQ=DAILY",
    "weekdays": "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR",
    "weekly": "FREQ=WEEKLY",
    "monthly": "FREQ=MONTHLY",
}


class InvalidReminderError(AppError):
    status_code = 422
    code = "INVALID_REMINDER"


@dataclass(frozen=True, slots=True)
class ReminderView:
    reminder: Reminder
    for_name: str
    set_by_name: str


async def tenant_timezone(session: AsyncSession, ctx: TenantContext) -> str:
    return (
        await session.execute(select(Tenant.timezone).where(Tenant.id == ctx.tenant_id))
    ).scalar_one()


async def _member(session: AsyncSession, ctx: TenantContext, membership_id: uuid.UUID) -> str:
    """The active member's display name, or NotFound (also stops cross-tenant ids)."""
    name = (
        await session.execute(
            select(User.display_name)
            .join(TenantMembership, TenantMembership.user_id == User.id)
            .where(
                TenantMembership.id == membership_id,
                TenantMembership.tenant_id == ctx.tenant_id,
                TenantMembership.status == "active",
            )
        )
    ).scalar_one_or_none()
    if name is None:
        raise NotFoundError
    return name


async def find_member(session: AsyncSession, ctx: TenantContext, name: str) -> uuid.UUID | None:
    """A family member by display name (case-insensitive; first name is enough)."""
    rows = (
        await session.execute(
            select(TenantMembership.id, User.display_name)
            .join(User, User.id == TenantMembership.user_id)
            .where(
                TenantMembership.tenant_id == ctx.tenant_id,
                TenantMembership.status == "active",
                TenantMembership.is_screen.is_(False),
            )
        )
    ).all()
    wanted = name.strip().lower()
    exact = [m for m, n in rows if n.lower() == wanted]
    first = [m for m, n in rows if n.lower().split(" ")[0] == wanted]
    matches = exact or first
    return matches[0] if len(matches) == 1 else None


async def schedule(session: AsyncSession, ctx: TenantContext, reminder: Reminder) -> None:
    await enqueue(
        session,
        ctx,
        REMINDER_JOB,
        {"reminder_id": str(reminder.id), "remind_at": reminder.remind_at.isoformat()},
        run_at=reminder.remind_at,
    )


async def create_reminder(
    session: AsyncSession,
    ctx: TenantContext,
    *,
    text: str | None,
    remind_at: datetime,
    repeat: str = "none",
    recipient_membership_id: uuid.UUID | None = None,
    task_id: uuid.UUID | None = None,
    kind: str = "reminder",
) -> Reminder:
    recipient = recipient_membership_id or ctx.membership_id
    if recipient == ctx.membership_id:
        require(ctx, P.TASKS_PERSONAL_WRITE)
    else:
        require(ctx, P.TASKS_ASSIGN)  # reminding someone else, e.g. a parent to a child
    await _member(session, ctx, recipient)
    text = (text or "").strip()[:MAX_TEXT] or None
    if text is None and task_id is None:
        raise InvalidReminderError("Say what the reminder is for.")
    if repeat not in REPEATS:
        raise InvalidReminderError("Repeat must be none, daily, weekdays, weekly or monthly.")
    rule = REPEATS[repeat]
    if rule is not None:
        rule = validate_rule(rule)
    if remind_at.tzinfo is None:
        remind_at = remind_at.replace(tzinfo=zone(await tenant_timezone(session, ctx)))
    # Whole seconds: repeat rules work to the second.
    remind_at = remind_at.astimezone(UTC).replace(microsecond=0)
    if remind_at < datetime.now(UTC) - timedelta(minutes=1):
        raise InvalidReminderError("That time has already passed.")
    reminder = Reminder(
        tenant_id=ctx.tenant_id,
        task_id=task_id,
        membership_id=recipient,
        created_by_membership_id=ctx.membership_id,
        kind=kind,
        text=text,
        recurrence_rule=rule,
        remind_at=remind_at,
    )
    session.add(reminder)
    await session.flush()
    await schedule(session, ctx, reminder)
    await record(
        session,
        ctx,
        "reminder.created",
        resource_type="reminder",
        resource_id=reminder.id,
        metadata={
            "kind": kind,
            "repeat": repeat,
            "for_someone_else": recipient != ctx.membership_id,
        },
    )
    return reminder


async def list_reminders(session: AsyncSession, ctx: TenantContext) -> list[ReminderView]:
    """Scheduled reminders set by or for the caller, soonest first."""
    rows = (
        await session.execute(
            select(Reminder)
            .where(
                Reminder.tenant_id == ctx.tenant_id,
                Reminder.status == "scheduled",
                or_(
                    Reminder.membership_id == ctx.membership_id,
                    Reminder.created_by_membership_id == ctx.membership_id,
                ),
            )
            .order_by(Reminder.remind_at)
            .limit(100)
        )
    ).scalars()
    names: dict[uuid.UUID, str] = {}
    views: list[ReminderView] = []
    for r in rows:
        for m in (r.membership_id, r.created_by_membership_id):
            if m not in names:
                names[m] = await _member(session, ctx, m) if m != ctx.membership_id else "you"
        views.append(ReminderView(r, names[r.membership_id], names[r.created_by_membership_id]))
    return views


async def cancel_reminder(
    session: AsyncSession, ctx: TenantContext, reminder_id: uuid.UUID
) -> Reminder:
    reminder = (
        await session.execute(
            select(Reminder).where(
                Reminder.id == reminder_id,
                Reminder.status == "scheduled",
                or_(
                    Reminder.membership_id == ctx.membership_id,
                    Reminder.created_by_membership_id == ctx.membership_id,
                ),
            )
        )
    ).scalar_one_or_none()
    if reminder is None:
        raise NotFoundError
    reminder.status = "cancelled"  # its pending job sees this and does nothing
    await record(
        session, ctx, "reminder.cancelled", resource_type="reminder", resource_id=reminder.id
    )
    return reminder


# --- Morning briefing ---------------------------------------------------------------


async def get_briefing(session: AsyncSession, ctx: TenantContext) -> Reminder | None:
    return (
        await session.execute(
            select(Reminder).where(
                Reminder.kind == "briefing",
                Reminder.status == "scheduled",
                Reminder.membership_id == ctx.membership_id,
            )
        )
    ).scalar_one_or_none()


async def set_briefing(
    session: AsyncSession, ctx: TenantContext, *, enabled: bool, at: time
) -> Reminder | None:
    existing = await get_briefing(session, ctx)
    if existing is not None:
        existing.status = "cancelled"
    if not enabled:
        return None
    tz = zone(await tenant_timezone(session, ctx))
    now = datetime.now(tz)
    first = datetime.combine(now.date(), at, tzinfo=tz)
    if first <= now:
        first += timedelta(days=1)
    return await create_reminder(
        session, ctx, text="Morning briefing", remind_at=first, repeat="daily", kind="briefing"
    )


# --- Delivery (the job) ---------------------------------------------------------------

# Builds the briefing's body for a member: (session, ctx, local day) -> text.
BriefingBuilder = Callable[[AsyncSession, TenantContext, date], Any]


async def _tasks_due(
    session: AsyncSession, ctx: TenantContext, day: date, tz_name: str
) -> list[str]:
    tz = zone(tz_name)
    start = datetime.combine(day, time(0), tzinfo=tz)
    rows = (
        await session.execute(
            select(Task.title, Task.due_at)
            .where(
                Task.tenant_id == ctx.tenant_id,
                or_(
                    Task.assignee_membership_id == ctx.membership_id,
                    Task.id.in_(
                        select(TaskAssignee.task_id).where(
                            TaskAssignee.membership_id == ctx.membership_id
                        )
                    ),
                ),
                Task.status.not_in(("completed", "cancelled", "archived")),
                Task.due_at >= start,
                Task.due_at < start + timedelta(days=1),
            )
            .order_by(Task.due_at)
            .limit(15)
        )
    ).all()
    return [f"- {due.astimezone(tz):%H:%M} {title}" if due else f"- {title}" for title, due in rows]


def reminder_handler(
    engine: AsyncEngine,
    settings: Settings,
    channels: Callable[[], Channels],
    calendar_today: Callable[[TenantContext, date], Any] | None = None,
) -> Any:
    """The job handler. `calendar_today(ctx, day)` returns today's events as text for the
    briefing (the calendar tool); None leaves the calendar out."""

    async def handle(session: AsyncSession, ctx: TenantContext, payload: dict[str, Any]) -> None:
        reminder = (
            await session.execute(
                select(Reminder).where(Reminder.id == uuid.UUID(str(payload["reminder_id"])))
            )
        ).scalar_one_or_none()
        # Cancelled, already handled, or rescheduled since this job was queued.
        if (
            reminder is None
            or reminder.status != "scheduled"
            or reminder.remind_at.isoformat() != payload.get("remind_at")
        ):
            return
        tz_name = await tenant_timezone(session, ctx)
        now = datetime.now(UTC)
        late = now - reminder.remind_at > MAX_LATENESS
        if not late:
            title, body, url = await _message(session, ctx, reminder, tz_name, calendar_today)
            result = await deliver(
                engine,
                settings,
                channels().for_tenant(ctx.tenant_id),  # the family's own WhatsApp number
                ctx,
                recipient_membership_id=reminder.membership_id,
                kind=reminder.kind,
                title=title,
                body=body,
                url=url,
            )
            reminder.sent_at = now
            reminder.last_delivery_status = result.status
        if reminder.recurrence_rule:
            following = next_occurrence(reminder.recurrence_rule, reminder.remind_at, tz_name)
            while following is not None and following <= now:
                following = next_occurrence(reminder.recurrence_rule, following, tz_name)
            if following is None:
                reminder.status = "sent"
                return
            reminder.remind_at = following
            await session.flush()
            await schedule(session, ctx, reminder)
        else:
            reminder.status = "missed" if late else "sent"

    return handle


async def _message(
    session: AsyncSession,
    ctx: TenantContext,
    reminder: Reminder,
    tz_name: str,
    calendar_today: Callable[[TenantContext, date], Any] | None,
) -> tuple[str, str, str]:
    if reminder.kind == "briefing":
        day = datetime.now(zone(tz_name)).date()
        parts: list[str] = []
        if calendar_today is not None:
            try:
                parts.append(await calendar_today(ctx, day))
            except Exception:  # a broken feed mustn't stop the briefing
                logger.warning("briefing_calendar_failed")
        tasks = await _tasks_due(session, ctx, day, tz_name)
        parts.append("Tasks due today:\n" + "\n".join(tasks) if tasks else "No tasks due today.")
        return f"Good morning! {day:%A %d %B}", "\n\n".join(parts), "/dashboard"
    if reminder.task_id is not None:
        task_title = (
            await session.execute(select(Task.title).where(Task.id == reminder.task_id))
        ).scalar_one_or_none()
        return "Reminder", f"Due soon: {task_title or reminder.text or 'a task'}", "/tasks"
    setter = ""
    if reminder.created_by_membership_id != reminder.membership_id:
        setter = f" (from {await _member(session, ctx, reminder.created_by_membership_id)})"
    return "Reminder", f"{reminder.text}{setter}", "/dashboard"


def describe(view: ReminderView, tz_name: str) -> str:
    r = view.reminder
    when = r.remind_at.astimezone(zone(tz_name))
    repeat = next((k for k, v in REPEATS.items() if v and v == r.recurrence_rule), None)
    who = "" if view.for_name == "you" else f" for {view.for_name}"
    by = "" if view.set_by_name == "you" else f" (set by {view.set_by_name})"
    again = f", repeats {repeat}" if repeat else ""
    return f"- {when:%a %d %b %H:%M}: {r.text or 'task reminder'}{who}{by}{again} (id: {r.id})"


def ensure_not_child_reminding_others(ctx: TenantContext, recipient: uuid.UUID | None) -> None:
    if ctx.is_child and recipient not in (None, ctx.membership_id):
        raise PermissionDeniedError("Children can only set reminders for themselves.")
