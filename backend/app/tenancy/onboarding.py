"""Bringing people into a tenant: adult/teen invitations, child accounts, device pairing.

See BUILD_SPEC §71 and ADR 0005.

Single-use codes (invitation tokens, pairing codes) are presented before any tenant
context exists, so they are looked up in `access_codes` (keyed hashes + identifiers
only). Everything they refer to is read only after the RLS context is set.

Guardian actions on a child's identity records (account creation, PIN, devices) run
under the child's RLS identity, but only after the application has verified a stored
guardian relationship (`_require_guardian`).
"""

import re
import secrets
import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.api.errors import (
    AppError,
    ConflictError,
    NotFoundError,
    PermissionDeniedError,
    RateLimitedError,
)
from app.audit.service import record, record_event
from app.auth import passwords, tokens
from app.auth.service import IssuedTokens, issue_session, set_active_tenant
from app.config.settings import Settings
from app.database.entities import (
    AccessCode,
    AuthSession,
    GuardianRelationship,
    Invitation,
    LoginAttempt,
    Role,
    Tenant,
    TenantMembership,
    User,
    UserCredential,
)
from app.database.session import set_rls_context, transaction
from app.tenancy.catalogue import P
from app.tenancy.context import TenantContext, UserContext
from app.tenancy.permissions import require
from app.tenancy.service import (
    assert_can_grant,
    create_personal_vault,
    get_membership,
    get_role,
    role_permissions,
)

INVITATION_TTL = timedelta(days=7)
PAIRING_TTL = timedelta(minutes=10)
PAIRING_THROTTLE_WINDOW = timedelta(minutes=15)
MAX_PAIRING_FAILURES_PER_IP = 10
_PAIRING_MARKER = "device-pairing"
_PIN = re.compile(r"^\d{4,8}$")
_USERNAME = re.compile(r"^[a-z0-9][a-z0-9._-]{2,31}$")


class InvalidCodeError(AppError):
    status_code = 400
    code = "INVALID_CODE"
    message = "That code is invalid or has expired."


class InvalidRequestError(AppError):
    code = "INVALID_REQUEST"


def _now() -> datetime:
    return datetime.now(UTC)


def validate_pin(pin: str) -> None:
    if not _PIN.match(pin):
        raise InvalidRequestError("A PIN must be 4 to 8 digits.")


@asynccontextmanager
async def _as_child(
    session: AsyncSession, ctx: TenantContext, child_user_id: uuid.UUID
) -> AsyncGenerator[None]:
    """Temporarily take the child's RLS identity for their identity rows, then restore."""
    await set_rls_context(
        session, user_id=child_user_id, tenant_id=ctx.tenant_id, membership_id=ctx.membership_id
    )
    try:
        yield
    finally:
        await set_rls_context(
            session, user_id=ctx.user_id, tenant_id=ctx.tenant_id, membership_id=ctx.membership_id
        )


async def _require_guardian(
    session: AsyncSession, ctx: TenantContext, child_membership_id: uuid.UUID
) -> TenantMembership:
    membership, role = await get_membership(session, ctx, child_membership_id)
    if not role.is_child or membership.status != "active":
        raise NotFoundError
    if child_membership_id not in ctx.guardian_of:
        raise PermissionDeniedError("Only this child's guardians can do that.")
    return membership


async def _upsert_pin(session: AsyncSession, user_id: uuid.UUID, pin: str) -> None:
    pin_hash = await passwords.hash_password(pin)
    existing = (
        await session.execute(
            select(UserCredential).where(
                UserCredential.user_id == user_id, UserCredential.credential_type == "pin"
            )
        )
    ).scalar_one_or_none()
    if existing is None:
        session.add(UserCredential(user_id=user_id, credential_type="pin", secret_hash=pin_hash))
    else:
        existing.secret_hash = pin_hash
    await session.flush()


async def _child_role(session: AsyncSession, ctx: TenantContext) -> Role:
    role = (
        await session.execute(
            select(Role)
            .where(Role.tenant_id == ctx.tenant_id, Role.is_child.is_(True))
            .order_by(Role.sort_order)
            .limit(1)
        )
    ).scalar_one_or_none()
    if role is None:
        raise InvalidRequestError("This tenant has no child role.")
    return role


