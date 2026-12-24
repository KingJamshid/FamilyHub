"""Linking messaging apps, web push subscriptions and test notifications (ADR 0008).

Phone links and browser subscriptions belong to the signed-in *user* (RLS: own rows),
whichever tenant is active. Linking needs an active tenant: it becomes the channel
session's starting tenant.
"""

import uuid
from datetime import datetime
from urllib.parse import quote

from fastapi import APIRouter, Request, status
from pydantic import BaseModel, Field

from app.api.dependencies import CurrentTenant, DbSession, EngineDep, SettingsDep
from app.api.errors import NotFoundError
from app.api.schemas import RequestModel
from app.database.entities import ChannelIdentity
from app.messaging import email, identities, push
from app.messaging.base import MessagingChannel
from app.messaging.delivery import deliver

router = APIRouter(tags=["messaging"])


class WhatsAppConfig(BaseModel):
    mode: str
    number: str | None
    running: bool


class MessagingConfig(BaseModel):
    whatsapp: WhatsAppConfig
    push_public_key: str | None
    email: bool
    paid_messages_allowed: bool


class IdentityOut(BaseModel):
    id: uuid.UUID
    channel: str
    status: str
    address: str | None  # masked
    verified_at: datetime | None
    link_expires_at: datetime | None


class LinkStarted(BaseModel):
    identity: IdentityOut
    code: str
    message: str
    number: str | None
    link_url: str | None


class PushKeys(RequestModel):
    p256dh: str = Field(min_length=20, max_length=200)
    auth: str = Field(min_length=8, max_length=100)


class PushSubscribeRequest(RequestModel):
    endpoint: str = Field(min_length=10, max_length=2000)
    keys: PushKeys
    device_label: str | None = Field(default=None, max_length=120)


class PushSubscriptionOut(BaseModel):
    id: uuid.UUID


class TestDeliveryOut(BaseModel):
    status: str
    channel: str | None
    attempts: list[str]


def _channels(request: Request) -> dict[str, MessagingChannel]:
    return request.app.state.channels


def _out(identity: ChannelIdentity) -> IdentityOut:
    return IdentityOut(
        id=identity.id,
        channel=identity.channel,
        status=identity.status,
        address=identities.mask(identity.address),
        verified_at=identity.verified_at,
        link_expires_at=identity.link_expires_at,
    )


@router.get("/messaging/config")
async def config(request: Request, settings: SettingsDep, _ctx: CurrentTenant) -> MessagingConfig:
    return MessagingConfig(
        whatsapp=WhatsAppConfig(
            mode=settings.whatsapp_mode,
            number=settings.whatsapp_number or None,
            running="whatsapp" in _channels(request),
        ),
        push_public_key=settings.vapid_public_key if push.available(settings) else None,
        email=email.available(settings),
        paid_messages_allowed=settings.allow_paid_messages,
    )


@router.get("/channels")
async def list_channels(session: DbSession, ctx: CurrentTenant) -> list[IdentityOut]:
    return [_out(i) for i in await identities.list_identities(session, ctx.user_id)]


@router.post("/channels/whatsapp/link", status_code=status.HTTP_201_CREATED)
async def start_whatsapp_link(
    session: DbSession, settings: SettingsDep, ctx: CurrentTenant
) -> LinkStarted:
    identity, code = await identities.start_link(session, ctx, "whatsapp")
    message = f"LINK {code}"
    digits = "".join(c for c in settings.whatsapp_number if c.isdigit())
    return LinkStarted(
        identity=_out(identity),
        code=code,
        message=message,
        number=settings.whatsapp_number or None,
        link_url=f"https://wa.me/{digits}?text={quote(message)}" if digits else None,
    )


@router.post("/channels/{identity_id}/approve")
async def approve_channel(
    identity_id: uuid.UUID, session: DbSession, ctx: CurrentTenant
) -> IdentityOut:
    return _out(await identities.approve(session, ctx, identity_id))


@router.delete("/channels/{identity_id}", status_code=status.HTTP_204_NO_CONTENT)
async def unlink_channel(identity_id: uuid.UUID, session: DbSession, ctx: CurrentTenant) -> None:
    await identities.revoke(session, ctx, identity_id)


@router.post("/push/subscriptions", status_code=status.HTTP_201_CREATED)
async def subscribe_push(
    body: PushSubscribeRequest, session: DbSession, ctx: CurrentTenant
) -> PushSubscriptionOut:
    subscription = await push.save(
        session,
        ctx.user_id,
        endpoint=body.endpoint,
        p256dh=body.keys.p256dh,
        auth=body.keys.auth,
        device_label=body.device_label,
    )
    return PushSubscriptionOut(id=subscription.id)


@router.delete("/push/subscriptions/{subscription_id}", status_code=status.HTTP_204_NO_CONTENT)
async def unsubscribe_push(
    subscription_id: uuid.UUID, session: DbSession, ctx: CurrentTenant
) -> None:
    if not await push.remove(session, ctx.user_id, subscription_id):
        raise NotFoundError


@router.post("/notifications/test")
async def test_notification(
    request: Request, engine: EngineDep, settings: SettingsDep, ctx: CurrentTenant
) -> TestDeliveryOut:
    """Send yourself a test message on the first free channel, to check the setup."""
    result = await deliver(
        engine,
        settings,
        _channels(request),
        ctx,
        recipient_membership_id=ctx.membership_id,
        kind="test",
        title="Jarvis test",
        body="Notifications are working. This is how reminders will reach you.",
        url="/settings",
    )
    return TestDeliveryOut(status=result.status, channel=result.channel, attempts=result.attempts)
