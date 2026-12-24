"""Proactive messages: pick the first *free* channel for the recipient (BUILD_SPEC §70.4).

Order: the recipient's preference (users.settings["delivery_order"]), by default
WhatsApp, then web push, then email. A channel is skipped when the person hasn't
linked it, it isn't set up, or it would cost money. Every attempt is written to
`deliveries`, the usage record, with its cost (zero unless paid messages are allowed).

The recipient must be an active member of the sender's tenant. Their own channels
(phone links, browsers) are read under *their* user identity, which is the only way
RLS lets anyone see them.
"""

import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import cast

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from app.api.errors import NotFoundError
from app.audit.service import record
from app.config.settings import Settings
from app.database.entities import Delivery, TenantMembership, User
from app.database.session import set_rls_context, transaction
from app.messaging import email, push
from app.messaging.base import MessagingChannel, PaidMessageBlockedError, send
from app.messaging.identities import recipient_identity
from app.tenancy.context import TenantContext
from app.tenancy.transactions import tenant_transaction

logger = structlog.get_logger(__name__)

DEFAULT_ORDER = ("whatsapp", "push", "email")


@dataclass(slots=True)
class DeliveryResult:
    delivery_id: uuid.UUID
    status: str  # sent | failed | no_free_channel
    channel: str | None
    attempts: list[str] = field(default_factory=list[str])


def _order(user_settings: dict[str, object]) -> list[str]:
    preferred = user_settings.get("delivery_order")
    items = cast(list[object], preferred) if isinstance(preferred, list) else []
    chosen = [c for c in items if isinstance(c, str) and c in DEFAULT_ORDER]
    return chosen + [c for c in DEFAULT_ORDER if c not in chosen]


async def deliver(
    engine: AsyncEngine,
    settings: Settings,
    channels: Mapping[str, MessagingChannel],
    sender: TenantContext,
    *,
    recipient_membership_id: uuid.UUID,
    kind: str,
    title: str,
    body: str,
    url: str = "/dashboard",
) -> DeliveryResult:
    async with tenant_transaction(engine, sender) as session:
        recipient_user_id = (
            await session.execute(
                select(TenantMembership.user_id).where(
                    TenantMembership.id == recipient_membership_id,
                    TenantMembership.tenant_id == sender.tenant_id,
                    TenantMembership.status == "active",
                )
            )
        ).scalar_one_or_none()
    if recipient_user_id is None:
        raise NotFoundError

    attempts: list[str] = []
    chosen: str | None = None
    failed = False
    paid = False
    cost = Decimal("0")
    async with transaction(engine) as session:
        await set_rls_context(session, user_id=recipient_user_id)
        user = (
            await session.execute(select(User).where(User.id == recipient_user_id))
        ).scalar_one()
        for name in _order(user.settings or {}):
            if name == "push":
                if not push.available(settings):
                    attempts.append("push: not set up")
                    continue
                count = await push.send_to_user(
                    session, settings, recipient_user_id, title=title, body=body, url=url
                )
                if count:
                    chosen = name
                    break
                attempts.append("push: no devices with notifications on")
            elif name == "email":
                if not email.available(settings):
                    attempts.append("email: not set up")
                    continue
                if not user.email:
                    attempts.append("email: no address")
                    continue
                try:
                    await email.send_email(settings, user.email, title, body)
                except Exception as exc:  # SMTP errors vary widely; never fail the caller
                    logger.warning("email_delivery_failed", error=type(exc).__name__)
                    attempts.append("email: sending failed")
                    failed = True
                    continue
                chosen = name
                break
            else:
                channel = channels.get(name)
                identity = await recipient_identity(session, recipient_user_id, name)
                if channel is None:
                    attempts.append(f"{name}: not running")
                    continue
                if identity is None or identity.address is None:
                    attempts.append(f"{name}: not linked")
                    continue
                try:
                    sent = await send(
                        channel,
                        settings,
                        identity.address,
                        f"{title}\n{body}",
                        last_inbound_at=identity.last_inbound_at,
                    )
                except PaidMessageBlockedError as exc:
                    attempts.append(str(exc))
                    continue
                if not sent.result.ok:
                    attempts.append(f"{name}: {sent.result.error or 'failed'}")
                    failed = True
                    continue
                chosen, paid, cost = name, sent.paid, sent.cost_estimate
                break

    status = "sent" if chosen else ("failed" if failed else "no_free_channel")
    async with tenant_transaction(engine, sender) as session:
        delivery = Delivery(
            tenant_id=sender.tenant_id,
            membership_id=sender.membership_id,
            recipient_membership_id=recipient_membership_id,
            kind=kind,
            channel=chosen,
            status=status,
            attempts=attempts,
            paid=paid,
            cost_estimate=cost,
        )
        session.add(delivery)
        await session.flush()
        await record(
            session,
            sender,
            f"delivery.{status}",
            resource_type="delivery",
            resource_id=delivery.id,
            metadata={"kind": kind, "channel": chosen, "paid": paid},
        )
    return DeliveryResult(delivery.id, status, chosen, attempts)
