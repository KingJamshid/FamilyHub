"""Tenant provisioning, membership, role and guardian management.

Privilege-escalation rules (enforced here, never in the UI):

* nobody can change their own role or remove themselves through member management;
* a role can only be assigned, created or edited if its permissions are a subset of the
  actor's own permissions;
* only an owner can assign an owner role or change/remove another owner;
* a tenant can never be left without an active owner;
* guardian relationships are explicit, need `guardians.manage`, and link a non-child
  member to a member whose role is a child role.
"""

import re
import secrets
import uuid
from dataclasses import dataclass
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError, ConflictError, NotFoundError, PermissionDeniedError
from app.audit.service import record
from app.auth.service import set_active_tenant
from app.database.entities import (
    GuardianRelationship,
    Permission,
    Role,
    RolePermission,
    RoleTemplate,
    RoleTemplatePermission,
    Tenant,
    TenantMembership,
    User,
    Vault,
)
from app.database.session import set_rls_context
from app.tenancy.catalogue import TENANT_TYPES, P, owner_template_key
from app.tenancy.context import TenantContext, UserContext
from app.tenancy.permissions import require

TENANT_VAULT_NAMES = {
    "family": "Family",
    "couple": "Shared",
    "individual": "Shared",
    "business": "Company",
}


class InvalidRequestError(AppError):
    code = "INVALID_REQUEST"


@dataclass(frozen=True, slots=True)
class MembershipSummary:
    membership_id: uuid.UUID
    tenant_id: uuid.UUID
    tenant_name: str
    tenant_type: str
    role_key: str
    role_name: str


@dataclass(frozen=True, slots=True)
class MemberRow:
    membership_id: uuid.UUID
    user_id: uuid.UUID
    display_name: str
    email: str | None
    role_id: uuid.UUID
    role_key: str
    role_name: str
    is_owner: bool
    is_child: bool
    status: str


@dataclass(frozen=True, slots=True)
class RoleRow:
    role: Role
    permissions: frozenset[str]


def validate_timezone(name: str | None) -> None:
    if name is None:
        return
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise InvalidRequestError("Unknown time zone.") from exc


def _slugify(name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60] or "tenant"
    return f"{base}-{secrets.token_hex(3)}"


# --- Provisioning -------------------------------------------------------------------


async def provision_tenant(
    session: AsyncSession,
    user: UserContext,
    *,
    name: str,
    tenant_type: str,
    timezone: str | None = None,
    locale: str | None = None,
) -> tuple[Tenant, TenantMembership]:
    if tenant_type not in TENANT_TYPES:
        raise InvalidRequestError("Unknown tenant type.")
    validate_timezone(timezone)

    tenant_id = uuid.uuid4()
    # The new tenant's ID is generated here and becomes the RLS context, so even
    # provisioning writes are checked by the tenant policies.
    await set_rls_context(session, user_id=user.user_id, tenant_id=tenant_id)

    tenant = Tenant(
        id=tenant_id,
        name=name.strip(),
        slug=_slugify(name),
        tenant_type=tenant_type,
        **({"timezone": timezone} if timezone else {}),
        **({"locale": locale} if locale else {}),
    )
    session.add(tenant)
    await session.flush()

    templates = (
        await session.execute(
            select(RoleTemplate)
            .where(RoleTemplate.tenant_types.contains([tenant_type]))
            .order_by(RoleTemplate.sort_order)
        )
    ).scalars()
    roles_by_key: dict[str, Role] = {}
    for template in templates:
        role = Role(
            tenant_id=tenant_id,
            key=template.key,
            display_name=template.display_name,
            description=template.description,
            is_system=True,
            is_owner=template.is_owner,
            is_child=template.is_child,
            sort_order=template.sort_order,
        )
        session.add(role)
        roles_by_key[template.key] = role
    await session.flush()
    template_permissions = (
        await session.execute(
            select(RoleTemplatePermission).where(RoleTemplatePermission.role_key.in_(roles_by_key))
        )
    ).scalars()
    for tp in template_permissions:
        session.add(
            RolePermission(
                tenant_id=tenant_id,
                role_id=roles_by_key[tp.role_key].id,
                permission_key=tp.permission_key,
            )
        )

    owner_role = roles_by_key[owner_template_key(tenant_type)]
    membership = TenantMembership(tenant_id=tenant_id, user_id=user.user_id, role_id=owner_role.id)
    session.add(membership)
    await session.flush()
    await set_rls_context(
        session, user_id=user.user_id, tenant_id=tenant_id, membership_id=membership.id
    )

    session.add(
        Vault(
            tenant_id=tenant_id,
            name=TENANT_VAULT_NAMES.get(tenant_type, "Shared"),
            vault_type="tenant",
            visibility="family_shared",
            created_by_user_id=user.user_id,
        )
    )
    await create_personal_vault(session, tenant_id, membership.id, user.user_id, is_child=False)
    await session.flush()

    await set_active_tenant(session, user, tenant_id)
    ctx = await _owner_context(session, user, tenant, membership, owner_role)
    await record(
        session,
        ctx,
        "tenant.created",
        resource_type="tenant",
        resource_id=tenant_id,
        metadata={"tenant_type": tenant_type},
    )
    return tenant, membership