# --- Invitations --------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class InvitationPreview:
    tenant_name: str
    tenant_type: str
    role_name: str
    is_child_role: bool
    invited_by: str
    email: str


async def create_invitation(
    session: AsyncSession,
    ctx: TenantContext,
    settings: Settings,
    *,
    email: str,
    role_id: uuid.UUID,
) -> tuple[Invitation, str]:
    """Create an invitation and return it with the share link (shown to the inviter once)."""
    role = await get_role(session, ctx, role_id)
    require(ctx, P.CHILDREN_MANAGE if role.role.is_child else P.USERS_MANAGE)
    assert_can_grant(ctx, role.role, role.permissions)

    already_member = (
        await session.execute(
            select(func.count())
            .select_from(TenantMembership)
            .join(User, User.id == TenantMembership.user_id)
            .where(
                TenantMembership.tenant_id == ctx.tenant_id,
                TenantMembership.status == "active",
                User.email == email,
            )
        )
    ).scalar_one()
    if already_member:
        raise ConflictError("That person is already a member.")

    invitation = Invitation(
        tenant_id=ctx.tenant_id,
        email=email,
        role_id=role.role.id,
        invited_by_membership_id=ctx.membership_id,
        expires_at=_now() + INVITATION_TTL,
    )
    session.add(invitation)
    await session.flush()
    token = secrets.token_urlsafe(32)
    session.add(
        AccessCode(
            code_hash=tokens.keyed_hash(settings, token),
            kind="invitation",
            tenant_id=ctx.tenant_id,
            subject_id=invitation.id,
            expires_at=invitation.expires_at,
        )
    )
    await record(
        session,
        ctx,
        "invitation.created",
        resource_type="invitation",
        resource_id=invitation.id,
        metadata={"role": role.role.key},
    )
    return invitation, f"{settings.public_app_url}/join?token={token}"


async def list_invitations(session: AsyncSession, ctx: TenantContext) -> list[Invitation]:
    if not (ctx.has(P.USERS_MANAGE) or ctx.has(P.CHILDREN_MANAGE)):
        raise PermissionDeniedError
    return list(
        (
            await session.execute(
                select(Invitation)
                .where(
                    Invitation.tenant_id == ctx.tenant_id,
                    Invitation.accepted_at.is_(None),
                    Invitation.revoked_at.is_(None),
                    Invitation.expires_at > _now(),
                )
                .order_by(Invitation.created_at.desc())
            )
        )
        .scalars()
        .all()
    )


async def revoke_invitation(
    session: AsyncSession, ctx: TenantContext, invitation_id: uuid.UUID
) -> None:
    invitation = (
        await session.execute(
            select(Invitation).where(
                Invitation.id == invitation_id, Invitation.tenant_id == ctx.tenant_id
            )
        )
    ).scalar_one_or_none()
    if invitation is None:
        raise NotFoundError
    role = await get_role(session, ctx, invitation.role_id)
    require(ctx, P.CHILDREN_MANAGE if role.role.is_child else P.USERS_MANAGE)
    invitation.revoked_at = _now()
    await session.execute(
        update(AccessCode)
        .where(AccessCode.kind == "invitation", AccessCode.subject_id == invitation.id)
        .values(consumed_at=_now())
    )
    await record(
        session, ctx, "invitation.revoked", resource_type="invitation", resource_id=invitation.id
    )


async def _open_invitation(
    session: AsyncSession, settings: Settings, user: UserContext, token: str, *, lock: bool
) -> tuple[AccessCode, Invitation]:
    query = select(AccessCode).where(
        AccessCode.code_hash == tokens.keyed_hash(settings, token),
        AccessCode.kind == "invitation",
        AccessCode.consumed_at.is_(None),
        AccessCode.expires_at > _now(),
    )
    code = (await session.execute(query.with_for_update() if lock else query)).scalar_one_or_none()
    if code is None:
        raise InvalidCodeError
    await set_rls_context(session, user_id=user.user_id, tenant_id=code.tenant_id)
    invitation = (
        await session.execute(select(Invitation).where(Invitation.id == code.subject_id))
    ).scalar_one_or_none()
    if invitation is None or invitation.accepted_at or invitation.revoked_at:
        raise InvalidCodeError
    my_email = (
        await session.execute(select(User.email).where(User.id == user.user_id))
    ).scalar_one_or_none()
    # Bound to the invited address: a forwarded link is useless to anyone else.
    if not my_email or my_email.lower() != invitation.email.lower():
        raise InvalidCodeError("This invitation was sent to a different email address.")
    return code, invitation


