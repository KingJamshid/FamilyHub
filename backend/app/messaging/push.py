"""Web Push notifications from the installable web app (free; BUILD_SPEC §70.4).

The browser gives us an endpoint URL at its push service (Google, Mozilla, Apple). That
URL comes from the client, so it is held to the same public-address rule as web fetches
before Jarvis ever POSTs to it.
"""

import json
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError
from app.config.settings import Settings
from app.database.entities import PushSubscription
from app.tools.web import BlockedAddressError, check_url

# Returns the push service's HTTP status. Tests replace this.
PushSender = Callable[[dict[str, Any], str, Settings], Awaitable[int]]
sender_override: PushSender | None = None


class InvalidSubscriptionError(AppError):
    status_code = 422
    code = "INVALID_PUSH_SUBSCRIPTION"


def available(settings: Settings) -> bool:
    return bool(settings.vapid_private_key.get_secret_value() and settings.vapid_public_key)


async def _webpush(info: dict[str, Any], payload: str, settings: Settings) -> int:
    # Untyped library, imported only when sending.
    from pywebpush import WebPushException, webpush_async  # pyright: ignore[reportMissingTypeStubs]

    try:
        response = await webpush_async(
            info,
            data=payload,
            vapid_private_key=settings.vapid_private_key.get_secret_value(),
            vapid_claims={"sub": settings.vapid_subject},
            ttl=12 * 3600,
            timeout=10,
        )
    except WebPushException as exc:
        return int(exc.status_code or 0)  # pyright: ignore[reportUnknownArgumentType, reportUnknownMemberType]
    return 201 if isinstance(response, str) else response.status


async def save(
    session: AsyncSession,
    user_id: uuid.UUID,
    *,
    endpoint: str,
    p256dh: str,
    auth: str,
    device_label: str | None,
) -> PushSubscription:
    if urlsplit(endpoint).scheme != "https":
        raise InvalidSubscriptionError("Push endpoints must use https.")
    try:
        await check_url(endpoint)
    except BlockedAddressError as exc:
        raise InvalidSubscriptionError("That push endpoint isn't allowed.") from exc
    existing = (
        await session.execute(select(PushSubscription).where(PushSubscription.endpoint == endpoint))
    ).scalar_one_or_none()
    if existing is not None:  # the same browser subscribing again: refresh its keys
        existing.p256dh, existing.auth, existing.failures = p256dh, auth, 0
        existing.device_label = device_label or existing.device_label
        return existing
    subscription = PushSubscription(
        user_id=user_id, endpoint=endpoint, p256dh=p256dh, auth=auth, device_label=device_label
    )
    session.add(subscription)
    try:
        async with session.begin_nested():
            await session.flush()
    except IntegrityError as exc:
        # The endpoint belongs to another account on this browser (invisible under RLS).
        raise InvalidSubscriptionError(
            "This browser already gets notifications for another Jarvis account."
        ) from exc
    return subscription


async def remove(session: AsyncSession, user_id: uuid.UUID, subscription_id: uuid.UUID) -> bool:
    result = await session.execute(
        delete(PushSubscription).where(
            PushSubscription.id == subscription_id, PushSubscription.user_id == user_id
        )
    )
    return bool(getattr(result, "rowcount", 0))


async def send_to_user(
    session: AsyncSession,
    settings: Settings,
    user_id: uuid.UUID,
    *,
    title: str,
    body: str,
    url: str,
) -> int:
    """Notify every browser the user enabled. Caller has set the RLS user. Returns how
    many accepted it; endpoints the push service says are gone are removed."""
    payload = json.dumps({"title": title, "body": body, "url": url})
    send = sender_override or _webpush
    subscriptions = (
        await session.execute(select(PushSubscription).where(PushSubscription.user_id == user_id))
    ).scalars()
    delivered = 0
    for sub in list(subscriptions):
        info = {"endpoint": sub.endpoint, "keys": {"p256dh": sub.p256dh, "auth": sub.auth}}
        status = await send(info, payload, settings)
        if 200 <= status < 300:
            delivered += 1
            sub.last_success_at = datetime.now(UTC)
            sub.failures = 0
        elif status in (404, 410):
            await session.delete(sub)
        else:
            sub.failures += 1
    return delivered
