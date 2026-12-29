"""Schema-level guards. These fail CI if a future change weakens the database boundary.

Every table must be explicitly classified. A new table that is not listed here fails the
suite until someone decides (and reviews) how it is protected.
"""

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import AsyncEngine

import app.database.entities  # noqa: F401  # pyright: ignore[reportUnusedImport]
from app.database.base import Base
from app.tenancy.catalogue import PERMISSIONS, ROLE_TEMPLATES, TENANT_TYPES

pytestmark = pytest.mark.usefixtures("migrated")

# Tenant-owned: FORCE row-level security, with policies.
FORCED_RLS = {
    "tenants",
    "roles",
    "role_permissions",
    "tenant_memberships",
    "guardian_relationships",
    "vaults",
    "vault_members",
    "stored_objects",
    "audit_events",
    "jobs",
    "invitations",
    "task_lists",
    "task_list_members",
    "tasks",
    "task_events",
    "task_assignees",
    "screens",
    "reminders",
    "approvals",
    "conversations",
    "conversation_messages",
    "memories",
    "facts",
    "document_chunks",
    "usage_records",
    "integration_connections",
    "tool_executions",
    "tool_confirmations",
    "deliveries",
    "mcp_servers",
    "mcp_tools",
    "access_tokens",
    "tenant_ai_keys",
    "inbox_items",
    "inbox_messages",
    "inbox_sources",
    "tenant_oauth_apps",
    "week_plans",
    "file_shares",
    "file_share_files",
    "document_cards",
}
# User-scoped identity tables: RLS enabled (not forced; see migration 0001).
USER_RLS = {
    "users",
    "user_credentials",
    "auth_sessions",
    "refresh_tokens",
    "channel_identities",
    "push_subscriptions",
}
# Global, read-only catalogue.
CATALOGUE = {"tenant_types", "permissions", "role_templates", "role_template_permissions"}
# Reviewed exceptions: no RLS, and why that is safe.
EXEMPT = {
    "login_attempts": "throttling data; keyed hash of identifier only, no tenant data",
    "job_queue": "scheduling index with identifiers only; payloads live in RLS-protected jobs",
    "access_codes": "keyed hashes of single-use codes plus identifiers; read before tenant context",
    "screen_pairings": "keyed hashes of a screen's code and secret plus identifiers; read before"
    " anyone is signed in",
    "alembic_version": "migration bookkeeping",
    "inbound_receipts": "provider message ids for de-duplicating webhooks; no content",
    "channel_link_attempts": "throttling data; hash of channel and address only",
    "whatsapp_bridges": (
        "RLS enabled per family but not forced, so Jarvis's SECURITY DEFINER list can start"
        " every family's bridge; secrets are sealed per tenant (migration 0017)"
    ),
}


async def _tables(owner_engine: AsyncEngine) -> dict[str, tuple[bool, bool]]:
    async with owner_engine.connect() as conn:
        rows = await conn.execute(
            text(
                "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity FROM pg_class c"
                " JOIN pg_namespace n ON n.oid = c.relnamespace"
                " WHERE n.nspname = 'public' AND c.relkind = 'r'"
            )
        )
        return {r.relname: (r.relrowsecurity, r.relforcerowsecurity) for r in rows}


async def test_every_table_is_classified(owner_engine: AsyncEngine) -> None:
    tables = set(await _tables(owner_engine))
    classified = FORCED_RLS | USER_RLS | CATALOGUE | set(EXEMPT)
    assert tables - classified == set(), "unclassified tables: add them to a protection set"
    assert classified - tables == set(), "classified tables that no longer exist"


async def test_every_tenant_scoped_table_forces_rls(owner_engine: AsyncEngine) -> None:
    async with owner_engine.connect() as conn:
        with_tenant_id = set(
            (
                await conn.execute(
                    text(
                        "SELECT table_name FROM information_schema.columns"
                        " WHERE table_schema = 'public' AND column_name = 'tenant_id'"
                    )
                )
            ).scalars()
        )
    assert with_tenant_id - set(EXEMPT) <= FORCED_RLS
    tables = await _tables(owner_engine)
    for name in FORCED_RLS:
        enabled, forced = tables[name]
        assert enabled and forced, f"{name} must ENABLE and FORCE row level security"
    for name in USER_RLS:
        assert tables[name][0], f"{name} must ENABLE row level security"


