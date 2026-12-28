"""Posting the week's picture to the family WhatsApp group.

Jarvis learns which group is the family's when someone linked to the family writes in a
group Jarvis is in (app/messaging/inbound.py); the latest one is kept in the tenant's
settings ("whatsapp_group"). Posting needs a parent, the family's own WhatsApp number
running, and that group. It's audited.
"""

from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.audit.service import record
from app.config.settings import Settings
from app.database.entities import Tenant
from app.integrations.secrets import SecretBox
from app.messaging.bridges import BridgeChannel, Channels
from app.planning import image
from app.planning import service as planning
from app.tenancy.context import TenantContext
from app.tenancy.transactions import tenant_transaction
from app.tools.base import ToolContext

# Set at startup (app/main.py): the families' WhatsApp channels.
channels_provider: Callable[[], Channels] | None = None


class ShareError(planning.PlanError):
    code = "SHARE_FAILED"
    message = "The week couldn't be posted to WhatsApp."


async def _tenant(session: AsyncSession, ctx: TenantContext) -> Tenant:
    return (await session.execute(select(Tenant).where(Tenant.id == ctx.tenant_id))).scalar_one()


async def remember_group(engine: AsyncEngine, ctx: TenantContext, group: str, name: str) -> None:
    """Note the group a family member just wrote in as the family's group."""
    async with tenant_transaction(engine, ctx) as session:
        tenant = await _tenant(session, ctx)
        saved = family_group_of(tenant)
        if saved is not None and saved == (group, name):
            return
        tenant.settings = {
            **(tenant.settings or {}),
            "whatsapp_group": {"id": group, "name": name, "seen_at": datetime.now(UTC).isoformat()},
        }


def family_group_of(tenant: Tenant) -> tuple[str, str] | None:
    raw: object = (tenant.settings or {}).get("whatsapp_group")
    saved = cast(dict[str, object], raw) if isinstance(raw, dict) else {}
    group, name = saved.get("id"), saved.get("name")
    if not isinstance(group, str) or not group:
        return None
    return group, name if isinstance(name, str) else ""


async def family_group(session: AsyncSession, ctx: TenantContext) -> tuple[str, str] | None:
    return family_group_of(await _tenant(session, ctx))


def caption(view: planning.WeekView) -> str:
    last = view.days[-1]
    start = view.plan.week_start
    lifts = len(view.plan.lifts)
    dinners = len(view.plan.meals)
    return (
        f"The week of {start.day} {start:%b} to {last.day} {last:%b}: "
        f"{lifts} lift{'s' if lifts != 1 else ''} and {dinners} dinner"
        f"{'s' if dinners != 1 else ''} planned."
    )


async def share_week(
    engine: AsyncEngine, settings: Settings, secrets: SecretBox, ctx: TenantContext, week: date
) -> str:
    """Draw the week and post it to the family group. Returns where it went."""
    if not planning.can_change(ctx):
        raise ShareError("Only parents can post the week to the family group.")
    async with tenant_transaction(engine, ctx) as session:
        group = await family_group(session, ctx)
    if group is None:
        raise ShareError(
            "Jarvis doesn't know your family WhatsApp group yet: add Jarvis's number to the"
            " group and send any message there, then try again."
        )
    channels = channels_provider() if channels_provider else None
    channel = channels.for_tenant(ctx.tenant_id).get("whatsapp") if channels else None
    sender = getattr(channel, "send_image_to_group", None)
    if channel is None or sender is None:
        raise ShareError("The family's WhatsApp number isn't running (see Settings > Connections).")
    view = await planning.week_view(ToolContext(engine, ctx, settings, secrets), week)
    png = image.render(view)
    result = await cast(BridgeChannel, channel).send_image_to_group(group[0], png, caption(view))
    if not result.ok:
        raise ShareError(f"WhatsApp didn't take it: {result.error or 'unknown error'}.")
    async with tenant_transaction(engine, ctx) as session:
        await record(
            session,
            ctx,
            "plan.shared",
            resource_type="tenant",
            resource_id=ctx.tenant_id,
            metadata={"week": view.plan.week_start.isoformat(), "group": group[1]},
        )
    return group[1] or "the family group"