async def preview_invitation(
    session: AsyncSession, settings: Settings, user: UserContext, token: str
) -> InvitationPreview:
    _code, invitation = await _open_invitation(session, settings, user, token, lock=False)
    tenant = (
        await session.execute(select(Tenant).where(Tenant.id == invitation.tenant_id))
    ).scalar_one()
    role = (await session.execute(select(Role).where(Role.id == invitation.role_id))).scalar_one()
    inviter = (
        await session.execute(
            select(User.display_name)
            .join(TenantMembership, TenantMembership.user_id == User.id)
            .where(TenantMembership.id == invitation.invited_by_membership_id)
        )
    ).scalar_one_or_none()
    return InvitationPreview(
        tenant_name=tenant.name,
        tenant_type=tenant.tenant_type,
        role_name=role.display_name,
        is_child_role=role.is_child,
        invited_by=inviter or "A member",
        email=invitation.email,
    )


async def accept_invitation(
    session: AsyncSession, settings: Settings, user: UserContext, token: str
) -> TenantMembership:
    code, invitation = await _open_invitation(session, settings, user, token, lock=True)
    role = (await session.execute(select(Role).where(Role.id == invitation.role_id))).scalar_one()

    existing = (
        await session.execute(
            select(TenantMembership).where(
                TenantMembership.tenant_id == invitation.tenant_id,
                TenantMembership.user_id == user.user_id,
            )
        )
    ).scalar_one_or_none()
    if existing is not None and existing.status == "active":
        raise ConflictError("You are already a member.")
    if existing is not None:
        existing.status, existing.role_id = "active", role.id
        membership = existing
    else:
        membership = TenantMembership(
            tenant_id=invitation.tenant_id, user_id=user.user_id, role_id=role.id
        )
        session.add(membership)
    await session.flush()
    await set_rls_context(
        session, user_id=user.user_id, tenant_id=invitation.tenant_id, membership_id=membership.id
    )
    if existing is None:
        await create_personal_vault(
            session, invitation.tenant_id, membership.id, user.user_id, is_child=role.is_child
        )
    if role.is_child:
        # The inviting adult becomes the child's guardian.
        session.add(
            GuardianRelationship(
                tenant_id=invitation.tenant_id,
                guardian_membership_id=invitation.invited_by_membership_id,
                child_membership_id=membership.id,
                created_by_user_id=user.user_id,
            )
        )
    invitation.accepted_at = _now()
    invitation.accepted_membership_id = membership.id
    code.consumed_at = _now()
    await set_active_tenant(session, user, invitation.tenant_id)
    await record_event(
        session,
        event_type="invitation.accepted",
        tenant_id=invitation.tenant_id,
        user_id=user.user_id,
        membership_id=membership.id,
        resource_type="invitation",
        resource_id=invitation.id,
        request_id=user.request_id,
        metadata={"role": role.key},
    )
    return membership


# --- Child accounts -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CreatedChild:
    membership_id: uuid.UUID
    user_id: uuid.UUID
    display_name: str
    username: str


def _username_base(display_name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "", display_name.lower())[:20]
    return base if len(base) >= 3 else f"{base}kid"