async def create_personal_vault(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    membership_id: uuid.UUID,
    created_by: uuid.UUID,
    *,
    is_child: bool,
) -> None:
    # Child vaults are visible to linked guardians by default (BUILD_SPEC §68.4).
    # Plain INSERT without RETURNING: when an admin adds a member, RLS correctly stops
    # the admin from reading back the new member's private vault.
    await session.execute(
        insert(Vault).values(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            name="Personal",
            vault_type="personal",
            owner_membership_id=membership_id,
            visibility="guardians" if is_child else "private",
            created_by_user_id=created_by,
        )
    )


async def _owner_context(
    session: AsyncSession,
    user: UserContext,
    tenant: Tenant,
    membership: TenantMembership,
    role: Role,
) -> TenantContext:
    permissions = frozenset(
        (
            await session.execute(
                select(RolePermission.permission_key).where(RolePermission.role_id == role.id)
            )
        ).scalars()
    )
    return TenantContext(
        tenant_id=tenant.id,
        tenant_type=tenant.tenant_type,
        user_id=user.user_id,
        membership_id=membership.id,
        session_id=user.session_id,
        role_id=role.id,
        role_key=role.key,
        is_owner=role.is_owner,
        is_child=role.is_child,
        permissions=permissions,
        request_id=user.request_id,
    )


# --- Memberships --------------------------------------------------------------------


async def list_my_memberships(session: AsyncSession, user: UserContext) -> list[MembershipSummary]:
    rows = await session.execute(
        select(TenantMembership, Tenant, Role)
        .join(Tenant, Tenant.id == TenantMembership.tenant_id)
        .join(Role, Role.id == TenantMembership.role_id)
        .where(
            TenantMembership.user_id == user.user_id,
            TenantMembership.status == "active",
            Tenant.status == "active",
        )
        .order_by(Tenant.name)
    )
    return [
        MembershipSummary(
            membership_id=m.id,
            tenant_id=t.id,
            tenant_name=t.name,
            tenant_type=t.tenant_type,
            role_key=r.key,
            role_name=r.display_name,
        )
        for m, t, r in rows
    ]


async def list_members(session: AsyncSession, ctx: TenantContext) -> list[MemberRow]:
    require(ctx, P.USERS_READ)
    rows = await session.execute(
        select(TenantMembership, User, Role)
        .join(User, User.id == TenantMembership.user_id)
        .join(Role, Role.id == TenantMembership.role_id)
        .where(
            TenantMembership.tenant_id == ctx.tenant_id,
            TenantMembership.status != "removed",
            TenantMembership.is_screen.is_(False),  # screens are listed under Screens
        )
        .order_by(Role.sort_order, User.display_name)
    )
    show_email = ctx.has(P.USERS_MANAGE)
    return [
        MemberRow(
            membership_id=m.id,
            user_id=u.id,
            display_name=u.display_name,
            email=u.email if (show_email or u.id == ctx.user_id) else None,
            role_id=r.id,
            role_key=r.key,
            role_name=r.display_name,
            is_owner=r.is_owner,
            is_child=r.is_child,
            status=m.status,
        )
        for m, u, r in rows
    ]


async def get_membership(
    session: AsyncSession, ctx: TenantContext, membership_id: uuid.UUID
) -> tuple[TenantMembership, Role]:
    row = (
        await session.execute(
            select(TenantMembership, Role)
            .join(Role, Role.id == TenantMembership.role_id)
            .where(
                TenantMembership.id == membership_id,
                TenantMembership.tenant_id == ctx.tenant_id,
                TenantMembership.status != "removed",
            )
        )
    ).one_or_none()
    if row is None:
        raise NotFoundError
    membership, role = row
    return membership, role


