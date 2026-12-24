import uuid
from datetime import date, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request, status
from pydantic import BaseModel, Field

from app.api.dependencies import CurrentTenant, DbSession, EngineDep, SettingsDep
from app.api.schemas import RequestModel
from app.integrations import service as integrations
from app.integrations.service import ConnectionView
from app.models.services import AIServices
from app.tenancy.catalogue import P
from app.tenancy.permissions import require
from app.tools.base import ToolContext
from app.tools.calendar import ListEventsArgs, list_events

router = APIRouter(tags=["integrations"])


class ConnectionOut(BaseModel):
    """Never includes credentials or feed URLs."""

    id: uuid.UUID
    kind: str
    display_name: str
    scope: str
    status: str
    last_error: str | None
    last_synced_at: datetime | None
    details: dict[str, Any]
    can_manage: bool


class AddICalRequest(RequestModel):
    name: str = Field(min_length=1, max_length=120)
    url: str = Field(min_length=10, max_length=2000)
    scope: str = Field(default="personal", pattern=r"^(personal|family)$")


class CalendarOut(BaseModel):
    text: str


def _out(view: ConnectionView) -> ConnectionOut:
    c = view.connection
    return ConnectionOut(
        id=c.id,
        kind=c.kind,
        display_name=c.display_name,
        scope="family" if c.visibility == "family_shared" else "personal",
        status=c.status,
        last_error=c.last_error,
        last_synced_at=c.last_synced_at,
        details={k: v for k, v in c.config.items() if k in ("host", "account")},
        can_manage=view.can_manage,
    )


def _ai(request: Request) -> AIServices:
    return request.app.state.ai


@router.get("/integrations")
async def list_connections(session: DbSession, ctx: CurrentTenant) -> list[ConnectionOut]:
    return [_out(v) for v in await integrations.list_connections(session, ctx)]


@router.post("/integrations/ical", status_code=status.HTTP_201_CREATED)
async def add_ical(
    body: AddICalRequest, request: Request, session: DbSession, ctx: CurrentTenant
) -> ConnectionOut:
    connection = await integrations.add_ical(
        session, ctx, _ai(request).secrets, name=body.name, url=body.url, scope=body.scope
    )
    return _out(ConnectionView(connection, True))


@router.delete("/integrations/{connection_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_connection(
    connection_id: uuid.UUID, session: DbSession, ctx: CurrentTenant
) -> None:
    await integrations.remove(session, ctx, connection_id)


@router.get("/calendar/events", tags=["calendar"])
async def calendar_events(
    request: Request,
    engine: EngineDep,
    settings: SettingsDep,
    ctx: CurrentTenant,
    start: date | None = None,
    days: Annotated[int, Query(ge=1, le=31)] = 7,
) -> CalendarOut:
    """The same view of the calendar that Jarvis's calendar tool sees."""
    require(ctx, P.CALENDAR_READ)
    result = await list_events(
        ToolContext(engine, ctx, settings, _ai(request).secrets),
        ListEventsArgs(start_date=start, days=days),
    )
    return CalendarOut(text=result.content)