async def create_child(
    session: AsyncSession,
    ctx: TenantContext,
    *,
    display_name: str,
    username: str | None = None,
    pin: str | None = None,
) -> CreatedChild:
    require(ctx, P.CHILDREN_MANAGE)
    if ctx.is_child:
        raise PermissionDeniedError
    if pin is not None:
        validate_pin(pin)
    if username is not None and not _USERNAME.match(username):
        raise InvalidRequestError(
            "Usernames are 3-32 characters: lowercase letters, digits, '.', '_' or '-'."
        )
    role = await _child_role(session, ctx)
    assert_can_grant(ctx, role, await role_permissions(session, role.id))

    child_id = uuid.uuid4()
    pin_hash = await passwords.hash_password(pin) if pin else None
    # A child's reminders follow the family's time zone.
    family_zone = (
        await session.execute(select(Tenant.timezone).where(Tenant.id == ctx.tenant_id))
    ).scalar_one()
    chosen: str | None = None
    async with _as_child(session, ctx, child_id):
        for attempt in range(8):
            candidate = (
                username or f"{_username_base(display_name)}{secrets.randbelow(9000) + 1000}"
            )
            try:
                async with session.begin_nested():
                    session.add(
                        User(
                            id=child_id,
                            username=candidate,
                            display_name=display_name.strip(),
                            timezone=family_zone,
                        )
                    )
                    await session.flush()
                chosen = candidate
                break
            except IntegrityError:
                if username or attempt == 7:
                    raise ConflictError("That username is taken.") from None
        if pin_hash:
            session.add(
                UserCredential(user_id=child_id, credential_type="pin", secret_hash=pin_hash)
            )
            await session.flush()
    assert chosen is not None  # noqa: S101 - loop either sets it or raises

    membership = TenantMembership(tenant_id=ctx.tenant_id, user_id=child_id, role_id=role.id)
    session.add(membership)
    await session.flush()
    await create_personal_vault(session, ctx.tenant_id, membership.id, ctx.user_id, is_child=True)
    session.add(
        GuardianRelationship(
            tenant_id=ctx.tenant_id,
            guardian_membership_id=ctx.membership_id,
            child_membership_id=membership.id,
            created_by_user_id=ctx.user_id,
        )
    )
    # The family's screens (the kitchen) can check and approve the new child's jobs too.
    screens = (
        await session.execute(
            select(TenantMembership.id).where(
                TenantMembership.tenant_id == ctx.tenant_id,
                TenantMembership.is_screen.is_(True),
                TenantMembership.status == "active",
            )
        )
    ).scalars()
    for screen_membership in screens:
        session.add(
            GuardianRelationship(
                tenant_id=ctx.tenant_id,
                guardian_membership_id=screen_membership,
                child_membership_id=membership.id,
                created_by_user_id=ctx.user_id,
            )
        )
    await session.flush()
    await record(
        session,
        ctx,
        "child.created",
        resource_type="membership",
        resource_id=membership.id,
        metadata={"pin_set": pin is not None},
    )
    return CreatedChild(membership.id, child_id, display_name.strip(), chosen)


async def set_child_pin(
    session: AsyncSession, ctx: TenantContext, child_membership_id: uuid.UUID, pin: str
) -> None:
    validate_pin(pin)
    child = await _require_guardian(session, ctx, child_membership_id)
    async with _as_child(session, ctx, child.user_id):
        await _upsert_pin(session, child.user_id, pin)
    await record(session, ctx, "child.pin_reset", resource_type="membership", resource_id=child.id)


# --- Device pairing -----------------------------------------------------------------


async def issue_pairing_code(
    session: AsyncSession, ctx: TenantContext, settings: Settings, child_membership_id: uuid.UUID
) -> tuple[str, datetime]:
    child = await _require_guardian(session, ctx, child_membership_id)
    # Only the newest code for a child is valid.
    await session.execute(
        update(AccessCode)
        .where(
            AccessCode.kind == "device_pairing",
            AccessCode.subject_id == child.id,
            AccessCode.consumed_at.is_(None),
        )
        .values(consumed_at=_now())
    )
    expires_at = _now() + PAIRING_TTL
    for _ in range(5):
        code = f"{secrets.randbelow(10**6):06d}"
        try:
            async with session.begin_nested():
                session.add(
                    AccessCode(
                        code_hash=tokens.keyed_hash(settings, f"pair:{code}"),
                        kind="device_pairing",
                        tenant_id=ctx.tenant_id,
                        subject_id=child.id,
                        subject_user_id=child.user_id,
                        expires_at=expires_at,
                    )
                )
                await session.flush()
            break
        except IntegrityError:
            continue
    else:
        raise ConflictError("Could not issue a code; please try again.")
    await record(
        session, ctx, "device.pairing_code_issued", resource_type="membership", resource_id=child.id
    )
    return code, expires_at


async def _pairing_throttled(
    session: AsyncSession, settings: Settings, client_ip: str | None
) -> bool:
    if not client_ip:
        return False
    failures = (
        await session.execute(
            select(func.count())
            .select_from(LoginAttempt)
            .where(
                LoginAttempt.identifier_hash == tokens.keyed_hash(settings, _PAIRING_MARKER),
                LoginAttempt.client_ip == client_ip,
                LoginAttempt.succeeded.is_(False),
                LoginAttempt.created_at > _now() - PAIRING_THROTTLE_WINDOW,
            )
        )
    ).scalar_one()
    return failures >= MAX_PAIRING_FAILURES_PER_IP


