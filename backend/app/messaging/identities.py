"""Linking a phone number to a Jarvis user (BUILD_SPEC §70.5, ADR 0008).

Two steps, so that neither a guessed code nor a spoofed number is enough:

1. In the web app the member asks to link WhatsApp and gets a one-time code. They send
   "LINK <code>" to Jarvis's number from their phone. This proves they control the
   number, and because *they* message first, every reply Jarvis sends is free.
2. The web app then shows the number that sent the code, masked, and the member
   approves it. Only then is a channel session created.

Codes are 8 characters (about 40 bits), expire after 10 minutes, are stored hashed, and
failed attempts are throttled per sending number.

Each linked number gets its own `auth_session`, which holds the active tenant exactly
as a browser session does. Unlinking revokes that session; revoking the session (for
example from a device list) cuts the number off.
"""

import hashlib
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.api.errors import NotFoundError, PermissionDeniedError
from app.audit.service import record, record_event
from app.database.entities import AuthSession, ChannelIdentity, ChannelLinkAttempt, User
from app.database.session import set_rls_context, transaction
from app.tenancy.catalogue import P
from app.tenancy.context import TenantContext, UserContext, resolve_tenant_context
from app.tenancy.permissions import require

LINK_TTL = timedelta(minutes=10)
SESSION_TTL = timedelta(days=180)
MAX_FAILED_PER_HOUR = 5
CODE_LENGTH = 8
# No 0/O, 1/I/L: codes are typed on a phone.
CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
LINK_MESSAGE = re.compile(r"^\s*link\s+([a-z0-9]{8})\s*$", re.IGNORECASE)

CHANNEL_NAMES = {"whatsapp": "WhatsApp", "telegram": "Telegram"}


def _now() -> datetime:
    return datetime.now(UTC)


def normalise_address(channel: str, raw: str) -> str | None:
    """E.164 for phone-based channels (WhatsApp sends digits without the '+')."""
    if channel != "whatsapp":
        return raw.strip() or None
    digits = re.sub(r"[^\d]", "", raw.split("@", 1)[0])
    return f"+{digits}" if 8 <= len(digits) <= 15 else None


def mask(address: str | None) -> str | None:
    if not address:
        return None
    return f"{address[:3]} •••• {address[-4:]}" if len(address) > 7 else "••••"


def _code_hash(code: str) -> bytes:
    return hashlib.sha256(code.strip().upper().encode()).digest()


def _address_hash(channel: str, address: str) -> bytes:
    return hashlib.sha256(f"{channel}:{address}".encode()).digest()


def new_code() -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))


# --- Web app side (authenticated) ----------------------------------------------------


async def start_link(
    session: AsyncSession, ctx: TenantContext, channel: str
) -> tuple[ChannelIdentity, str]:
    if ctx.is_child:
        # §70.5: needs guardian policy and the platform's age rules; not offered yet.
        raise PermissionDeniedError("Children can't link a messaging app yet.")
    require(ctx, P.MESSAGING_READ)
    # Any earlier unfinished request for this channel stops working.
    await session.execute(
        update(ChannelIdentity)
        .where(
            ChannelIdentity.user_id == ctx.user_id,
            ChannelIdentity.channel == channel,
            ChannelIdentity.status.in_(("pending", "awaiting_approval")),
        )
        .values(status="revoked", revoked_at=func.now(), link_code_hash=None)
    )
    code = new_code()
    identity = ChannelIdentity(
        user_id=ctx.user_id,
        channel=channel,
        status="pending",
        link_code_hash=_code_hash(code),
        link_expires_at=_now() + LINK_TTL,
    )
    session.add(identity)
    await session.flush()
    await record(
        session,
        ctx,
        "channel.link_requested",
        resource_type="channel_identity",
        resource_id=identity.id,
        metadata={"channel": channel},
    )
    return identity, code


async def list_identities(session: AsyncSession, user_id: uuid.UUID) -> list[ChannelIdentity]:
    rows = await session.execute(
        select(ChannelIdentity)
        .where(ChannelIdentity.user_id == user_id, ChannelIdentity.status != "revoked")
        .order_by(ChannelIdentity.created_at)
    )
    return list(rows.scalars())


async def _owned(
    session: AsyncSession, user_id: uuid.UUID, identity_id: uuid.UUID
) -> ChannelIdentity:
    identity = (
        await session.execute(
            select(ChannelIdentity).where(
                ChannelIdentity.id == identity_id,
                ChannelIdentity.user_id == user_id,
                ChannelIdentity.status != "revoked",
            )
        )
    ).scalar_one_or_none()
    if identity is None:
        raise NotFoundError
    return identity


async def approve(
    session: AsyncSession, ctx: TenantContext, identity_id: uuid.UUID
) -> ChannelIdentity:
    """Second step: the member confirms the number that sent their code is theirs."""
    identity = await _owned(session, ctx.user_id, identity_id)
    if (
        identity.status != "awaiting_approval"
        or identity.link_expires_at is None
        or identity.link_expires_at <= _now()
    ):
        raise NotFoundError
    channel_session = AuthSession(
        user_id=ctx.user_id,
        active_tenant_id=ctx.tenant_id,
        device_name=f"{CHANNEL_NAMES.get(identity.channel, identity.channel)}"
        f" {mask(identity.address)}",
        expires_at=_now() + SESSION_TTL,
    )
    session.add(channel_session)
    await session.flush()
    identity.session_id = channel_session.id
    identity.status = "active"
    identity.verified_at = _now()
    identity.link_expires_at = None
    await record(
        session,
        ctx,
        "channel.linked",
        resource_type="channel_identity",
        resource_id=identity.id,
        metadata={"channel": identity.channel},
    )
    return identity


