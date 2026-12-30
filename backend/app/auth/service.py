"""Authentication: registration, sign-in, token refresh/rotation, sign-out, tenant switch.

Sign-in and refresh manage their own transactions (rather than the per-request one) so
that throttling records and security revocations are committed even when the request
ultimately fails with 401/429.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.api.errors import AuthenticationError, ConflictError, NotFoundError, RateLimitedError
from app.audit.service import record_event
from app.auth import passwords, tokens
from app.config.settings import Settings
from app.database.entities import (
    AuthSession,
    LoginAttempt,
    RefreshToken,
    TenantMembership,
    User,
    UserCredential,
)
from app.database.session import set_rls_context, transaction
from app.tenancy.context import UserContext

THROTTLE_WINDOW = timedelta(minutes=15)
MAX_FAILURES_PER_IDENTIFIER = 5
MAX_FAILURES_PER_IP = 30
SESSION_MAX_AGE = timedelta(days=30)


class InvalidCredentialsError(AuthenticationError):
    code = "INVALID_CREDENTIALS"
    message = "The email/username or password is incorrect."


@dataclass(frozen=True, slots=True)
class IssuedTokens:
    user_id: uuid.UUID
    session_id: uuid.UUID
    access_token: str
    refresh_token: str


def _now() -> datetime:
    return datetime.now(UTC)


# --- Registration -------------------------------------------------------------------


def _known_zone(name: str) -> bool:
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return False
    return True


async def register(
    engine: AsyncEngine,
    *,
    email: str,
    password: str,
    display_name: str,
    request_id: str | None,
    timezone: str | None = None,
) -> User:
    password_hash = await passwords.hash_password(password)
    user_id = uuid.uuid4()
    try:
        async with transaction(engine) as session:
            # The new identity is the only one RLS lets us create.
            await set_rls_context(session, user_id=user_id)
            user = User(
                id=user_id,
                email=email.strip(),
                display_name=display_name.strip(),
                **({"timezone": timezone} if timezone and _known_zone(timezone) else {}),
            )
            session.add(user)
            await session.flush()
            session.add(
                UserCredential(
                    user_id=user_id, credential_type="password", secret_hash=password_hash
                )
            )
            await record_event(
                session,
                event_type="auth.registered",
                user_id=user_id,
                resource_type="user",
                resource_id=user_id,
                request_id=request_id,
            )
    except IntegrityError as exc:
        raise ConflictError("An account with this email already exists.") from exc
    return user


# --- Sign-in ------------------------------------------------------------------------


async def _check_throttle(
    session: AsyncSession, identifier_hash: bytes, client_ip: str | None
) -> None:
    since = _now() - THROTTLE_WINDOW
    failures = (
        await session.execute(
            select(func.count())
            .select_from(LoginAttempt)
            .where(
                LoginAttempt.identifier_hash == identifier_hash,
                LoginAttempt.succeeded.is_(False),
                LoginAttempt.created_at > since,
            )
        )
    ).scalar_one()
    if failures >= MAX_FAILURES_PER_IDENTIFIER:
        raise RateLimitedError
    if client_ip:
        ip_failures = (
            await session.execute(
                select(func.count())
                .select_from(LoginAttempt)
                .where(
                    LoginAttempt.client_ip == client_ip,
                    LoginAttempt.succeeded.is_(False),
                    LoginAttempt.created_at > since,
                )
            )
        ).scalar_one()
        if ip_failures >= MAX_FAILURES_PER_IP:
            raise RateLimitedError


async def issue_session(
    session: AsyncSession,
    settings: Settings,
    user_id: uuid.UUID,
    *,
    active_tenant_id: uuid.UUID | None = None,
    device_name: str | None = None,
    max_age: timedelta = SESSION_MAX_AGE,
) -> IssuedTokens:
    """Create a session and its first refresh token. Caller has set the user's RLS context.
    `max_age` caps the session however often it is refreshed (a wall screen: longer)."""
    now = _now()
    auth_session = AuthSession(
        user_id=user_id,
        expires_at=now + max_age,
        active_tenant_id=active_tenant_id,
        device_name=device_name,
    )
    session.add(auth_session)
    await session.flush()
    refresh = tokens.new_refresh_token()
    session.add(
        RefreshToken(
            session_id=auth_session.id,
            user_id=user_id,
            token_hash=tokens.hash_refresh_token(refresh),
            expires_at=now + timedelta(seconds=settings.refresh_token_ttl_seconds),
        )
    )
    return IssuedTokens(
        user_id=user_id,
        session_id=auth_session.id,
        access_token=tokens.create_access_token(
            settings, user_id=user_id, session_id=auth_session.id
        ),
        refresh_token=refresh,
    )


async def login(
    engine: AsyncEngine,
    settings: Settings,
    *,
    identifier: str,
    password: str,
    client_ip: str | None,
    request_id: str | None,
) -> IssuedTokens:
    identifier_hash = tokens.hash_identifier(settings, identifier)

    async with transaction(engine) as session:
        await _check_throttle(session, identifier_hash, client_ip)
        row = (
            await session.execute(
                text(
                    "SELECT user_id, status, password_hash, pin_hash"
                    " FROM auth_lookup_login(:identifier)"
                ),
                {"identifier": identifier.strip()},
            )
        ).one_or_none()

    secret_hash: str | None = row.password_hash if row else None
    pin_hash: str | None = row.pin_hash if row else None
    password_ok = await passwords.verify_password(password, secret_hash)
    # Children may sign in with username + PIN; the PIN is only tried for usernames.
    pin_ok = (
        not password_ok
        and pin_hash is not None
        and "@" not in identifier
        and await passwords.verify_password(password, pin_hash)
    )
    succeeded = bool(row and (password_ok or pin_ok) and row.status == "active")

    async with transaction(engine) as session:
        session.add(
            LoginAttempt(identifier_hash=identifier_hash, client_ip=client_ip, succeeded=succeeded)
        )
        if not succeeded or row is None:
            # Committed by leaving the block normally; the error is raised afterwards.
            issued = None
        else:
            user_id: uuid.UUID = row.user_id
            await set_rls_context(session, user_id=user_id)
            issued = await issue_session(session, settings, user_id)
            if password_ok and secret_hash and passwords.needs_rehash(secret_hash):
                await session.execute(
                    update(UserCredential)
                    .where(
                        UserCredential.user_id == user_id,
                        UserCredential.credential_type == "password",
                    )
                    .values(secret_hash=await passwords.hash_password(password))
                )
            await record_event(
                session,
                event_type="auth.login",
                user_id=user_id,
                resource_type="auth_session",
                resource_id=issued.session_id,
                request_id=request_id,
            )
    if issued is None:
        raise InvalidCredentialsError
    return issued


# --- Refresh / sign-out -------------------------------------------------------------


async def _revoke_session(
    session: AsyncSession, session_id: uuid.UUID, user_id: uuid.UUID, reason: str
) -> None:
    await session.execute(
        update(AuthSession)
        .where(AuthSession.id == session_id, AuthSession.user_id == user_id)
        .where(AuthSession.revoked_at.is_(None))
        .values(revoked_at=_now(), revoked_reason=reason)
    )


async def refresh(
    engine: AsyncEngine, settings: Settings, *, refresh_token: str, request_id: str | None
) -> IssuedTokens:
    token_hash = tokens.hash_refresh_token(refresh_token)
    now = _now()
    reuse_detected = False
    issued: IssuedTokens | None = None

    async with transaction(engine) as session:
        row = (
            await session.execute(
                text(
                    "SELECT token_id, session_id, user_id, used_at, expires_at"
                    " FROM auth_lookup_refresh_token(:hash)"
                ),
                {"hash": token_hash},
            )
        ).one_or_none()
        if row is None:
            raise AuthenticationError
        await set_rls_context(session, user_id=row.user_id)

        if row.used_at is not None:
            # A rotated-out token was presented again: assume theft, kill the session.
            reuse_detected = True
            await _revoke_session(session, row.session_id, row.user_id, "refresh_token_reuse")
            await record_event(
                session,
                event_type="auth.refresh_token_reuse",
                result="denied",
                user_id=row.user_id,
                resource_type="auth_session",
                resource_id=row.session_id,
                request_id=request_id,
            )
        elif row.expires_at > now:
            auth_session = (
                await session.execute(
                    select(AuthSession).where(
                        AuthSession.id == row.session_id,
                        AuthSession.revoked_at.is_(None),
                        AuthSession.expires_at > now,
                    )
                )
            ).scalar_one_or_none()
            # Conditional update: of two concurrent refreshes with the same token, only
            # one can mark it used; the other fails without issuing new tokens.
            consumed = (
                await session.execute(
                    update(RefreshToken)
                    .where(RefreshToken.id == row.token_id, RefreshToken.used_at.is_(None))
                    .values(used_at=now)
                    .returning(RefreshToken.id)
                )
            ).scalar_one_or_none()
            if auth_session is not None and consumed is not None:
                auth_session.last_seen_at = now
                new_refresh = tokens.new_refresh_token()
                session.add(
                    RefreshToken(
                        session_id=auth_session.id,
                        user_id=row.user_id,
                        token_hash=tokens.hash_refresh_token(new_refresh),
                        expires_at=now + timedelta(seconds=settings.refresh_token_ttl_seconds),
                    )
                )
                issued = IssuedTokens(
                    user_id=row.user_id,
                    session_id=auth_session.id,
                    access_token=tokens.create_access_token(
                        settings, user_id=row.user_id, session_id=auth_session.id
                    ),
                    refresh_token=new_refresh,
                )

    if reuse_detected or issued is None:
        raise AuthenticationError
    return issued


async def logout(engine: AsyncEngine, *, refresh_token: str, request_id: str | None) -> None:
    async with transaction(engine) as session:
        row = (
            await session.execute(
                text("SELECT session_id, user_id FROM auth_lookup_refresh_token(:hash)"),
                {"hash": tokens.hash_refresh_token(refresh_token)},
            )
        ).one_or_none()
        if row is None:
            return
        await set_rls_context(session, user_id=row.user_id)
        await _revoke_session(session, row.session_id, row.user_id, "logout")
        await record_event(
            session,
            event_type="auth.logout",
            user_id=row.user_id,
            resource_type="auth_session",
            resource_id=row.session_id,
            request_id=request_id,
        )


# --- Per-request authentication ------------------------------------------------------


async def authenticate(
    session: AsyncSession, settings: Settings, access_token: str, request_id: str | None
) -> UserContext:
    claims = tokens.decode_access_token(settings, access_token)
    await set_rls_context(session, user_id=claims.user_id)
    auth_session = (
        await session.execute(
            select(AuthSession).where(
                AuthSession.id == claims.session_id,
                AuthSession.user_id == claims.user_id,
                AuthSession.revoked_at.is_(None),
                AuthSession.expires_at > _now(),
            )
        )
    ).scalar_one_or_none()
    if auth_session is None:
        raise AuthenticationError
    user_status = (
        await session.execute(select(User.status).where(User.id == claims.user_id))
    ).scalar_one_or_none()
    if user_status != "active":
        raise AuthenticationError
    return UserContext(
        user_id=claims.user_id,
        session_id=auth_session.id,
        active_tenant_id=auth_session.active_tenant_id,
        request_id=request_id,
    )


async def switch_tenant(
    session: AsyncSession, user: UserContext, membership_id: uuid.UUID
) -> uuid.UUID:
    """Make one of the caller's own active memberships the session's active tenant."""
    await set_rls_context(session, user_id=user.user_id)
    membership = (
        await session.execute(
            select(TenantMembership).where(
                TenantMembership.id == membership_id,
                TenantMembership.user_id == user.user_id,
                TenantMembership.status == "active",
            )
        )
    ).scalar_one_or_none()
    if membership is None:
        raise NotFoundError
    await session.execute(
        update(AuthSession)
        .where(AuthSession.id == user.session_id, AuthSession.user_id == user.user_id)
        .values(active_tenant_id=membership.tenant_id)
    )
    await set_rls_context(
        session, user_id=user.user_id, tenant_id=membership.tenant_id, membership_id=membership.id
    )
    await record_event(
        session,
        event_type="auth.tenant_switched",
        tenant_id=membership.tenant_id,
        user_id=user.user_id,
        membership_id=membership.id,
        resource_type="tenant",
        resource_id=membership.tenant_id,
        request_id=user.request_id,
    )
    return membership.tenant_id


async def set_active_tenant(session: AsyncSession, user: UserContext, tenant_id: uuid.UUID) -> None:
    """Used after provisioning a tenant the caller now owns."""
    await session.execute(
        update(AuthSession)
        .where(AuthSession.id == user.session_id, AuthSession.user_id == user.user_id)
        .values(active_tenant_id=tenant_id)
    )