async def pair_device(
    engine: AsyncEngine,
    settings: Settings,
    *,
    code: str,
    device_name: str,
    pin: str | None,
    client_ip: str | None,
    request_id: str | None,
) -> IssuedTokens:
    if pin is not None:
        validate_pin(pin)
    issued: IssuedTokens | None = None
    async with transaction(engine) as session:
        if await _pairing_throttled(session, settings, client_ip):
            raise RateLimitedError
        access = (
            await session.execute(
                select(AccessCode)
                .where(
                    AccessCode.code_hash == tokens.keyed_hash(settings, f"pair:{code.strip()}"),
                    AccessCode.kind == "device_pairing",
                    AccessCode.consumed_at.is_(None),
                    AccessCode.expires_at > _now(),
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if access is not None and access.subject_user_id is not None:
            child_user_id = access.subject_user_id
            await set_rls_context(session, user_id=child_user_id, tenant_id=access.tenant_id)
            row = (
                await session.execute(
                    select(TenantMembership, Role)
                    .join(Role, Role.id == TenantMembership.role_id)
                    .where(
                        TenantMembership.id == access.subject_id,
                        TenantMembership.user_id == child_user_id,
                        TenantMembership.status == "active",
                    )
                )
            ).one_or_none()
            if row is not None and row[1].is_child:
                membership = row[0]
                access.consumed_at = _now()
                if pin is not None:
                    await _upsert_pin(session, child_user_id, pin)
                issued = await issue_session(
                    session,
                    settings,
                    child_user_id,
                    active_tenant_id=access.tenant_id,
                    device_name=device_name.strip()[:80] or "Device",
                )
                await set_rls_context(
                    session,
                    user_id=child_user_id,
                    tenant_id=access.tenant_id,
                    membership_id=membership.id,
                )
                await record_event(
                    session,
                    event_type="device.paired",
                    tenant_id=access.tenant_id,
                    user_id=child_user_id,
                    membership_id=membership.id,
                    resource_type="auth_session",
                    resource_id=issued.session_id,
                    request_id=request_id,
                )
        session.add(
            LoginAttempt(
                identifier_hash=tokens.keyed_hash(settings, _PAIRING_MARKER),
                client_ip=client_ip,
                succeeded=issued is not None,
            )
        )
    if issued is None:
        raise InvalidCodeError
    return issued


@dataclass(frozen=True, slots=True)
class Device:
    session_id: uuid.UUID
    device_name: str
    created_at: datetime
    last_seen_at: datetime


async def list_child_devices(
    session: AsyncSession, ctx: TenantContext, child_membership_id: uuid.UUID
) -> list[Device]:
    child = await _require_guardian(session, ctx, child_membership_id)
    async with _as_child(session, ctx, child.user_id):
        rows = (
            (
                await session.execute(
                    select(AuthSession)
                    .where(
                        AuthSession.user_id == child.user_id,
                        AuthSession.revoked_at.is_(None),
                        AuthSession.expires_at > _now(),
                    )
                    .order_by(AuthSession.created_at.desc())
                )
            )
            .scalars()
            .all()
        )
        devices = [
            Device(s.id, s.device_name or "Web browser", s.created_at, s.last_seen_at) for s in rows
        ]
    return devices


async def revoke_child_device(
    session: AsyncSession, ctx: TenantContext, child_membership_id: uuid.UUID, session_id: uuid.UUID
) -> None:
    child = await _require_guardian(session, ctx, child_membership_id)
    async with _as_child(session, ctx, child.user_id):
        revoked = (
            await session.execute(
                update(AuthSession)
                .where(
                    AuthSession.id == session_id,
                    AuthSession.user_id == child.user_id,
                    AuthSession.revoked_at.is_(None),
                )
                .values(revoked_at=_now(), revoked_reason="guardian_revoked")
                .returning(AuthSession.id)
            )
        ).scalar_one_or_none()
    if revoked is None:
        raise NotFoundError
    await record(
        session,
        ctx,
        "device.revoked",
        resource_type="auth_session",
        resource_id=session_id,
        metadata={"child": str(child.id)},
    )
