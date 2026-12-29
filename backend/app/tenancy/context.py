"""Immutable request identity, resolved and validated server-side.

`UserContext` identifies an authenticated user and session. `TenantContext` adds the
active tenant membership, role, permissions and guardian links. Both are frozen: once
built for a request, nothing (including the LLM later) can alter them.

Tenant context is never taken from the browser. The active tenant is stored on the
server-side session (set by /auth/switch-tenant after membership validation), and the
membership is re-checked against the database on every request.
"""

import uuid
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError
from app.database.entities import (
    GuardianRelationship,
    Role,
    RolePermission,
    Tenant,
    TenantMembership,
)
from app.database.session import set_rls_context


class TenantNotSelectedError(AppError):
    status_code = 403
    code = "TENANT_NOT_SELECTED"
    message = "Select a tenant before using this resource."


@dataclass(frozen=True, slots=True)
class UserContext:
    user_id: uuid.UUID
    # None for background jobs, which run without an interactive session.
    session_id: uuid.UUID | None
    active_tenant_id: uuid.UUID | None = None
    request_id: str | None = None


@dataclass(frozen=True, slots=True)
class TenantContext:
    tenant_id: uuid.UUID
    tenant_type: str
    user_id: uuid.UUID
    membership_id: uuid.UUID
    session_id: uuid.UUID | None
    role_id: uuid.UUID
    role_key: str
    is_owner: bool
    is_child: bool
    permissions: frozenset[str] = field(default_factory=frozenset[str])
    # Child memberships this member is an explicit, stored guardian of.
    guardian_of: frozenset[uuid.UUID] = field(default_factory=frozenset[uuid.UUID])
    request_id: str | None = None
    # A screen in the house (its own hidden member), not one of the family's people.
    is_screen: bool = False

    def has(self, permission: str) -> bool:
        return permission in self.permissions


async def resolve_tenant_context(
    session: AsyncSession,
    user: UserContext,
    tenant_id: uuid.UUID | None,
) -> TenantContext | None:
    """Validate an active membership for `user` in `tenant_id` and build the context.

    Returns None if the user has no active membership there (callers decide whether that
    is an error). On success the transaction's RLS context is set to the tenant.
    """
    if tenant_id is None:
        return None
    # Only the user identity is known yet; RLS allows reading one's own memberships.
    await set_rls_context(session, user_id=user.user_id)
    membership = (
        await session.execute(
            select(TenantMembership).where(
                TenantMembership.tenant_id == tenant_id,
                TenantMembership.user_id == user.user_id,
                TenantMembership.status == "active",
            )
        )
    ).scalar_one_or_none()
    if membership is None:
        return None

    await set_rls_context(
        session, user_id=user.user_id, tenant_id=tenant_id, membership_id=membership.id
    )
    tenant = (
        await session.execute(select(Tenant).where(Tenant.id == tenant_id))
    ).scalar_one_or_none()
    if tenant is None or tenant.status != "active":
        await set_rls_context(session, user_id=user.user_id)
        return None

    role = (await session.execute(select(Role).where(Role.id == membership.role_id))).scalar_one()
    permissions = frozenset(
        (
            await session.execute(
                select(RolePermission.permission_key).where(RolePermission.role_id == role.id)
            )
        ).scalars()
    )
    guardian_of = frozenset(
        (
            await session.execute(
                select(GuardianRelationship.child_membership_id).where(
                    GuardianRelationship.guardian_membership_id == membership.id
                )
            )
        ).scalars()
    )
    return TenantContext(
        tenant_id=tenant_id,
        tenant_type=tenant.tenant_type,
        user_id=user.user_id,
        membership_id=membership.id,
        session_id=user.session_id,
        role_id=role.id,
        role_key=role.key,
        is_owner=role.is_owner,
        is_child=role.is_child,
        permissions=permissions,
        guardian_of=guardian_of,
        request_id=user.request_id,
        is_screen=membership.is_screen,
    )
