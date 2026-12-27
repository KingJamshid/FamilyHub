"""The family's Jarvis WhatsApp number (Connections page): set up, status, QR code."""

from dataclasses import asdict
from typing import cast

from fastapi import APIRouter, Request, status
from pydantic import BaseModel, Field

from app.api.dependencies import CurrentTenant, DbSession, EngineDep, SettingsDep
from app.api.schemas import RequestModel
from app.messaging import whatsapp_setup
from app.messaging.bridges import Bridges, Channels
from app.models.services import AIServices

router = APIRouter(tags=["whatsapp"])


class SetupOut(BaseModel):
    number: str | None
    enabled: bool
    state: str
    qr: str | None  # shown to owners and admins while waiting for the phone to scan it
    error: str | None
    can_change: bool


class SetupIn(RequestModel):
    number: str = Field(min_length=8, max_length=24)
    enabled: bool = True


def _bridges(request: Request) -> Bridges:
    bridges = cast(Channels, request.app.state.channels).bridges
    if bridges is None:  # pragma: no cover - the app's lifespan always sets it
        raise RuntimeError("WhatsApp bridges aren't running")
    return bridges


@router.get("/whatsapp/setup")
async def get_setup(request: Request, session: DbSession, ctx: CurrentTenant) -> SetupOut:
    return SetupOut(**asdict(await whatsapp_setup.view(session, ctx, _bridges(request))))


@router.put("/whatsapp/setup")
async def put_setup(
    body: SetupIn,
    request: Request,
    engine: EngineDep,
    settings: SettingsDep,
    session: DbSession,
    ctx: CurrentTenant,
) -> SetupOut:
    ai: AIServices = request.app.state.ai
    await whatsapp_setup.save(
        session,
        ctx,
        engine,
        settings,
        ai.secrets,
        _bridges(request),
        number=body.number,
        enabled=body.enabled,
    )
    return SetupOut(**asdict(await whatsapp_setup.view(session, ctx, _bridges(request))))


@router.post("/whatsapp/setup/relink")
async def relink(request: Request, session: DbSession, ctx: CurrentTenant) -> SetupOut:
    """Forget the linked phone and show a new QR code."""
    whatsapp_setup.relink(ctx, _bridges(request))
    return SetupOut(**asdict(await whatsapp_setup.view(session, ctx, _bridges(request))))


@router.delete("/whatsapp/setup", status_code=status.HTTP_204_NO_CONTENT)
async def remove(request: Request, session: DbSession, ctx: CurrentTenant) -> None:
    await whatsapp_setup.remove(session, ctx, _bridges(request))