async def test_every_rls_table_has_policies(owner_engine: AsyncEngine) -> None:
    async with owner_engine.connect() as conn:
        with_policies = set(
            (
                await conn.execute(
                    text("SELECT DISTINCT tablename FROM pg_policies WHERE schemaname = 'public'")
                )
            ).scalars()
        )
    assert with_policies >= FORCED_RLS | USER_RLS


async def test_app_role_cannot_bypass_rls_or_administer(owner_engine: AsyncEngine) -> None:
    async with owner_engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb"
                    " FROM pg_roles WHERE rolname = 'jarvis_app'"
                )
            )
        ).one()
        can_create = (
            await conn.execute(
                text("SELECT has_schema_privilege('jarvis_app', 'public', 'CREATE')")
            )
        ).scalar_one()
    assert not any(row)
    assert not can_create


async def test_audit_log_is_append_only_for_app_role(owner_engine: AsyncEngine) -> None:
    async with owner_engine.connect() as conn:
        privileges = {
            p: (
                await conn.execute(
                    text(f"SELECT has_table_privilege('jarvis_app', 'audit_events', '{p}')")
                )
            ).scalar_one()
            for p in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE")
        }
    assert privileges == {
        "SELECT": True,
        "INSERT": True,
        "UPDATE": False,
        "DELETE": False,
        "TRUNCATE": False,
    }


async def test_app_role_can_only_read_migration_version(owner_engine: AsyncEngine) -> None:
    async with owner_engine.connect() as conn:
        privileges = {
            p: (
                await conn.execute(
                    text(f"SELECT has_table_privilege('jarvis_app', 'alembic_version', '{p}')")
                )
            ).scalar_one()
            for p in ("SELECT", "INSERT", "UPDATE", "DELETE")
        }
    assert privileges == {"SELECT": True, "INSERT": False, "UPDATE": False, "DELETE": False}


async def test_readiness_checks_pass_as_app_role(app_engine: AsyncEngine) -> None:
    from app.diagnostics import CheckStatus, readiness_checks

    results = await readiness_checks(app_engine)
    assert {r.name: r.status for r in results} == {
        "PostgreSQL": CheckStatus.OK,
        "Database migrations": CheckStatus.OK,
    }


async def test_app_role_cannot_change_own_user_status(owner_engine: AsyncEngine) -> None:
    async with owner_engine.connect() as conn:
        can_update_status = (
            await conn.execute(
                text("SELECT has_column_privilege('jarvis_app', 'users', 'status', 'UPDATE')")
            )
        ).scalar_one()
    assert can_update_status is False


async def test_catalogue_in_database_matches_code(owner_engine: AsyncEngine) -> None:
    async with owner_engine.connect() as conn:
        types = set((await conn.execute(text("SELECT key FROM tenant_types"))).scalars())
        permissions = set((await conn.execute(text("SELECT key FROM permissions"))).scalars())
        template_permissions = {
            (r.role_key, r.permission_key)
            for r in await conn.execute(
                text("SELECT role_key, permission_key FROM role_template_permissions")
            )
        }
    assert types == set(TENANT_TYPES)
    assert permissions == set(PERMISSIONS)
    assert template_permissions == {(t.key, p) for t in ROLE_TEMPLATES for p in t.permissions}


async def test_orm_models_match_migrated_schema(owner_engine: AsyncEngine) -> None:
    def _diff(conn: Connection) -> list[object]:
        context = MigrationContext.configure(conn)
        return list(compare_metadata(context, Base.metadata))

    async with owner_engine.connect() as conn:
        diff = await conn.run_sync(_diff)
    assert diff == [], f"ORM and migrations disagree: {diff}"


async def test_context_functions_fail_closed(app_engine: AsyncEngine) -> None:
    async with app_engine.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT app_current_user(), app_current_tenant(), app_current_membership()")
            )
        ).one()
    assert tuple(row) == (None, None, None)


def test_exemptions_are_documented() -> None:
    assert all(reason.strip() for reason in EXEMPT.values())
