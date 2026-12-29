"""Screens in the house (app/screens): adding one, and what a signed-in screen shows.

`/screens/pairings…` are used by a screen before it is signed in (the code it shows is
useless until a signed-in parent approves it). `/screen/…` are the only endpoints a
screen's key opens.
"""

import uuid
from datetime import date, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.api.dependencies import CurrentTenant, DbSession, EngineDep, SettingsDep
from app.api.errors import AuthenticationError, NotFoundError, RateLimitedError
from app.api.routes.plan import WeekOut, week_out
from app.api.schemas import RequestModel
from app.database.entities import ScreenPairing, TaskList, Tenant
from app.models.services import AIServices
from app.planning import service as planning
from app.screens import service as screens
from app.tasks import service as tasks
from app.tenancy.catalogue import P
from app.tenancy.permissions import require
from app.tools.base import ToolContext

router = APIRouter(tags=["screens"])

# Codes waiting for a parent at once, across every family (an unauthenticated write).
MAX_PENDING = 200


class PairingOut(BaseModel):
    code: str
    # The screen keeps this to collect its key; never shown.
    secret: str
    expires_at: datetime


class ClaimRequest(RequestModel):
    secret: str = Field(min_length=20, max_length=100)


class ClaimOut(BaseModel):
    status: Literal["waiting", "ready"]
    key: str | None = None
    name: str | None = None


class AddScreenRequest(RequestModel):
    code: str = Field(min_length=6, max_length=12)
    name: str = Field(min_length=1, max_length=60)


class ScreenOut(BaseModel):
    id: uuid.UUID
    name: str
    added_by: str
    created_at: datetime
    last_seen_at: datetime | None


class JobOut(BaseModel):
    id: uuid.UUID
    title: str
    done: bool
    people: list[str]
    due_at: datetime | None


class BoardOut(BaseModel):
    screen_name: str
    family_name: str
    timezone: str
    week: WeekOut
    next_week: WeekOut
    # The family's shared lists: open jobs, and those done today.
    jobs: list[JobOut]


@router.post("/screens/pairings", status_code=status.HTTP_201_CREATED)
async def start_pairing(session: DbSession, settings: SettingsDep) -> PairingOut:
    """A screen asks for a code to show (no one is signed in)."""
    pending = (
        await session.execute(
            select(func.count()).select_from(ScreenPairing).where(ScreenPairing.screen_id.is_(None))
        )
    ).scalar_one()
    if pending >= MAX_PENDING:
        raise RateLimitedError
    started = await screens.start_pairing(session, settings)
    return PairingOut(code=started.code, secret=started.secret, expires_at=started.expires_at)


@router.post("/screens/pairings/claim")
async def claim(body: ClaimRequest, session: DbSession, settings: SettingsDep) -> ClaimOut:
    """The screen, polling: its key once a parent has added it."""
    claimed = await screens.claim(session, settings, body.secret)
    if claimed is None:
        return ClaimOut(status="waiting")
    return ClaimOut(status="ready", key=claimed.key, name=claimed.screen_name)


@router.post("/screens", status_code=status.HTTP_201_CREATED)
async def add_screen(
    body: AddScreenRequest, session: DbSession, settings: SettingsDep, ctx: CurrentTenant
) -> ScreenOut:
    screen = await screens.approve(session, ctx, settings, code=body.code, name=body.name)
    [view] = [v for v in await screens.list_screens(session, ctx) if v.screen.id == screen.id]
    return _screen_out(view)


@router.get("/screens")
async def list_screens(session: DbSession, ctx: CurrentTenant) -> list[ScreenOut]:
    return [_screen_out(v) for v in await screens.list_screens(session, ctx)]


@router.delete("/screens/{screen_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_screen(screen_id: uuid.UUID, session: DbSession, ctx: CurrentTenant) -> Response:
    await screens.remove(session, ctx, screen_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _screen_out(view: screens.ScreenView) -> ScreenOut:
    s = view.screen
    return ScreenOut(
        id=s.id,
        name=s.name,
        added_by=view.added_by,
        created_at=s.created_at,
        last_seen_at=s.last_seen_at,
    )


# --- What a signed-in screen sees ----------------------------------------------------


async def current_screen(
    request: Request, session: DbSession, settings: SettingsDep
) -> screens.SignedInScreen:
    key = request.headers.get("x-screen-key", "").strip()
    if not key:
        raise AuthenticationError
    return await screens.authenticate(session, settings, key)


CurrentScreen = Annotated[screens.SignedInScreen, Depends(current_screen, scope="function")]


async def _family_lists(session: DbSession, signed_in: screens.SignedInScreen) -> list[uuid.UUID]:
    return list(
        (
            await session.execute(
                select(TaskList.id).where(
                    TaskList.tenant_id == signed_in.ctx.tenant_id,
                    TaskList.visibility == "family_shared",
                    TaskList.archived_at.is_(None),
                )
            )
        ).scalars()
    )


@router.get("/screen/board")
async def board(
    request: Request,
    engine: EngineDep,
    settings: SettingsDep,
    session: DbSession,
    signed_in: CurrentScreen,
) -> BoardOut:
    """Today and the week for the whole family, and the family's shared jobs."""
    ctx = signed_in.ctx
    require(ctx, P.CALENDAR_READ)
    ai: AIServices = request.app.state.ai
    tool_ctx = ToolContext(engine, ctx, settings, ai.secrets)
    tz = await planning.family_timezone(session, ctx)
    today = datetime.now(tz).date()
    monday = planning.monday_of(today)
    this_week = await planning.week_view(tool_ctx, monday)
    next_week = await planning.week_view(tool_ctx, monday + timedelta(days=7))
    family = (
        await session.execute(select(Tenant.name).where(Tenant.id == ctx.tenant_id))
    ).scalar_one()
    jobs: list[JobOut] = []
    for list_id in await _family_lists(session, signed_in):
        for view in await tasks.list_tasks(session, ctx, list_id=list_id, include_closed=True):
            t = view.task
            done = t.status in ("completed", "needs_review")
            finished: date | None = t.completed_at.astimezone(tz).date() if t.completed_at else None
            if t.status in ("cancelled", "archived") or (done and finished != today):
                continue
            jobs.append(
                JobOut(
                    id=t.id,
                    title=t.title,
                    done=done,
                    people=[name.split(" ")[0] for _, name in view.people],
                    due_at=t.due_at,
                )
            )
    return BoardOut(
        screen_name=signed_in.screen.name,
        family_name=family,
        timezone=str(tz),
        week=week_out(this_week, None),
        next_week=week_out(next_week, None),
        jobs=jobs,
    )


@router.post("/screen/jobs/{task_id}/done")
async def job_done(task_id: uuid.UUID, session: DbSession, signed_in: CurrentScreen) -> JobOut:
    """Tick off one of the family's shared jobs (only those: nothing private)."""
    ctx = signed_in.ctx
    family_lists = await _family_lists(session, signed_in)
    found = [
        v
        for v in await tasks.list_tasks(session, ctx, task_id=task_id)
        if v.task.task_list_id in family_lists
    ]
    if not found:
        raise NotFoundError
    task = await tasks.change_status(
        session, ctx, task_id, "completed", note=f"Ticked on the {signed_in.screen.name} screen"
    )
    return JobOut(
        id=task.id,
        title=task.title,
        done=True,
        people=[name.split(" ")[0] for _, name in found[0].people],
        due_at=task.due_at,
    )
