"""The family's week plan (the weekly planning chat and the "This week" page).

A week runs Monday to Sunday. Where everyone is comes from the family calendar; the plan
adds what the calendar doesn't hold:

* **lifts:** who's doing a drop-off or pick-up for whom, when and where;
* **dinners:** what's for dinner each night and who's cooking;
* **notes** for the week.

Lifts and dinners are kept only in Jarvis, never written to the calendar. People are
names as the family uses them ("Lila", "Grandma"), not only Jarvis members, since the
children and grandparents who appear in the calendar often aren't. Everyone in the
family reads the plan; parents change it.
"""

import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, tzinfo
from typing import Any, Literal, cast

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.calendar_context import calendar_names, people_in
from app.api.errors import AppError, PermissionDeniedError
from app.audit.service import record
from app.database.entities import Tenant, WeekPlan
from app.inbox.profile import get_profile
from app.inbox.service import first_names, is_parent
from app.integrations import ical
from app.tasks.recurrence import zone
from app.tenancy.context import TenantContext
from app.tenancy.transactions import tenant_transaction
from app.tools.base import ToolContext
from app.tools.calendar import gather_events

LiftKind = Literal["drop-off", "pick-up"]
EVERYONE = "Everyone"
MAX_LIFTS = 60
_HHMM = re.compile(r"^([01]?\d|2[0-3]):[0-5]\d$")


class PlanError(AppError):
    code = "PLAN_ERROR"
    message = "That couldn't be changed in the week plan."


class Lift(BaseModel):
    day: date
    kind: LiftKind
    person: str = Field(min_length=1, max_length=60)  # who's being taken
    driver: str = Field(min_length=1, max_length=60)  # who's taking them
    time: str = Field(default="", max_length=5)  # "HH:MM", or "" if not known
    place: str = Field(default="", max_length=120)
    note: str = Field(default="", max_length=200)


class Meal(BaseModel):
    day: date
    dinner: str = Field(min_length=1, max_length=120)
    cook: str = Field(default="", max_length=60)
    note: str = Field(default="", max_length=200)


@dataclass(frozen=True, slots=True)
class Plan:
    week_start: date
    lifts: list[Lift] = field(default_factory=list[Lift])
    meals: list[Meal] = field(default_factory=list[Meal])
    notes: str = ""


@dataclass(frozen=True, slots=True)
class DayEvent:
    title: str
    start: datetime
    end: datetime
    all_day: bool
    location: str
    calendar: str


@dataclass(frozen=True, slots=True)
class WeekView:
    plan: Plan
    days: list[date]
    people: list[str]
    # (person, day) -> that person's events that day; EVERYONE for unnamed ones.
    events: dict[tuple[str, date], list[DayEvent]]
    calendar_connected: bool
    problems: list[str]
    can_change: bool


def monday_of(day: date) -> date:
    return day - timedelta(days=day.weekday())


def week_to_plan(today: date) -> date:
    """The week a planning chat means: this week on a weekday, next week at the weekend
    (planning usually happens on Sunday for the week ahead)."""
    return monday_of(today + timedelta(days=2) if today.weekday() >= 5 else today)


def can_change(ctx: TenantContext) -> bool:
    return is_parent(ctx)


def _require_change(ctx: TenantContext) -> None:
    if not can_change(ctx):
        raise PermissionDeniedError("Only parents can change the week plan.")


def _key(text: str) -> str:
    return " ".join(text.casefold().split())


def clean_time(value: str) -> str:
    text = value.strip().replace(".", ":")
    if not text:
        return ""
    if re.fullmatch(r"\d{1,2}", text):
        text += ":00"
    if not _HHMM.match(text):
        raise PlanError(f"“{value}” isn't a time like 18:30.")
    hours, minutes = text.split(":")
    return f"{int(hours):02d}:{minutes}"


async def _row(session: AsyncSession, ctx: TenantContext, week_start: date) -> WeekPlan | None:
    return (
        await session.execute(
            select(WeekPlan).where(
                WeekPlan.tenant_id == ctx.tenant_id, WeekPlan.week_start == week_start
            )
        )
    ).scalar_one_or_none()


def _parse(row: WeekPlan | None, week_start: date) -> Plan:
    if row is None:
        return Plan(week_start)
    lifts: list[Lift] = []
    meals: list[Meal] = []
    for raw in cast(list[Any], row.lifts or []):
        try:
            lifts.append(Lift.model_validate(raw))
        except ValidationError:
            continue
    for raw in cast(list[Any], row.meals or []):
        try:
            meals.append(Meal.model_validate(raw))
        except ValidationError:
            continue
    lifts.sort(key=lambda lift: (lift.day, lift.time or "99", lift.kind))
    meals.sort(key=lambda m: m.day)
    return Plan(week_start, lifts, meals, row.notes)


async def load(session: AsyncSession, ctx: TenantContext, week_start: date) -> Plan:
    return _parse(await _row(session, ctx, monday_of(week_start)), monday_of(week_start))


