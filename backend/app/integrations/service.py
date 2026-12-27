"""Managing integration connections (BUILD_SPEC §21-22, §35, §68.4).

* Members connect their own accounts and feeds ("personal" scope, private to them).
* Family-wide connections (e.g. the school calendar) need `admin.integrations`.
* Children can't connect integrations (§68.4) but can read family-wide calendars.
* Credentials are sealed with the tenant- and connection-bound SecretBox and are never
  returned by the API.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError, NotFoundError, PermissionDeniedError
from app.audit.service import record
from app.database.entities import InboxSource, IntegrationConnection
from app.integrations import event_cache, ical
from app.integrations.secrets import SecretBox, SecretMismatchError
from app.tenancy.catalogue import P
from app.tenancy.context import TenantContext
from app.tenancy.permissions import require


class InvalidIntegrationError(AppError):
    code = "INVALID_REQUEST"


@dataclass(frozen=True, slots=True)
class ConnectionView:
    connection: IntegrationConnection
    can_manage: bool


def _scope(ctx: TenantContext, scope: str) -> tuple[uuid.UUID | None, str]:
    if ctx.is_child:
        raise PermissionDeniedError("Children can't connect accounts.")
    if scope == "family":
        require(ctx, P.ADMIN_INTEGRATIONS)
        return None, "family_shared"
    if scope == "personal":
        return ctx.membership_id, "private"
    raise InvalidIntegrationError("Scope must be 'personal' or 'family'.")


def _can_manage(ctx: TenantContext, c: IntegrationConnection) -> bool:
    if c.visibility == "family_shared":
        return ctx.has(P.ADMIN_INTEGRATIONS)
    return c.owner_membership_id == ctx.membership_id


def visible_clause(ctx: TenantContext) -> Any:
    return (IntegrationConnection.tenant_id == ctx.tenant_id) & or_(
        IntegrationConnection.owner_membership_id == ctx.membership_id,
        IntegrationConnection.visibility == "family_shared",
    )


async def list_connections(session: AsyncSession, ctx: TenantContext) -> list[ConnectionView]:
    rows = (
        await session.execute(
            select(IntegrationConnection)
            .where(visible_clause(ctx), IntegrationConnection.status != "revoked")
            .order_by(IntegrationConnection.kind, IntegrationConnection.display_name)
        )
    ).scalars()
    return [ConnectionView(c, _can_manage(ctx, c)) for c in rows]


async def active_connections(
    session: AsyncSession, ctx: TenantContext, kind: str
) -> list[IntegrationConnection]:
    return list(
        (
            await session.execute(
                select(IntegrationConnection).where(
                    visible_clause(ctx),
                    IntegrationConnection.kind == kind,
                    IntegrationConnection.status.in_(("active", "error")),
                )
            )
        ).scalars()
    )


def open_secret(box: SecretBox, connection: IntegrationConnection) -> dict[str, Any] | None:
    if connection.secret_ciphertext is None:
        return None
    try:
        return box.open(connection.tenant_id, connection.id, connection.secret_ciphertext)
    except SecretMismatchError:
        return None


async def add_ical(
    session: AsyncSession,
    ctx: TenantContext,
    box: SecretBox,
    *,
    name: str,
    url: str,
    scope: str,
) -> IntegrationConnection:
    require(ctx, P.CALENDAR_READ)
    owner, visibility = _scope(ctx, scope)
    try:
        normalised = ical.normalise_feed_url(url)
    except ical.FeedError as exc:
        raise InvalidIntegrationError(str(exc)) from exc
    connection_id = uuid.uuid4()
    connection = IntegrationConnection(
        id=connection_id,
        tenant_id=ctx.tenant_id,
        owner_membership_id=owner,
        visibility=visibility,
        kind="ical",
        display_name=name.strip()[:120] or "Calendar",
        # Only the host is kept in clear, for display; the full link is a secret.
        config={"host": urlsplit(normalised).hostname},
        secret_ciphertext=box.seal(ctx.tenant_id, connection_id, {"url": normalised}),
        created_by_membership_id=ctx.membership_id,
    )
    session.add(connection)
    event_cache.forget_tenant(ctx.tenant_id)
    await session.flush()
    await record(
        session,
        ctx,
        "integration.connected",
        resource_type="integration",
        resource_id=connection_id,
        metadata={"kind": "ical", "scope": scope},
    )
    return connection


async def remove(session: AsyncSession, ctx: TenantContext, connection_id: uuid.UUID) -> None:
    connection = (
        await session.execute(
            select(IntegrationConnection).where(
                IntegrationConnection.id == connection_id, visible_clause(ctx)
            )
        )
    ).scalar_one_or_none()
    if connection is None:
        raise NotFoundError
    if not _can_manage(ctx, connection):
        raise PermissionDeniedError
    # Revoke: drop the credential immediately, keep the row for the audit trail.
    connection.status = "revoked"
    connection.secret_ciphertext = None
    connection.updated_at = datetime.now(UTC)
    ical.forget(ctx.tenant_id, connection.id)
    event_cache.forget_tenant(ctx.tenant_id)
    await record(
        session,
        ctx,
        "integration.revoked",
        resource_type="integration",
        resource_id=connection_id,
        metadata={"kind": connection.kind},
    )


# --- Microsoft ----------------------------------------------------------------------


async def microsoft_connection(
    session: AsyncSession, ctx: TenantContext
) -> IntegrationConnection | None:
    """The member's own Microsoft connection (Microsoft accounts are always personal)."""
    return (
        await session.execute(
            select(IntegrationConnection).where(
                IntegrationConnection.tenant_id == ctx.tenant_id,
                IntegrationConnection.owner_membership_id == ctx.membership_id,
                IntegrationConnection.kind == "microsoft",
                IntegrationConnection.status.in_(("active", "error")),
            )
        )
    ).scalar_one_or_none()


