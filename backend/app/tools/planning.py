"""Week-planning tools: the weekly planning chat and changes during the week.

"Let's plan the week" starts with plan_week (the calendar by person, lifts, dinners and
what looks unplanned); the model then asks about the gaps and records the answers.
Everyone can see the week; parents change it. Lifts and dinners stay in Jarvis (they're
never written to the calendar), so these are low risk and need no confirmation.
"""

from collections.abc import Awaitable, Callable
from datetime import date, datetime
from typing import Literal

from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError
from app.planning import service as planning
from app.planning import share
from app.tenancy.catalogue import P
from app.tenancy.transactions import tenant_transaction
from app.tools.base import Risk, ToolArgs, ToolContext, ToolDefinition, ToolResult

DAY = "The day: a date (2027-01-05) or a weekday name in the week being planned"


async def _today(tool_ctx: ToolContext) -> date:
    async with tenant_transaction(tool_ctx.engine, tool_ctx.ctx) as session:
        tz = await planning.family_timezone(session, tool_ctx.ctx)
    return datetime.now(tz).date()


class WeekArgs(ToolArgs):
    week_of: date | None = Field(
        default=None,
        description="Any day in the week (default: this week, or next week at the weekend)",
    )


async def week(tool_ctx: ToolContext, args: WeekArgs) -> ToolResult:
    start = args.week_of or planning.week_to_plan(await _today(tool_ctx))
    view = await planning.week_view(tool_ctx, start)
    return ToolResult(True, planning.describe(view))


PLAN_WEEK = ToolDefinition(
    name="plan.week",
    version=1,
    description=(
        "The family's week: everyone's calendar events by person and day, planned lifts"
        " (drop-offs and pick-ups), dinners, notes, and events that look like they still"
        " need a lift. Use it first when someone wants to plan the week ('let's plan the"
        " week'), then ask about the gaps a few at a time: who's doing each drop-off or"
        " pick-up that's needed, and what's for dinner each night and who's cooking."
        " Record answers with plan_lift and plan_dinner. Also for questions like 'who's"
        " picking Lila up on Thursday?'."
    ),
    input_model=WeekArgs,
    handler=week,
    permissions=(P.CALENDAR_READ,),
    risk=Risk.LOW,
    autonomous=True,
    data_scopes=("calendar", "planning"),
    summarise=lambda a: f"Week of {a.week_of:%d %b}" if a.week_of else "This week's plan",
)


async def _change(
    tool_ctx: ToolContext, done: str, change: Callable[[AsyncSession], Awaitable[object]]
) -> ToolResult:
    try:
        async with tenant_transaction(tool_ctx.engine, tool_ctx.ctx) as session:
            await change(session)
    except AppError as exc:
        return ToolResult.error(exc.code, exc.message)
    return ToolResult(True, done)


class LiftItem(ToolArgs):
    day: str = Field(min_length=3, max_length=20, description=DAY)
    kind: Literal["drop-off", "pick-up"]
    person: str = Field(min_length=1, max_length=60, description="Who's being taken, e.g. Lila")
    driver: str = Field(
        min_length=1, max_length=60, description="Who's taking them, e.g. James or Grandma"
    )
    time: str = Field(default="", max_length=8, description="HH:MM, if known")
    place: str = Field(default="", max_length=120)
    note: str = Field(default="", max_length=200)


class LiftArgs(ToolArgs):
    lifts: list[LiftItem] = Field(min_length=1, max_length=14)


async def lift(tool_ctx: ToolContext, args: LiftArgs) -> ToolResult:
    today = await _today(tool_ctx)
    entries: list[planning.Lift] = []
    try:
        for item in args.lifts:
            entries.append(
                planning.Lift(
                    day=planning.parse_day(item.day, None, today),
                    kind=item.kind,
                    person=item.person.strip(),
                    driver=item.driver.strip(),
                    time=planning.clean_time(item.time),
                    place=item.place.strip(),
                    note=item.note.strip(),
                )
            )
    except (AppError, ValueError) as exc:
        return ToolResult.error("PLAN_ERROR", getattr(exc, "message", str(exc)))

    async def save(session: AsyncSession) -> None:
        for entry in entries:
            await planning.set_lift(session, tool_ctx.ctx, entry)

    done = [
        f"Planned: {e.driver} does the {e.kind} for {e.person} on {e.day:%a %d %b}"
        + (f" at {e.time}." if e.time else ".")
        for e in entries
    ]
    return await _change(tool_ctx, "\n".join(done), save)


PLAN_LIFT = ToolDefinition(
    name="plan.lift",
    version=2,
    description=(
        "Record who's doing drop-offs or pick-ups: one or several at once (each replaces any"
        " already planned for that person, day and kind). Kept in the week plan only, not"
        " the calendar."
    ),
    input_model=LiftArgs,
    handler=lift,
    permissions=(P.TASKS_FAMILY_WRITE,),
    risk=Risk.LOW,
    data_scopes=("planning",),
    summarise=lambda a: "; ".join(
        f"{x.driver}: {x.kind} for {x.person} ({x.day})" for x in a.lifts
    ),
)


class RemoveLiftArgs(ToolArgs):
    day: str = Field(min_length=3, max_length=20, description=DAY)
    kind: Literal["drop-off", "pick-up"]
    person: str = Field(min_length=1, max_length=60)


