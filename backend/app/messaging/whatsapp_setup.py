"""Setting up a family's Jarvis WhatsApp number (Connections page; ADR 0008).

Owners and admins (admin.integrations, never children) enter the number, and Jarvis
starts the family's bridge and shows its QR code until the Jarvis phone has scanned it.
A number can belong to only one family on this Jarvis: two families on one number would
receive each other's messages.
"""

import re
import secrets
from dataclasses import dataclass

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.api.errors import AppError, PermissionDeniedError
from app.audit.service import record
from app.config.settings import Settings
from app.database.entities import WhatsAppBridge
from app.integrations.secrets import SecretBox
from app.messaging.bridges import BridgeRow, Bridges, list_rows
from app.tenancy.catalogue import P
from app.tenancy.context import TenantContext
from app.tenancy.permissions import require

NUMBER = re.compile(r"^\+[1-9]\d{7,14}$")


class WhatsAppSetupError(AppError):
    code = "WHATSAPP_SETUP"
    message = "That WhatsApp number couldn't be set up."


@dataclass(frozen=True, slots=True)
class SetupView:
    number: str | None
    enabled: bool
    state: str  # not_set_up | stopped | starting | waiting_for_scan | connected | ...
    qr: str | None
    error: str | None
    can_change: bool


def can_manage(ctx: TenantContext) -> bool:
    return ctx.has(P.ADMIN_INTEGRATIONS) and not ctx.is_child


def _require(ctx: TenantContext) -> None:
    if ctx.is_child:
        raise PermissionDeniedError
    require(ctx, P.ADMIN_INTEGRATIONS)


def normalise_number(raw: str) -> str:
    number = re.sub(r"[\s()-]", "", raw)
    if number.startswith("00"):
        number = "+" + number[2:]
    if not NUMBER.match(number):
        raise WhatsAppSetupError("Enter the number in international format, e.g. +44 7700 900123.")
    return number


async def _row(session: AsyncSession, ctx: TenantContext) -> WhatsAppBridge | None:
    return (
        await session.execute(
            select(WhatsAppBridge).where(WhatsAppBridge.tenant_id == ctx.tenant_id)
        )
    ).scalar_one_or_none()


async def view(session: AsyncSession, ctx: TenantContext, bridges: Bridges) -> SetupView:
    row = await _row(session, ctx)
    process = bridges.process(ctx.tenant_id)
    if row is None:
        return SetupView(None, False, "not_set_up", None, None, can_manage(ctx))
    state = process.state if process else "stopped"
    return SetupView(
        row.number,
        row.enabled,
        state,
        # The QR code links a phone to the family's number: owners and admins only.
        process.qr if process and can_manage(ctx) else None,
        process.error if process else None,
        can_manage(ctx),
    )


async def _free_port(engine: AsyncEngine, settings: Settings) -> int:
    used = {r.port for r in await list_rows(engine)}
    port = settings.whatsapp_base_port
    while port in used:
        port += 1
    return port


async def save(
    session: AsyncSession,
    ctx: TenantContext,
    engine: AsyncEngine,
    settings: Settings,
    box: SecretBox,
    bridges: Bridges,
    *,
    number: str,
    enabled: bool,
) -> None:
    _require(ctx)
    number = normalise_number(number)
    row = await _row(session, ctx)
    changed_number = row is not None and row.number != number
    try:
        async with session.begin_nested():
            if row is None:
                row = WhatsAppBridge(
                    tenant_id=ctx.tenant_id,
                    number=number,
                    enabled=enabled,
                    port=await _free_port(engine, settings),
                    secret_ciphertext=b"",
                    set_by_membership_id=ctx.membership_id,
                )
                session.add(row)
                await session.flush()  # the id the seal is bound to
                row.secret_ciphertext = box.seal(
                    ctx.tenant_id, row.id, {"secret": secrets.token_urlsafe(32)}
                )
            row.number, row.enabled = number, enabled
            row.set_by_membership_id = ctx.membership_id
            await session.flush()
    except IntegrityError as exc:
        raise WhatsAppSetupError(
            "That number is already used by another family on this Jarvis."
        ) from exc
    await record(
        session,
        ctx,
        "whatsapp.setup_changed",
        resource_type="whatsapp_bridge",
        resource_id=row.id,
        metadata={"enabled": enabled},
    )
    if changed_number:
        bridges.stop(ctx.tenant_id, forget=True)  # a different phone: link it afresh
    if enabled:
        bridges.run(
            BridgeRow(row.id, row.tenant_id, row.number, True, row.port, row.secret_ciphertext)
        )
    else:
        bridges.stop(ctx.tenant_id)


async def remove(session: AsyncSession, ctx: TenantContext, bridges: Bridges) -> None:
    _require(ctx)
    await session.execute(delete(WhatsAppBridge).where(WhatsAppBridge.tenant_id == ctx.tenant_id))
    bridges.stop(ctx.tenant_id, forget=True)
    await record(
        session, ctx, "whatsapp.removed", resource_type="tenant", resource_id=ctx.tenant_id
    )


def relink(ctx: TenantContext, bridges: Bridges) -> None:
    _require(ctx)
    bridges.relink(ctx.tenant_id)