async def save_microsoft(
    session: AsyncSession,
    ctx: TenantContext,
    box: SecretBox,
    *,
    account: str,
    tokens: dict[str, Any],
) -> IntegrationConnection:
    if ctx.is_child:
        raise PermissionDeniedError("Children can't connect accounts.")
    connection = await microsoft_connection(session, ctx)
    if connection is None:
        connection = IntegrationConnection(
            id=uuid.uuid4(),
            tenant_id=ctx.tenant_id,
            owner_membership_id=ctx.membership_id,
            visibility="private",
            kind="microsoft",
            display_name="Microsoft",
            created_by_membership_id=ctx.membership_id,
        )
        session.add(connection)
    event_cache.forget_tenant(ctx.tenant_id)  # reconnecting may change calendars
    # Reconnecting the same account (e.g. after a new secret) keeps its settings: family
    # inbox scanning, the default calendar. A different account starts afresh.
    previous: dict[str, Any] = connection.config or {}
    same_account = previous.get("account") == account
    connection.config = {**previous, "account": account} if same_account else {"account": account}
    if not same_account:
        await session.execute(
            update(InboxSource)
            .where(InboxSource.connection_id == connection.id)
            .values(enabled=False, name=f"Microsoft ({account})"[:200])
        )
    connection.display_name = f"Microsoft ({account})"[:120]
    connection.secret_ciphertext = box.seal(ctx.tenant_id, connection.id, tokens)
    connection.status, connection.last_error = "active", None
    await session.flush()
    await record(
        session,
        ctx,
        "integration.connected",
        resource_type="integration",
        resource_id=connection.id,
        metadata={"kind": "microsoft"},
    )
    return connection


async def add_account(
    session: AsyncSession,
    ctx: TenantContext,
    box: SecretBox,
    *,
    kind: str,
    display_name: str,
    config: dict[str, Any],
    secret: dict[str, Any],
) -> IntegrationConnection:
    """A personal account with a password (CalDAV calendar, IMAP/SMTP email). The caller
    has already checked that the credentials work."""
    if ctx.is_child:
        raise PermissionDeniedError("Children can't connect accounts.")
    require(ctx, P.CALENDAR_READ if kind == "caldav" else P.EMAIL_READ)
    connection_id = uuid.uuid4()
    connection = IntegrationConnection(
        id=connection_id,
        tenant_id=ctx.tenant_id,
        owner_membership_id=ctx.membership_id,
        visibility="private",
        kind=kind,
        display_name=display_name.strip()[:120],
        config=config,
        secret_ciphertext=box.seal(ctx.tenant_id, connection_id, secret),
        created_by_membership_id=ctx.membership_id,
    )
    session.add(connection)
    event_cache.forget_tenant(ctx.tenant_id)
    await session.flush()
    await record(
        session,
        ctx,
        "integration.connected",
        resource_type="integration",
        resource_id=connection_id,
        metadata={"kind": kind},
    )
    return connection


def own_accounts(
    connections: list[IntegrationConnection], ctx: TenantContext
) -> list[IntegrationConnection]:
    """Only the member's own: a personal account is never used on someone else's behalf."""
    return [c for c in connections if c.owner_membership_id == ctx.membership_id]


async def google_connection(
    session: AsyncSession, ctx: TenantContext
) -> IntegrationConnection | None:
    """The member's own Google connection (always personal)."""
    return (
        await session.execute(
            select(IntegrationConnection).where(
                IntegrationConnection.tenant_id == ctx.tenant_id,
                IntegrationConnection.owner_membership_id == ctx.membership_id,
                IntegrationConnection.kind == "google",
                IntegrationConnection.status.in_(("active", "error")),
            )
        )
    ).scalar_one_or_none()


async def save_google(
    session: AsyncSession,
    ctx: TenantContext,
    box: SecretBox,
    *,
    account: str,
    tokens: dict[str, Any],
    calendars: list[dict[str, str]],
) -> IntegrationConnection:
    if ctx.is_child:
        raise PermissionDeniedError("Children can't connect accounts.")
    connection = await google_connection(session, ctx)
    if connection is None:
        connection = IntegrationConnection(
            id=uuid.uuid4(),
            tenant_id=ctx.tenant_id,
            owner_membership_id=ctx.membership_id,
            visibility="private",
            kind="google",
            display_name="Google",
            created_by_membership_id=ctx.membership_id,
        )
        session.add(connection)
    event_cache.forget_tenant(ctx.tenant_id)  # reconnecting may change calendars
    # Reconnecting the same account keeps its settings (the default calendar).
    previous: dict[str, Any] = connection.config or {}
    kept = previous if previous.get("account") == account else {}
    connection.config = {**kept, "account": account, "calendars": calendars}
    connection.display_name = f"Google ({account})"[:120]
    connection.secret_ciphertext = box.seal(ctx.tenant_id, connection.id, tokens)
    connection.status, connection.last_error = "active", None
    await session.flush()
    await record(
        session,
        ctx,
        "integration.connected",
        resource_type="integration",
        resource_id=connection.id,
        metadata={"kind": "google"},
    )
    return connection