async def _locked(session: AsyncSession, ctx: TenantContext, week: date) -> Plan:
    """The week's plan, locked until this transaction ends. Several changes at once (the
    model sets two dinners in one go) otherwise read the same plan and the last save
    would lose the others."""
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"week-plan:{ctx.tenant_id}:{week.isoformat()}"},
    )
    return await load(session, ctx, week)


async def _save(session: AsyncSession, ctx: TenantContext, plan: Plan, change: str) -> Plan:
    row = await _row(session, ctx, plan.week_start)
    if row is None:
        row = WeekPlan(tenant_id=ctx.tenant_id, week_start=plan.week_start)
        session.add(row)
    row.lifts = [lift.model_dump(mode="json") for lift in plan.lifts]
    row.meals = [m.model_dump(mode="json") for m in plan.meals]
    row.notes = plan.notes
    row.updated_by_membership_id = ctx.membership_id
    await record(
        session,
        ctx,
        "plan.changed",
        resource_type="week_plan",
        resource_id=row.id,
        metadata={"week": plan.week_start.isoformat(), "change": change},
    )
    await session.flush()
    return _parse(row, plan.week_start)


async def set_lift(session: AsyncSession, ctx: TenantContext, lift: Lift) -> Plan:
    """Add a lift, or replace the one for the same person, day and drop-off/pick-up."""
    _require_change(ctx)
    week = monday_of(lift.day)
    lift = lift.model_copy(update={"time": clean_time(lift.time)})
    plan = await _locked(session, ctx, week)
    same = (lift.day, lift.kind, _key(lift.person))
    lifts = [x for x in plan.lifts if (x.day, x.kind, _key(x.person)) != same] + [lift]
    if len(lifts) > MAX_LIFTS:
        raise PlanError("That's more lifts than one week can hold.")
    return await _save(
        session,
        ctx,
        Plan(week, lifts, plan.meals, plan.notes),
        f"{lift.kind} {lift.person} {lift.day}",
    )


async def remove_lift(
    session: AsyncSession, ctx: TenantContext, day: date, kind: LiftKind, person: str
) -> Plan:
    _require_change(ctx)
    week = monday_of(day)
    plan = await _locked(session, ctx, week)
    same = (day, kind, _key(person))
    lifts = [x for x in plan.lifts if (x.day, x.kind, _key(x.person)) != same]
    if len(lifts) == len(plan.lifts):
        raise PlanError(f"There's no {kind} for {person} on {day:%a %d %b}.")
    return await _save(
        session, ctx, Plan(week, lifts, plan.meals, plan.notes), f"removed {kind} {person}"
    )


async def set_meal(session: AsyncSession, ctx: TenantContext, meal: Meal) -> Plan:
    _require_change(ctx)
    week = monday_of(meal.day)
    plan = await _locked(session, ctx, week)
    meals = [m for m in plan.meals if m.day != meal.day] + [meal]
    return await _save(
        session, ctx, Plan(week, plan.lifts, meals, plan.notes), f"dinner {meal.day}"
    )


async def clear_meal(session: AsyncSession, ctx: TenantContext, day: date) -> Plan:
    _require_change(ctx)
    week = monday_of(day)
    plan = await _locked(session, ctx, week)
    meals = [m for m in plan.meals if m.day != day]
    return await _save(session, ctx, Plan(week, plan.lifts, meals, plan.notes), f"no dinner {day}")


async def set_notes(
    session: AsyncSession, ctx: TenantContext, week_start: date, notes: str
) -> Plan:
    _require_change(ctx)
    week = monday_of(week_start)
    plan = await _locked(session, ctx, week)
    return await _save(
        session, ctx, Plan(week, plan.lifts, plan.meals, notes.strip()[:1000]), "notes"
    )


# --- The week, with the calendar ---------------------------------------------------------


async def family_timezone(session: AsyncSession, ctx: TenantContext) -> tzinfo:
    name = (
        await session.execute(select(Tenant.timezone).where(Tenant.id == ctx.tenant_id))
    ).scalar_one()
    return zone(name)


def _words(text: str) -> set[str]:
    return {w.casefold() for w in re.findall(r"[A-Za-z][A-Za-z'-]*", text)}


def _owners(event: ical.CalendarEvent, people: list[str], known: set[str]) -> list[str]:
    """Whose event it is: the people named in its title, or the family member whose own
    calendar it's in ("Lila's calendar"; not "Tavakoli", the family's)."""
    title = _words(event.title)
    calendar = event.calendar.split(" ", 1)[0].casefold()
    named = [
        p
        for p in people
        if p.casefold() in title or (p.casefold() == calendar and p.casefold() in known)
    ]
    return named or [EVERYONE]