async def revoke(session: AsyncSession, ctx: TenantContext, identity_id: uuid.UUID) -> None:
    identity = await _owned(session, ctx.user_id, identity_id)
    identity.status = "revoked"
    identity.revoked_at = _now()
    identity.link_code_hash = None
    if identity.session_id is not None:
        await session.execute(
            update(AuthSession)
            .where(AuthSession.id == identity.session_id, AuthSession.revoked_at.is_(None))
            .values(revoked_at=func.now(), revoked_reason="channel_unlinked")
        )
    await record(
        session,
        ctx,
        "channel.unlinked",
        resource_type="channel_identity",
        resource_id=identity.id,
        metadata={"channel": identity.channel},
    )


# --- Channel side (before anyone is identified) --------------------------------------


class ClaimOutcome(StrEnum):
    CLAIMED = "claimed"
    INVALID = "invalid"
    THROTTLED = "throttled"
    ALREADY_LINKED = "already_linked"


async def claim_code(engine: AsyncEngine, channel: str, address: str, code: str) -> ClaimOutcome:
    """First step, from the phone: attach the sending number to the pending request."""
    address_hash = _address_hash(channel, address)
    async with transaction(engine) as session:
        failures = (
            await session.execute(
                select(func.count()).where(
                    ChannelLinkAttempt.channel == channel,
                    ChannelLinkAttempt.address_hash == address_hash,
                    ChannelLinkAttempt.created_at > _now() - timedelta(hours=1),
                )
            )
        ).scalar_one()
        if failures >= MAX_FAILED_PER_HOUR:
            return ClaimOutcome.THROTTLED
        match = (
            await session.execute(
                text("SELECT identity_id, user_id FROM channel_lookup_link_code(:c, :h)"),
                {"c": channel, "h": _code_hash(code)},
            )
        ).first()
        if match is None:
            session.add(ChannelLinkAttempt(channel=channel, address_hash=address_hash))
            return ClaimOutcome.INVALID
        user_id: uuid.UUID = match.user_id
        await set_rls_context(session, user_id=user_id)
        identity = (
            await session.execute(
                select(ChannelIdentity).where(ChannelIdentity.id == match.identity_id)
            )
        ).scalar_one()
        identity.address = address
        identity.status = "awaiting_approval"
        identity.link_code_hash = None
        identity.link_expires_at = _now() + LINK_TTL  # time to approve in the web app
        identity.last_inbound_at = _now()
        try:
            async with session.begin_nested():
                await session.flush()
        except IntegrityError:
            # The number is already linked (or awaiting approval) for someone.
            return ClaimOutcome.ALREADY_LINKED
        await record_event(
            session,
            event_type="channel.link_claimed",
            user_id=user_id,
            resource_type="channel_identity",
            resource_id=identity.id,
            metadata={"channel": channel},
        )
    return ClaimOutcome.CLAIMED


@dataclass(frozen=True, slots=True)
class Sender:
    identity_id: uuid.UUID
    user_id: uuid.UUID
    session_id: uuid.UUID
    ctx: TenantContext | None  # None: linked, but not in an active tenant right now
    previous_inbound_at: datetime | None


async def resolve_sender(
    engine: AsyncEngine, channel: str, address: str, *, tenant_id: uuid.UUID | None = None
) -> Sender | None:
    """Who sent this, re-validated on every message like a browser request. With
    `tenant_id` (the family whose number it was sent to), `ctx` is their membership in
    that family, or None if they aren't in it."""
    async with transaction(engine) as session:
        row = (
            await session.execute(
                text("SELECT identity_id, user_id, session_id FROM channel_lookup_address(:c, :a)"),
                {"c": channel, "a": address},
            )
        ).first()
        if row is None or row.session_id is None:
            return None
        user_id: uuid.UUID = row.user_id
        await set_rls_context(session, user_id=user_id)
        auth = (
            await session.execute(
                select(AuthSession).where(
                    AuthSession.id == row.session_id, AuthSession.user_id == user_id
                )
            )
        ).scalar_one_or_none()
        user_status = (
            await session.execute(select(User.status).where(User.id == user_id))
        ).scalar_one_or_none()
        if (
            auth is None
            or auth.revoked_at is not None
            or auth.expires_at <= _now()
            or user_status != "active"
        ):
            return None
        identity = (
            await session.execute(
                select(ChannelIdentity).where(ChannelIdentity.id == row.identity_id)
            )
        ).scalar_one()
        previous = identity.last_inbound_at
        identity.last_inbound_at = _now()
        auth.last_seen_at = _now()
        auth.expires_at = max(auth.expires_at, _now() + SESSION_TTL)  # sliding expiry
        ctx = await resolve_tenant_context(
            session, UserContext(user_id, auth.id), tenant_id or auth.active_tenant_id
        )
        return Sender(row.identity_id, user_id, auth.id, ctx, previous)


async def recipient_identity(
    session: AsyncSession, user_id: uuid.UUID, channel: str
) -> ChannelIdentity | None:
    """The user's live link on a channel. Caller has set the RLS user to `user_id`."""
    return (
        await session.execute(
            select(ChannelIdentity)
            .join(AuthSession, AuthSession.id == ChannelIdentity.session_id)
            .where(
                ChannelIdentity.user_id == user_id,
                ChannelIdentity.channel == channel,
                ChannelIdentity.status == "active",
                AuthSession.revoked_at.is_(None),
                AuthSession.expires_at > func.now(),
            )
        )
    ).scalar_one_or_none()