async def get_role(session: AsyncSession, ctx: TenantContext, role_id: uuid.UUID) -> RoleRow:
    role = (
        await session.execute(
            select(Role).where(Role.id == role_id, Role.tenant_id == ctx.tenant_id)
        )
    ).scalar_one_or_none()
    if role is None:
        raise NotFoundError
    return RoleRow(role, await role_permissions(session, role.id))


async def role_permissions(session: AsyncSession, role_id: uuid.UUID) -> frozenset[str]:
    return frozenset(
        (
            await session.execute(
                select(RolePermission.permission_key).where(RolePermission.role_id == role_id)
            )
        ).scalars()
    )


async def _active_owner_count(session: AsyncSession, ctx: TenantContext) -> int:
    return (
        await session.execute(
            select(func.count())
            .select_from(TenantMembership)
            .join(Role, Role.id == TenantMembership.role_id)
            .where(
                TenantMembership.tenant_id == ctx.tenant_id,
                TenantMembership.status == "active",
                Role.is_owner.is_(True),
            )
        )
    ).scalar_one()


def assert_can_grant(ctx: TenantContext, role: Role, permissions: frozenset[str]) -> None:
    if role.is_owner and not ctx.is_owner:
        raise PermissionDeniedError
    if not permissions <= ctx.permissions:
        raise PermissionDeniedError


async def add_member(
    session: AsyncSession, ctx: TenantContext, *, user_id: uuid.UUID, role_id: uuid.UUID
) -> TenantMembership:
    """Add an existing platform user to the tenant.

    Used by invitation / child-account flows (Phase 2) and by tests; not exposed directly.
    """
    require(ctx, P.USERS_MANAGE)
    target_role = await get_role(session, ctx, role_id)
    assert_can_grant(ctx, target_role.role, target_role.permissions)
    membership = TenantMembership(tenant_id=ctx.tenant_id, user_id=user_id, role_id=role_id)
    session.add(membership)
    try:
        await session.flush()
    except IntegrityError as exc:
        raise ConflictError("This user is already a member.") from exc
    await create_personal_vault(
        session, ctx.tenant_id, membership.id, ctx.user_id, is_child=target_role.role.is_child
    )
    await record(
        session,
        ctx,
        "membership.added",
        resource_type="membership",
        resource_id=membership.id,
        metadata={"role": target_role.role.key},
    )
    return membership


async def change_member_role(
    session: AsyncSession, ctx: TenantContext, membership_id: uuid.UUID, role_id: uuid.UUID
) -> None:
    require(ctx, P.USERS_MANAGE)
    if membership_id == ctx.membership_id:
        raise PermissionDeniedError("You cannot change your own role.")
    membership, current_role = await get_membership(session, ctx, membership_id)
    new_role = await get_role(session, ctx, role_id)
    if current_role.is_owner and not ctx.is_owner:
        raise PermissionDeniedError
    assert_can_grant(ctx, new_role.role, new_role.permissions)
    if (
        current_role.is_owner
        and not new_role.role.is_owner
        and await _active_owner_count(session, ctx) <= 1
    ):
        raise ConflictError("A tenant must keep at least one owner.")
    membership.role_id = new_role.role.id
    await record(
        session,
        ctx,
        "membership.role_changed",
        resource_type="membership",
        resource_id=membership.id,
        metadata={"from": current_role.key, "to": new_role.role.key},
    )


async def remove_member(
    session: AsyncSession, ctx: TenantContext, membership_id: uuid.UUID
) -> None:
    require(ctx, P.USERS_MANAGE)
    if membership_id == ctx.membership_id:
        raise PermissionDeniedError("You cannot remove yourself.")
    membership, role = await get_membership(session, ctx, membership_id)
    if role.is_owner:
        if not ctx.is_owner:
            raise PermissionDeniedError
        if await _active_owner_count(session, ctx) <= 1:
            raise ConflictError("A tenant must keep at least one owner.")
    membership.status = "removed"
    await session.execute(
        delete(GuardianRelationship).where(
            (GuardianRelationship.guardian_membership_id == membership.id)
            | (GuardianRelationship.child_membership_id == membership.id)
        )
    )
    await record(
        session, ctx, "membership.removed", resource_type="membership", resource_id=membership.id
    )


