"""The family's AI settings: its own cloud AI key (Claude or OpenAI), and when it may be
used (§18, Phase 5).

Only owners and admins (tenant.manage, never children) change anything here. The key is
never returned, only its last four characters.
"""

from typing import Literal

from fastapi import APIRouter, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.dependencies import CurrentTenant, DbSession, SettingsDep
from app.api.errors import PermissionDeniedError
from app.api.schemas import RequestModel
from app.audit.service import record
from app.conversations.service import cloud_policy
from app.database.entities import Tenant
from app.models import cloud
from app.models.services import AIServices
from app.tenancy.catalogue import P
from app.tenancy.permissions import require

router = APIRouter(tags=["ai"])

Policy = Literal["off", "general", "all"]


class ModelOption(BaseModel):
    id: str
    label: str


class ProviderOption(BaseModel):
    id: str
    label: str
    console: str
    models: list[ModelOption]


class AiSettings(BaseModel):
    # The operator's switch: whether this server allows cloud models at all.
    cloud_allowed: bool
    providers: list[ProviderOption]
    provider: str | None
    key_set: bool
    key_hint: str | None
    model: str | None
    cloud_ai: Policy
    can_change: bool


class SetAiSettings(RequestModel):
    cloud_ai: Policy


class SetAiKey(RequestModel):
    provider: Literal["anthropic", "openai"] = "anthropic"
    # Omit to keep the current key and only change the model (same provider only).
    api_key: str | None = Field(default=None, min_length=20, max_length=300)
    model: str | None = Field(default=None, max_length=60)  # default: the most capable


def _ai(request: Request) -> AIServices:
    return request.app.state.ai


def _require_manager(ctx: CurrentTenant) -> None:
    if ctx.is_child:
        raise PermissionDeniedError
    require(ctx, P.TENANT_MANAGE)


@router.get("/ai/settings")
async def get_ai_settings(
    settings: SettingsDep, session: DbSession, ctx: CurrentTenant
) -> AiSettings:
    key = await cloud.tenant_key(session, ctx)
    policy = await cloud_policy(session, ctx)
    return AiSettings(
        cloud_allowed=settings.allow_cloud_models,
        providers=[
            ProviderOption(
                id=name,
                label=info.label,
                console=info.console,
                models=[ModelOption(id=k, label=v) for k, v in info.models.items()],
            )
            for name, info in cloud.PROVIDERS.items()
        ],
        provider=key.provider if key else None,
        key_set=key is not None,
        key_hint=key.key_hint if key else None,
        model=key.model if key else None,
        cloud_ai=policy,  # pyright: ignore[reportArgumentType]
        can_change=ctx.has(P.TENANT_MANAGE) and not ctx.is_child,
    )


@router.put("/ai/settings")
async def set_ai_settings(
    body: SetAiSettings, settings: SettingsDep, session: DbSession, ctx: CurrentTenant
) -> AiSettings:
    """Only the family's owner or admins decide where the family's data may go."""
    _require_manager(ctx)
    if body.cloud_ai != "off" and (
        not settings.allow_cloud_models or await cloud.tenant_key(session, ctx) is None
    ):
        raise cloud.InvalidCloudKeyError("Add a cloud AI key first.")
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
    return await get_ai_settings(settings, session, ctx)


@router.put("/ai/key")
async def set_ai_key(
    body: SetAiKey,
    request: Request,
    settings: SettingsDep,
    session: DbSession,
    ctx: CurrentTenant,
) -> AiSettings:
    """Add or replace the family's key (checked with the provider first)."""
    ai = _ai(request)
    await cloud.save_key(
        session,
        ctx,
        settings,
        ai.secrets,
        ai.cloud,
        provider=body.provider,
        api_key=body.api_key,
        model=body.model or cloud.PROVIDERS[body.provider].default_model,
    )
    return await get_ai_settings(settings, session, ctx)


@router.delete("/ai/key", status_code=status.HTTP_204_NO_CONTENT)
async def remove_ai_key(session: DbSession, ctx: CurrentTenant) -> None:
    """Removes the key and switches cloud AI off for the family."""
    await cloud.remove_key(session, ctx)
