"""Central intra-tenant access policy.

These SQL clauses are the single definition of who may read or write a vault. Every
vault/object query (and, from Phase 3, vector retrieval) composes them, so filtering
happens in the database *before* anything is returned or passed to a model.

PostgreSQL RLS independently enforces tenant isolation and personal-vault privacy as
defence in depth; this layer adds permission-aware rules on top.
"""

from sqlalchemy import ColumnElement, and_, exists, false, or_, select

from app.database.entities import Vault, VaultMember
from app.tenancy.catalogue import P
from app.tenancy.context import TenantContext


def _is_vault_member(ctx: TenantContext, levels: tuple[str, ...]) -> ColumnElement[bool]:
    return exists(
        select(VaultMember.vault_id).where(
            VaultMember.vault_id == Vault.id,
            VaultMember.membership_id == ctx.membership_id,
            VaultMember.access_level.in_(levels),
        )
    )


def vault_read_clause(ctx: TenantContext) -> ColumnElement[bool]:
    rules: list[ColumnElement[bool]] = []
    if ctx.has(P.VAULT_PERSONAL_READ):
        rules.append(Vault.owner_membership_id == ctx.membership_id)
    if ctx.has(P.VAULT_FAMILY_READ):
        rules.append(Vault.visibility == "family_shared")
    if ctx.has(P.TENANT_MANAGE):
        rules.append(Vault.visibility == "tenant_admin")
    if ctx.guardian_of:
        # Explicit, stored guardian relationships only (never inferred from a role).
        rules.append(
            and_(
                Vault.visibility == "guardians",
                Vault.owner_membership_id.in_(ctx.guardian_of),
            )
        )
    rules.append(
        and_(
            Vault.visibility == "shared_with_users",
            _is_vault_member(ctx, ("read", "write", "admin")),
        )
    )
    return and_(
        Vault.tenant_id == ctx.tenant_id,
        Vault.archived_at.is_(None),
        or_(*rules) if rules else false(),
    )


def vault_write_clause(ctx: TenantContext) -> ColumnElement[bool]:
    rules: list[ColumnElement[bool]] = []
    if ctx.has(P.VAULT_PERSONAL_WRITE):
        rules.append(Vault.owner_membership_id == ctx.membership_id)
    if ctx.has(P.VAULT_FAMILY_WRITE):
        rules.append(and_(Vault.vault_type == "tenant", Vault.visibility == "family_shared"))
    rules.append(
        and_(
            Vault.visibility == "shared_with_users",
            _is_vault_member(ctx, ("write", "admin")),
        )
    )
    return and_(vault_read_clause(ctx), or_(*rules))
