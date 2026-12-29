"""Screens in the house: a tablet on the kitchen wall showing the family's day.

No one types a password on the screen:

1. The screen asks for a code (`start_pairing`) and shows it; it keeps a secret.
2. A grown-up types the code on their phone and names the screen (`approve`).
3. The screen, polling with its secret, collects a session once (`claim`).

The session is the grown-up's own (the whole app works on the screen, as them), with a
longer limit than a person's device and named after the screen. Removing the screen
ends it at once, as does that person leaving the family.
"""

import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError, NotFoundError, PermissionDeniedError
from app.audit.service import record
from app.auth import tokens
from app.auth.service import IssuedTokens, issue_session
from app.config.settings import Settings
from app.database.entities import AuthSession, Screen, ScreenPairing, TenantMembership, User
from app.database.session import set_rls_context
from app.tenancy.context import TenantContext

PAIRING_TTL = timedelta(minutes=10)
# A wall screen stays signed in far longer than a phone; it is refreshed all day.
SCREEN_SESSION_MAX_AGE = timedelta(days=365)


class InvalidScreenCodeError(AppError):
    status_code = 404
    code = "INVALID_CODE"
    message = "That code isn't right, or it has expired. Check the screen for a new one."


class PairingExpiredError(AppError):
    status_code = 410
    code = "EXPIRED"
    message = "This code has expired."


def _now() -> datetime:
    return datetime.now(UTC)


def _code_hash(settings: Settings, code: str) -> bytes:
    return tokens.keyed_hash(settings, f"screen-code:{code.replace(' ', '').strip()}")


def _secret_hash(settings: Settings, secret: str) -> bytes:
    return tokens.keyed_hash(settings, f"screen-pairing:{secret}")


@dataclass(frozen=True, slots=True)
class StartedPairing:
    code: str
    secret: str
    expires_at: datetime


async def start_pairing(session: AsyncSession, settings: Settings) -> StartedPairing:
    """A new code for a screen to show (no one is signed in)."""
    await session.execute(delete(ScreenPairing).where(ScreenPairing.expires_at < _now()))
    expires_at = _now() + PAIRING_TTL
    for _ in range(5):
        code = f"{secrets.randbelow(10**6):06d}"
        secret = secrets.token_urlsafe(32)
        try:
            async with session.begin_nested():
                session.add(
                    ScreenPairing(
                        code_hash=_code_hash(settings, code),
                        secret_hash=_secret_hash(settings, secret),
                        expires_at=expires_at,
                    )
                )
                await session.flush()
            return StartedPairing(code, secret, expires_at)
        except IntegrityError:
            continue  # that code is showing on another screen right now
    raise AppError("Couldn't make a code. Try again.")


def require_parent(ctx: TenantContext) -> None:
    """Any grown-up in the family (a screen is the family's, like the fridge)."""
    if ctx.is_child:
        raise PermissionDeniedError("Only a grown-up can add or remove screens.")


async def approve(
    session: AsyncSession, ctx: TenantContext, settings: Settings, *, code: str, name: str
) -> Screen:
    """A parent adds the screen showing `code` to their family."""
    require_parent(ctx)
    pairing = (
        await session.execute(
            select(ScreenPairing)
            .where(
                ScreenPairing.code_hash == _code_hash(settings, code),
                ScreenPairing.expires_at > _now(),
                ScreenPairing.screen_id.is_(None),
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    if pairing is None:
        raise InvalidScreenCodeError
    screen = Screen(
        tenant_id=ctx.tenant_id, name=name.strip(), created_by_membership_id=ctx.membership_id
    )
    session.add(screen)
    await session.flush()
    pairing.tenant_id, pairing.screen_id = ctx.tenant_id, screen.id
    await record(
        session,
        ctx,
        "screen.added",
        resource_type="screen",
        resource_id=screen.id,
        metadata={"name": screen.name},
    )
    return screen


@dataclass(frozen=True, slots=True)
class ClaimedSession:
    tokens: IssuedTokens
    screen_name: str


async def claim(session: AsyncSession, settings: Settings, secret: str) -> ClaimedSession | None:
    """The screen collects its session once a grown-up has approved it (None: not yet)."""
    pairing = (
        await session.execute(
            select(ScreenPairing)
            .where(ScreenPairing.secret_hash == _secret_hash(settings, secret))
            .with_for_update()
        )
    ).scalar_one_or_none()
    if pairing is None or pairing.claimed_at is not None:
        raise NotFoundError
    if pairing.screen_id is None or pairing.tenant_id is None:
        if pairing.expires_at <= _now():
            raise PairingExpiredError
        return None
    await set_rls_context(session, tenant_id=pairing.tenant_id)
    row = (
        await session.execute(
            select(Screen, TenantMembership.user_id)
            .join(TenantMembership, TenantMembership.id == Screen.created_by_membership_id)
            .where(Screen.id == pairing.screen_id, TenantMembership.status == "active")
        )
    ).one_or_none()
    if row is None:  # removed, or its grown-up left, before it was collected
        raise NotFoundError
    screen, user_id = row
    await set_rls_context(session, user_id=user_id, tenant_id=pairing.tenant_id)
    issued = await issue_session(
        session,
        settings,
        user_id,
        active_tenant_id=pairing.tenant_id,
        device_name=f"{screen.name} screen"[:80],
        max_age=SCREEN_SESSION_MAX_AGE,
    )
    screen.session_id = issued.session_id
    screen.last_seen_at = _now()
    pairing.claimed_at = _now()
    await session.flush()
    return ClaimedSession(issued, screen.name)


@dataclass(frozen=True, slots=True)
class ScreenView:
    screen: Screen
    added_by: str


async def list_screens(session: AsyncSession, ctx: TenantContext) -> list[ScreenView]:
    rows = await session.execute(
        select(Screen, User.display_name)
        .join(TenantMembership, TenantMembership.id == Screen.created_by_membership_id)
        .join(User, User.id == TenantMembership.user_id)
        .where(Screen.tenant_id == ctx.tenant_id)
        .order_by(Screen.created_at)
    )
    return [ScreenView(screen, name) for screen, name in rows]


async def remove(session: AsyncSession, ctx: TenantContext, screen_id: uuid.UUID) -> None:
    require_parent(ctx)
    screen = (
        await session.execute(
            select(Screen).where(Screen.id == screen_id, Screen.tenant_id == ctx.tenant_id)
        )
    ).scalar_one_or_none()
    if screen is None:
        raise NotFoundError
    if screen.session_id is not None:
        owner = (
            await session.execute(
                select(TenantMembership.user_id).where(
                    TenantMembership.id == screen.created_by_membership_id
                )
            )
        ).scalar_one()
        # Sessions are their owner's own rows: take the owner's identity to end it.
        await set_rls_context(session, user_id=owner, tenant_id=ctx.tenant_id)
        try:
            await session.execute(
                update(AuthSession)
                .where(AuthSession.id == screen.session_id, AuthSession.revoked_at.is_(None))
                .values(revoked_at=_now())
            )
        finally:
            await set_rls_context(
                session,
                user_id=ctx.user_id,
                tenant_id=ctx.tenant_id,
                membership_id=ctx.membership_id,
            )
    await session.delete(screen)
    await record(
        session,
        ctx,
        "screen.removed",
        resource_type="screen",
        resource_id=screen_id,
        metadata={"name": screen.name},
    )