async def week_view(tool_ctx: ToolContext, week_start: date) -> WeekView:
    ctx = tool_ctx.ctx
    week = monday_of(week_start)
    async with tenant_transaction(tool_ctx.engine, ctx) as session:
        plan = await _locked(session, ctx, week)
        tz = await family_timezone(session, ctx)
        members = await first_names(session, ctx)
        described = [p.name for p in (await get_profile(session, ctx)).people]
    start = datetime.combine(week, time(0), tzinfo=tz)
    gathered = await gather_events(tool_ctx, start, start + timedelta(days=7), tz, limit=200)
    known = list(dict.fromkeys([*members, *described]))
    known_keys = {_key(n) for n in known}
    # Names in the calendar: this week's titles, plus what the cached calendar has seen
    # (a name that appears once this week was likely seen before). A calendar's own name
    # ("Tavakoli", "Smith school") isn't a person unless it's a known family member.
    calendars = {e.calendar.split(" ", 1)[0].casefold() for e in gathered.events}
    seen = {n.casefold() for n in people_in(gathered.events, known)}
    seen |= {n.casefold() for n in calendar_names(ctx, known)}
    found = sorted(n.capitalize() for n in seen if n not in known_keys and n not in calendars)
    people = list(dict.fromkeys([*known, *found]))
    # Lifts and dinners may name people the calendar doesn't (e.g. Grandma driving).
    for lift in plan.lifts:
        for name in (lift.person, lift.driver):
            if _key(name) not in map(_key, people):
                people.append(name)
    days = [week + timedelta(days=n) for n in range(7)]
    events: dict[tuple[str, date], list[DayEvent]] = {}
    for e in gathered.events:
        local_start, local_end = e.start.astimezone(tz), e.end.astimezone(tz)
        last = (local_end - timedelta(seconds=1)).date() if e.all_day else local_end.date()
        for day in days:
            if local_start.date() <= day <= max(last, local_start.date()):
                for owner in _owners(e, people, known_keys):
                    events.setdefault((owner, day), []).append(
                        DayEvent(e.title, local_start, local_end, e.all_day, e.location, e.calendar)
                    )
    async with tenant_transaction(tool_ctx.engine, ctx) as session:
        from app.files.cards import dates_between  # local: cards import the inbox

        for card in await dates_between(session, ctx, week, week + timedelta(days=7)):
            if card.end_date is None:
                continue
            at = datetime.combine(card.end_date, time(0), tzinfo=tz)
            events.setdefault((EVERYONE, card.end_date), []).append(
                DayEvent(
                    f"{card.title} {card.end_label}",
                    at,
                    at + timedelta(days=1),
                    True,
                    "",
                    "Documents",
                )
            )
    used = {p for p, _ in events} | {x.person for x in plan.lifts} | {x.driver for x in plan.lifts}
    people = [p for p in people if p in used or p in known]
    if any(p == EVERYONE for p, _ in events):
        people.append(EVERYONE)
    return WeekView(
        plan, days, people, events, gathered.connected, gathered.problems, can_change(ctx)
    )


def _when(e: DayEvent) -> str:
    if e.all_day:
        return "all day"
    return f"{e.start:%H:%M}-{e.end:%H:%M}"


def describe(view: WeekView) -> str:
    """The week for the model: each day's events by person, lifts, dinners, and what
    looks unplanned (an event away from home with no lift for that person that day)."""
    plan = view.plan
    lines = [f"Week of Monday {plan.week_start:%d %B %Y}."]
    if not view.calendar_connected:
        lines.append("(No family calendar is connected, so there are no events.)")
    lines += [f"(Couldn't read: {p})" for p in view.problems]
    gaps: list[str] = []
    for day in view.days:
        lines.append(f"\n{day:%A %d %b}:")
        for person in view.people:
            for e in view.events.get((person, day), []):
                where = f" @ {e.location}" if e.location else ""
                lines.append(f"- {person}: {e.title} ({_when(e)}){where}")
                lifts = [x for x in plan.lifts if x.day == day and _key(x.person) == _key(person)]
                if person != EVERYONE and e.location and not e.all_day and not lifts:
                    gaps.append(f"{day:%a %d %b} {person}: {e.title} {_when(e)}{where}")
        for x in plan.lifts:
            if x.day == day:
                at = f" at {x.time}" if x.time else ""
                place = f" ({x.place})" if x.place else ""
                note = f" - {x.note}" if x.note else ""
                lines.append(
                    f"- {x.kind.capitalize()}: {x.driver} takes {x.person}{at}{place}{note}"
                )
        meal = next((m for m in plan.meals if m.day == day), None)
        if meal:
            cook = f" ({meal.cook} cooking)" if meal.cook else ""
            note = f" - {meal.note}" if meal.note else ""
            lines.append(f"- Dinner: {meal.dinner}{cook}{note}")
        else:
            lines.append("- Dinner: not planned")
    if plan.notes:
        lines.append(f"\nNotes: {plan.notes}")
    if gaps:
        lines.append("\nNo lift planned yet (ask only about the ones that need one):")
        lines += [f"- {g}" for g in gaps]
    return "\n".join(lines)


def parse_day(value: str, week_start: date | None, today: date) -> date:
    """A day as the model gives it: an ISO date, or a weekday name in the planned week."""
    text = value.strip()
    try:
        return date.fromisoformat(text)
    except ValueError:
        pass
    names = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
    wanted = text.casefold()[:3]
    for n, name in enumerate(names):
        if name.startswith(wanted) and len(wanted) == 3:
            return (week_start or week_to_plan(today)) + timedelta(days=n)
    raise PlanError(f"“{value}” isn't a day (use e.g. 2027-01-05 or Tuesday).")
