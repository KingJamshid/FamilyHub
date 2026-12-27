"""The family's spoken-reply settings: which voice, how fast, and a preview."""

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.dependencies import CurrentTenant, DbSession
from app.api.errors import PermissionDeniedError
from app.api.schemas import RequestModel
from app.database.entities import Tenant
from app.models.services import AIServices
from app.tenancy.catalogue import P
from app.voice import MAX_SPEED, MIN_SPEED, Synthesizer, VoiceError, VoiceUnavailableError
from app.voice.preferences import get_preferences, set_preferences

router = APIRouter(tags=["voice"])


class VoiceChoice(BaseModel):
    id: str
    label: str


class VoiceSettings(BaseModel):
    available: bool  # spoken replies are set up on this Jarvis
    voices: list[VoiceChoice]
    voice: str | None
    speed: float
    min_speed: float = MIN_SPEED
    max_speed: float = MAX_SPEED
    can_change: bool


class SetVoiceSettings(RequestModel):
    voice: str = Field(min_length=1, max_length=80)
    speed: float = Field(ge=MIN_SPEED, le=MAX_SPEED)


class PreviewRequest(SetVoiceSettings):
    pass


def _synthesizer(request: Request) -> Synthesizer | None:
    ai: AIServices = request.app.state.ai
    return ai.voice.synthesizer


def _known(synthesizer: Synthesizer, voice: str) -> str:
    if voice not in {v.id for v in synthesizer.voices()}:
        raise VoiceError("That voice isn't installed on this Jarvis.")
    return voice


@router.get("/voice/settings")
async def get_voice_settings(
    request: Request, session: DbSession, ctx: CurrentTenant
) -> VoiceSettings:
    synthesizer = _synthesizer(request)
    voices = synthesizer.voices() if synthesizer else []
    prefs = await get_preferences(session, ctx)
    ids = [v.id for v in voices]
    return VoiceSettings(
        available=synthesizer is not None,
        voices=[VoiceChoice(id=v.id, label=v.label) for v in voices],
        voice=prefs.voice if prefs.voice in ids else (ids[0] if ids else None),
        speed=prefs.speed,
        can_change=ctx.has(P.TENANT_MANAGE) and not ctx.is_child,
    )


@router.put("/voice/settings")
async def put_voice_settings(
    body: SetVoiceSettings, request: Request, session: DbSession, ctx: CurrentTenant
) -> VoiceSettings:
    synthesizer = _synthesizer(request)
    if synthesizer is None:
        raise VoiceUnavailableError
    await set_preferences(session, ctx, _known(synthesizer, body.voice), body.speed)
    return await get_voice_settings(request, session, ctx)


@router.post("/voice/preview")
async def preview_voice(
    body: PreviewRequest, request: Request, session: DbSession, ctx: CurrentTenant
) -> Response:
    """A short sample in a voice and speed, before choosing it (owners and admins)."""
    if ctx.is_child or not ctx.has(P.TENANT_MANAGE):
        raise PermissionDeniedError
    synthesizer = _synthesizer(request)
    if synthesizer is None:
        raise VoiceUnavailableError
    name = (
        await session.execute(select(Tenant.assistant_name).where(Tenant.id == ctx.tenant_id))
    ).scalar_one()
    sample = (
        f"Hello, I'm {name}. Your next pick-up is **tomorrow at 18:00**, and the"
        " bins go out on Monday morning."
    )
    audio = await synthesizer.speak(sample, voice=_known(synthesizer, body.voice), speed=body.speed)
    return Response(audio, media_type="audio/wav", headers={"Cache-Control": "no-store"})
