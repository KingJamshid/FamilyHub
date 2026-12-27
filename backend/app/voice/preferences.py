"""The family's spoken-reply voice and speed (Settings > Voice).

Kept in the tenant's settings; owners and admins (tenant.manage, never children) change
them, and the change is audited. Everyone in the family hears the same voice.
"""

from dataclasses import dataclass
from typing import cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import PermissionDeniedError
from app.audit.service import record
from app.database.entities import Tenant
from app.tenancy.catalogue import P
from app.tenancy.context import TenantContext
from app.tenancy.permissions import require
from app.voice import MAX_SPEED, MIN_SPEED

DEFAULT_SPEED = 1.0


@dataclass(frozen=True, slots=True)
class VoicePreferences:
    voice: str | None  # None: the server's default voice
    speed: float


async def _tenant(session: AsyncSession, ctx: TenantContext) -> Tenant:
    return (await session.execute(select(Tenant).where(Tenant.id == ctx.tenant_id))).scalar_one()


async def get_preferences(session: AsyncSession, ctx: TenantContext) -> VoicePreferences:
    raw: object = ((await _tenant(session, ctx)).settings or {}).get("voice")
    saved = cast(dict[str, object], raw) if isinstance(raw, dict) else {}
    voice = saved.get("voice")
    speed = saved.get("speed", DEFAULT_SPEED)
    if not isinstance(speed, int | float):
        speed = DEFAULT_SPEED
    return VoicePreferences(
        voice if isinstance(voice, str) else None, min(max(float(speed), MIN_SPEED), MAX_SPEED)
    )


async def set_preferences(
    session: AsyncSession, ctx: TenantContext, voice: str, speed: float
) -> VoicePreferences:
    if ctx.is_child:
        raise PermissionDeniedError
    require(ctx, P.TENANT_MANAGE)
    tenant = await _tenant(session, ctx)
    speed = round(min(max(speed, MIN_SPEED), MAX_SPEED), 2)
    tenant.settings = {**(tenant.settings or {}), "voice": {"voice": voice, "speed": speed}}
    await record(
        session,
        ctx,
        "voice.settings_changed",
        resource_type="tenant",
        resource_id=ctx.tenant_id,
        metadata={"voice": voice, "speed": speed},
    )
    await session.flush()
    return VoicePreferences(voice, speed)
