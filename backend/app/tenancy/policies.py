"""Central intra-tenant access policy.

These SQL clauses are the single definition of who may read or write a vault. Every
vault/object query (and, from Phase 3, vector retrieval) composes them, so filtering
happens in the database *before* anything is returned or passed to a model.

PostgreSQL RLS independently enforces tenant isolation and personal-vault privacy as
defence in depth; this layer adds permission-aware rules on top.
"""

from sqlalchemy import ColumnElement, and_, exists, false, func, or_, select

from app.database.entities import (
    Fact,
    Memory,
    Task,
    TaskAssignee,
    TaskList,
    TaskListMember,
    Vault,
    VaultMember,
)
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


# --- Task lists and tasks -----------------------------------------------------------


def _is_list_member(ctx: TenantContext, levels: tuple[str, ...]) -> ColumnElement[bool]:
    return exists(
        select(TaskListMember.task_list_id).where(
            TaskListMember.task_list_id == TaskList.id,
            TaskListMember.membership_id == ctx.membership_id,
            TaskListMember.access_level.in_(levels),
        )
    )


def task_list_read_clause(ctx: TenantContext) -> ColumnElement[bool]:
    rules: list[ColumnElement[bool]] = [TaskList.owner_membership_id == ctx.membership_id]
    if ctx.has(P.TASKS_FAMILY_READ):
        rules.append(TaskList.visibility == "family_shared")
    if ctx.has(P.TENANT_MANAGE):
        rules.append(TaskList.visibility == "tenant_admin")
    if ctx.guardian_of:
        rules.append(
            and_(
                TaskList.visibility == "guardians",
                TaskList.owner_membership_id.in_(ctx.guardian_of),
            )
        )
    rules.append(
        and_(
            TaskList.visibility == "shared_with_users",
            _is_list_member(ctx, ("read", "write", "admin")),
        )
    )
    return and_(TaskList.tenant_id == ctx.tenant_id, TaskList.archived_at.is_(None), or_(*rules))


def task_list_write_clause(ctx: TenantContext) -> ColumnElement[bool]:
    rules: list[ColumnElement[bool]] = []
    if ctx.has(P.TASKS_PERSONAL_WRITE):
        rules.append(TaskList.owner_membership_id == ctx.membership_id)
    if ctx.has(P.TASKS_FAMILY_WRITE):
        rules.append(TaskList.visibility == "family_shared")
    if ctx.guardian_of:
        # Guardians can add tasks to (and manage) their children's lists.
        rules.append(
            and_(
                TaskList.visibility == "guardians",
                TaskList.owner_membership_id.in_(ctx.guardian_of),
            )
        )
    rules.append(
        and_(TaskList.visibility == "shared_with_users", _is_list_member(ctx, ("write", "admin")))
    )
    return and_(task_list_read_clause(ctx), or_(*rules))


def task_read_clause(ctx: TenantContext) -> ColumnElement[bool]:
    """Visible list, or assigned to me, or assigned to a child I am guardian of."""
    # correlate_except: this subquery scans its own task_lists (callers often join it too)
    # and links only to the outer task.
    visible_list = exists(
        select(TaskList.id)
        .where(TaskList.id == Task.task_list_id, task_list_read_clause(ctx))
        .correlate_except(TaskList)
    )
    people = [ctx.membership_id, *ctx.guardian_of]
    rules: list[ColumnElement[bool]] = [
        visible_list,
        Task.assignee_membership_id.in_(people),
        # One of its several people (TaskAssignee).
        exists(
            select(TaskAssignee.task_id).where(
                TaskAssignee.task_id == Task.id, TaskAssignee.membership_id.in_(people)
            )
        ),
    ]
    return and_(Task.tenant_id == ctx.tenant_id, or_(*rules))


# --- Memories and facts -------------------------------------------------------------


def _knowledge_read(ctx: TenantContext, model: type[Memory] | type[Fact]) -> ColumnElement[bool]:
    rules: list[ColumnElement[bool]] = []
    if ctx.has(P.MEMORY_PERSONAL_READ):
        rules.append(model.owner_membership_id == ctx.membership_id)
    if ctx.has(P.MEMORY_FAMILY_READ):
        rules.append(model.visibility == "family_shared")
    if ctx.guardian_of:
        rules.append(
            and_(model.visibility == "guardians", model.owner_membership_id.in_(ctx.guardian_of))
        )
    return and_(model.tenant_id == ctx.tenant_id, or_(*rules) if rules else false())


def memory_read_clause(ctx: TenantContext) -> ColumnElement[bool]:
    """Active, unexpired memories this member may see. Applied before any retrieval."""
    return and_(
        _knowledge_read(ctx, Memory),
        Memory.status == "active",
        or_(Memory.expires_at.is_(None), Memory.expires_at > func.now()),
    )


def fact_read_clause(ctx: TenantContext) -> ColumnElement[bool]:
    return _knowledge_read(ctx, Fact)
