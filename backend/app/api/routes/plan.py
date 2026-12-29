"""The family's week plan: the "This week" page and its picture (app/planning)."""

from datetime import date, datetime

from fastapi import APIRouter, Request
from fastapi.responses import Response
from pydantic import BaseModel

from app.api.dependencies import CurrentTenant, DbSession, EngineDep, SettingsDep
from app.api.schemas import RequestModel
from app.models.services import AIServices
from app.planning import image, share
from app.planning import service as planning
from app.tenancy.catalogue import P
from app.tenancy.permissions import require
from app.tenancy.transactions import tenant_transaction
from app.tools.base import ToolContext

router = APIRouter(tags=["plan"])


class EventOut(BaseModel):
    title: str
    start: datetime
    end: datetime
    all_day: bool
    location: str


class CellOut(BaseModel):
    person: str
    day: date
    events: list[EventOut]


class LiftOut(BaseModel):
    day: date
    kind: str
    person: str
    driver: str
    time: str
    place: str
    note: str


class MealOut(BaseModel):
    day: date
    dinner: str
    cook: str
    note: str


class WeekOut(BaseModel):
    week_start: date
    days: list[date]
    people: list[str]
    cells: list[CellOut]
    lifts: list[LiftOut]
    meals: list[MealOut]
    notes: str
    calendar_connected: bool
    problems: list[str]
    can_change: bool
    # The family WhatsApp group the picture would go to, once Jarvis knows it.
    family_group: str | None


class ShareRequest(RequestModel):
    week_of: date | None = None


class ShareOut(BaseModel):
    posted_to: str


def _ai(request: Request) -> AIServices:
    return request.app.state.ai


async def _view(
    request: Request,
    engine: EngineDep,
    settings: SettingsDep,
    ctx: CurrentTenant,
    week_of: date | None,
) -> planning.WeekView:
    require(ctx, P.CALENDAR_READ)
    tool_ctx = ToolContext(engine, ctx, settings, _ai(request).secrets)
    if week_of is None:
        async with tenant_transaction(engine, ctx) as session:
            tz = await planning.family_timezone(session, ctx)
        week_of = planning.week_to_plan(datetime.now(tz).date())
    return await planning.week_view(tool_ctx, week_of)


@router.get("/plan/week")
async def week(
    request: Request,
    engine: EngineDep,
    settings: SettingsDep,
    session: DbSession,
    ctx: CurrentTenant,
    week_of: date | None = None,
) -> WeekOut:
    """Everyone in the family sees the week; parents change it (in chat)."""
    view = await _view(request, engine, settings, ctx, week_of)
    group = await share.family_group(session, ctx)
    return week_out(view, group[1] or "Family group" if group else None)


def week_out(view: planning.WeekView, family_group: str | None) -> WeekOut:
    """The week as the "This week" page (and a wall screen) shows it."""
    plan = view.plan
    return WeekOut(
        week_start=plan.week_start,
        days=view.days,
        people=view.people,
        cells=[
            CellOut(
                person=person,
                day=day,
                events=[
                    EventOut(
                        title=e.title,
                        start=e.start,
                        end=e.end,
                        all_day=e.all_day,
                        location=e.location,
                    )
                    for e in events
                ],
            )
            for (person, day), events in view.events.items()
        ],
        lifts=[LiftOut(**lift.model_dump()) for lift in plan.lifts],
        meals=[MealOut(**m.model_dump()) for m in plan.meals],
        notes=plan.notes,
        calendar_connected=view.calendar_connected,
        problems=view.problems,
        can_change=view.can_change,
        family_group=family_group,
    )


@router.get("/plan/week.png")
async def week_picture(
    request: Request,
    engine: EngineDep,
    settings: SettingsDep,
    ctx: CurrentTenant,
    week_of: date | None = None,
) -> Response:
    view = await _view(request, engine, settings, ctx, week_of)
    return Response(
        image.render(view), media_type="image/png", headers={"Cache-Control": "no-store"}
    )


@router.post("/plan/week/share")
async def share_week(
    body: ShareRequest,
    request: Request,
    engine: EngineDep,
    settings: SettingsDep,
    ctx: CurrentTenant,
) -> ShareOut:
    """Post the week's picture to the family WhatsApp group (parents)."""
    week_of = body.week_of
    if week_of is None:
        async with tenant_transaction(engine, ctx) as session:
            tz = await planning.family_timezone(session, ctx)
        week_of = planning.week_to_plan(datetime.now(tz).date())
    where = await share.share_week(engine, settings, _ai(request).secrets, ctx, week_of)
    return ShareOut(posted_to=where)