async def remove_lift(tool_ctx: ToolContext, args: RemoveLiftArgs) -> ToolResult:
    try:
        day = planning.parse_day(args.day, None, await _today(tool_ctx))
    except AppError as exc:
        return ToolResult.error(exc.code, exc.message)
    return await _change(
        tool_ctx,
        f"Removed the {args.kind} for {args.person} on {day:%a %d %b}.",
        lambda session: planning.remove_lift(session, tool_ctx.ctx, day, args.kind, args.person),
    )


PLAN_REMOVE_LIFT = ToolDefinition(
    name="plan.remove_lift",
    version=1,
    description="Remove a planned drop-off or pick-up (e.g. it's no longer needed).",
    input_model=RemoveLiftArgs,
    handler=remove_lift,
    permissions=(P.TASKS_FAMILY_WRITE,),
    risk=Risk.LOW,
    data_scopes=("planning",),
    summarise=lambda a: f"No {a.kind} for {a.person} ({a.day})",
)


class DinnerItem(ToolArgs):
    day: str = Field(min_length=3, max_length=20, description=DAY)
    dinner: str = Field(
        default="", max_length=120, description="What's for dinner; empty to clear the night"
    )
    cook: str = Field(default="", max_length=60, description="Who's cooking, if said")
    note: str = Field(default="", max_length=200)


class DinnerArgs(ToolArgs):
    nights: list[DinnerItem] = Field(min_length=1, max_length=14)


async def dinner(tool_ctx: ToolContext, args: DinnerArgs) -> ToolResult:
    today = await _today(tool_ctx)
    try:
        nights = [
            (
                planning.parse_day(n.day, None, today),
                n.dinner.strip(),
                n.cook.strip(),
                n.note.strip(),
            )
            for n in args.nights
        ]
    except AppError as exc:
        return ToolResult.error(exc.code, exc.message)

    async def save(session: AsyncSession) -> None:
        for day, food, cook, note in nights:
            if food:
                meal = planning.Meal(day=day, dinner=food, cook=cook, note=note)
                await planning.set_meal(session, tool_ctx.ctx, meal)
            else:
                await planning.clear_meal(session, tool_ctx.ctx, day)

    done = [
        f"Dinner on {day:%a %d %b}: {food}" + (f" ({cook} cooking)." if cook else ".")
        if food
        else f"Cleared dinner on {day:%a %d %b}."
        for day, food, cook, _note in nights
    ]
    return await _change(tool_ctx, "\n".join(done), save)


PLAN_DINNER = ToolDefinition(
    name="plan.dinner",
    version=2,
    description=(
        "Set what's for dinner and who's cooking, for one night or the whole week in one"
        " call (an empty dinner clears that night)."
    ),
    input_model=DinnerArgs,
    handler=dinner,
    permissions=(P.TASKS_FAMILY_WRITE,),
    risk=Risk.LOW,
    data_scopes=("planning",),
    summarise=lambda a: "; ".join(f"{n.day}: {n.dinner or '(none)'}" for n in a.nights),
)


class NotesArgs(ToolArgs):
    week_of: date | None = Field(default=None, description="Any day in the week")
    notes: str = Field(max_length=1000, description="The week's notes (replaces them)")


async def notes(tool_ctx: ToolContext, args: NotesArgs) -> ToolResult:
    start = args.week_of or planning.week_to_plan(await _today(tool_ctx))
    return await _change(
        tool_ctx,
        "Saved the week's notes.",
        lambda session: planning.set_notes(session, tool_ctx.ctx, start, args.notes),
    )


PLAN_NOTES = ToolDefinition(
    name="plan.notes",
    version=1,
    description=(
        "Set the week's notes (things everyone should know: 'Grandma here Wed', 'bins"
        " Thursday'). Replaces the notes, so include the existing ones you want to keep."
    ),
    input_model=NotesArgs,
    handler=notes,
    permissions=(P.TASKS_FAMILY_WRITE,),
    risk=Risk.LOW,
    data_scopes=("planning",),
    summarise=lambda _a: "Week notes",
)


class ShareArgs(ToolArgs):
    week_of: date | None = Field(default=None, description="Any day in the week")


async def share_week(tool_ctx: ToolContext, args: ShareArgs) -> ToolResult:
    start = args.week_of or planning.week_to_plan(await _today(tool_ctx))
    try:
        where = await share.share_week(
            tool_ctx.engine, tool_ctx.settings, tool_ctx.secrets, tool_ctx.ctx, start
        )
    except AppError as exc:
        return ToolResult.error(exc.code, exc.message)
    return ToolResult(True, f"Posted the week's picture to {where}.")


PLAN_SHARE = ToolDefinition(
    name="plan.share",
    version=1,
    description=(
        "Post the week's picture (who's where, lifts, dinners) to the family WhatsApp"
        " group. Offer it when the week is planned; the person confirms before it's sent."
    ),
    input_model=ShareArgs,
    handler=share_week,
    permissions=(P.TASKS_FAMILY_WRITE,),
    risk=Risk.MEDIUM,
    requires_confirmation=True,
    data_scopes=("planning", "messaging"),
    summarise=lambda a: (
        f"Post the week of {a.week_of:%d %b} to the family group"
        if a.week_of
        else "Post the week to the family group"
    ),
)