# --- Roles --------------------------------------------------------------------------


async def list_roles(session: AsyncSession, ctx: TenantContext) -> list[RoleRow]:
    require(ctx, P.USERS_READ)
    roles = (
        await session.execute(
            select(Role).where(Role.tenant_id == ctx.tenant_id).order_by(Role.sort_order, Role.key)
        )
    ).scalars()
    return [RoleRow(role, await role_permissions(session, role.id)) for role in roles]


async def list_permission_catalogue(session: AsyncSession) -> list[Permission]:
    return list(
        (await session.execute(select(Permission).order_by(Permission.category, Permission.key)))
        .scalars()
        .all()
    )


async def _validate_permission_keys(session: AsyncSession, keys: frozenset[str]) -> None:
    known = set((await session.execute(select(Permission.key))).scalars())
    if not keys <= known:
        raise InvalidRequestError("Unknown permission.")


async def create_role(
    session: AsyncSession,
    ctx: TenantContext,
    *,
    key: str,
    display_name: str,
    description: str,
    permissions: frozenset[str],
) -> RoleRow:
    require(ctx, P.ROLES_MANAGE)
    await _validate_permission_keys(session, permissions)
    if not permissions <= ctx.permissions:
        raise PermissionDeniedError
    role = Role(
        tenant_id=ctx.tenant_id,
        key=key,
        display_name=display_name,
        description=description,
        sort_order=100,
    )
    session.add(role)
    try:
        await session.flush()
    except IntegrityError as exc:
        raise ConflictError("A role with this key already exists.") from exc
    for permission in permissions:
        session.add(
            RolePermission(tenant_id=ctx.tenant_id, role_id=role.id, permission_key=permission)
        )
    await record(
        session,
        ctx,
        "role.created",
        resource_type="role",
        resource_id=role.id,
        metadata={"key": key, "permissions": sorted(permissions)},
    )
    return RoleRow(role, permissions)


async def update_role_permissions(
    session: AsyncSession, ctx: TenantContext, role_id: uuid.UUID, permissions: frozenset[str]
) -> RoleRow:
    require(ctx, P.ROLES_MANAGE)
    target = await get_role(session, ctx, role_id)
    if target.role.is_owner:
        raise PermissionDeniedError("Owner roles cannot be edited.")
    if target.role.id == ctx.role_id and not ctx.is_owner:
        raise PermissionDeniedError("You cannot edit your own role.")
    await _validate_permission_keys(session, permissions)
    # Adding or removing a permission the actor doesn't hold would let them shape
    # access beyond their own authority.
    if not (permissions | target.permissions) <= ctx.permissions:
        raise PermissionDeniedError
    await session.execute(delete(RolePermission).where(RolePermission.role_id == role_id))
    for permission in permissions:
        session.add(
            RolePermission(tenant_id=ctx.tenant_id, role_id=role_id, permission_key=permission)
        )
    await record(
        session,
        ctx,
        "role.permissions_changed",
        resource_type="role",
        resource_id=role_id,
        metadata={
            "added": sorted(permissions - target.permissions),
            "removed": sorted(target.permissions - permissions),
        },
    )
    return RoleRow(target.role, permissions)


# --- Tenant settings ----------------------------------------------------------------


async def get_current_tenant(session: AsyncSession, ctx: TenantContext) -> Tenant:
    require(ctx, P.TENANT_READ)
    return (await session.execute(select(Tenant).where(Tenant.id == ctx.tenant_id))).scalar_one()


async def update_current_tenant(
    session: AsyncSession, ctx: TenantContext, changes: dict[str, str]
) -> Tenant:
    require(ctx, P.TENANT_MANAGE)
    allowed = {"name", "timezone", "locale", "currency", "assistant_name"}
    validate_timezone(changes.get("timezone"))
    tenant = await get_current_tenant(session, ctx)
    for field_name, value in changes.items():
        if field_name in allowed:
            setattr(tenant, field_name, value)
    await record(
        session,
        ctx,
        "tenant.updated",
        resource_type="tenant",
        resource_id=tenant.id,
        metadata={"fields": sorted(changes)},
    )
    return tenant


