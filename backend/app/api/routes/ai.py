"""The family's AI settings: whether cloud AI may be used (BUILD_SPEC §18, Phase 5)."""

from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy import select

from app.api.dependencies import CurrentTenant, DbSession, SettingsDep
from app.api.errors import PermissionDeniedError
from app.api.schemas import RequestModel
from app.audit.service import record
from app.conversations.service import cloud_policy
from app.database.entities import Tenant
from app.models.services import AIServices
from app.tenancy.catalogue import P
from app.tenancy.permissions import require

router = APIRouter(tags=["ai"])

Policy = Literal["off", "general", "all"]


class AiSettings(BaseModel):
    # Whether this Jarvis has a cloud model at all (the operator's switch).
    cloud_available: bool
    cloud_model: str | None
    cloud_ai: Policy
    can_change: bool


class SetAiSettings(RequestModel):
    cloud_ai: Policy


def _ai(request: Request) -> AIServices:
    return request.app.state.ai


@router.get("/ai/settings")
async def get_ai_settings(
    request: Request, settings: SettingsDep, session: DbSession, ctx: CurrentTenant
) -> AiSettings:
    available = _ai(request).router.cloud_available
    policy = await cloud_policy(session, ctx)
    return AiSettings(
        cloud_available=available,
        cloud_model=settings.cloud_chat_model if available else None,
        cloud_ai=policy,  # pyright: ignore[reportArgumentType]
        can_change=ctx.has(P.TENANT_MANAGE) and not ctx.is_child,
    )


@router.put("/ai/settings")
async def set_ai_settings(
    body: SetAiSettings,
    request: Request,
    settings: SettingsDep,
    session: DbSession,
    ctx: CurrentTenant,
) -> AiSettings:
    """Only the family's owner or admins decide where the family's data may go."""
    if ctx.is_child:
        raise PermissionDeniedError
    require(ctx, P.TENANT_MANAGE)
    tenant = (await session.execute(select(Tenant).where(Tenant.id == ctx.tenant_id))).scalar_one()
    previous = (tenant.settings or {}).get("cloud_ai", "off")
    tenant.settings = {**(tenant.settings or {}), "cloud_ai": body.cloud_ai}
    await record(
        session,
        ctx,
        "ai.cloud_policy_changed",
        resource_type="tenant",
        resource_id=ctx.tenant_id,
        metadata={"from": previous, "to": body.cloud_ai},
    )
    await session.flush()
    return await get_ai_settings(request, settings, session, ctx)