async def set_family_timezone(
    session: AsyncSession, ctx: TenantContext, timezone: str, *, everyone: bool
) -> Tenant:
    """The family's time zone and, with `everyone`, each member's own (children and the
    screens in the house included), so every reminder and time is local."""
    require(ctx, P.TENANT_MANAGE)
    validate_timezone(timezone)
    tenant = await get_current_tenant(session, ctx)
    tenant.timezone = timezone
    changed = 0
    if everyone:
        users = (
            await session.execute(
                select(TenantMembership.user_id).where(
                    TenantMembership.tenant_id == ctx.tenant_id,
                    TenantMembership.status == "active",
                )
            )
        ).scalars()
        for user_id in list(users):
            # A user row is its owner's: take each member's identity to change theirs.
            await set_rls_context(
                session, user_id=user_id, tenant_id=ctx.tenant_id, membership_id=ctx.membership_id
            )
            try:
                result = await session.execute(
                    update(User).where(User.id == user_id).values(timezone=timezone)
                )
                changed += result.rowcount or 0  # type: ignore[attr-defined]
            finally:
                await set_rls_context(
                    session,
                    user_id=ctx.user_id,
                    tenant_id=ctx.tenant_id,
                    membership_id=ctx.membership_id,
                )
    await record(
        session,
        ctx,
        "tenant.timezone_set",
        resource_type="tenant",
        resource_id=tenant.id,
        metadata={"timezone": timezone, "members": changed},
    )
    return tenant


# --- Guardians ----------------------------------------------------------------------


async def list_guardians(session: AsyncSession, ctx: TenantContext) -> list[GuardianRelationship]:
    require(ctx, P.USERS_READ)
    screens = select(TenantMembership.id).where(
        TenantMembership.tenant_id == ctx.tenant_id, TenantMembership.is_screen.is_(True)
    )
    query = select(GuardianRelationship).where(
        GuardianRelationship.tenant_id == ctx.tenant_id,
        # A screen looks after every child; it's listed under Screens, not as a guardian.
        GuardianRelationship.guardian_membership_id.not_in(screens),
    )
    if not ctx.has(P.GUARDIANS_MANAGE):
        # Members only see relationships they are part of.
        query = query.where(
            (GuardianRelationship.guardian_membership_id == ctx.membership_id)
            | (GuardianRelationship.child_membership_id == ctx.membership_id)
        )
    return list((await session.execute(query)).scalars().all())


async def add_guardian(
    session: AsyncSession,
    ctx: TenantContext,
    *,
    guardian_membership_id: uuid.UUID,
    child_membership_id: uuid.UUID,
) -> GuardianRelationship:
    require(ctx, P.GUARDIANS_MANAGE)
    guardian, guardian_role = await get_membership(session, ctx, guardian_membership_id)
    child, child_role = await get_membership(session, ctx, child_membership_id)
    if guardian.status != "active" or child.status != "active":
        raise InvalidRequestError("Both members must be active.")
    if not child_role.is_child or guardian_role.is_child:
        raise InvalidRequestError(
            "A guardian must be an adult member and the child a child member."
        )
    relationship = GuardianRelationship(
        tenant_id=ctx.tenant_id,
        guardian_membership_id=guardian.id,
        child_membership_id=child.id,
        created_by_user_id=ctx.user_id,
    )
    session.add(relationship)
    try:
        await session.flush()
    except IntegrityError as exc:
        raise ConflictError("This guardian relationship already exists.") from exc
    await record(
        session,
        ctx,
        "guardian.added",
        resource_type="guardian_relationship",
        resource_id=relationship.id,
        metadata={"guardian": str(guardian.id), "child": str(child.id)},
    )
    return relationship


async def remove_guardian(
    session: AsyncSession, ctx: TenantContext, relationship_id: uuid.UUID
) -> None:
    require(ctx, P.GUARDIANS_MANAGE)
    relationship = (
        await session.execute(
            select(GuardianRelationship).where(
                GuardianRelationship.id == relationship_id,
                GuardianRelationship.tenant_id == ctx.tenant_id,
            )
        )
    ).scalar_one_or_none()
    if relationship is None:
        raise NotFoundError
    await session.delete(relationship)
    await record(
        session,
        ctx,
        "guardian.removed",
        resource_type="guardian_relationship",
        resource_id=relationship_id,
        metadata={
            "guardian": str(relationship.guardian_membership_id),
            "child": str(relationship.child_membership_id),
        },
    )
