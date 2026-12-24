"""Row-level security tested directly in SQL, bypassing every application-layer filter.

These prove the database itself enforces isolation even if application code forgets a
WHERE clause.
"""

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.database.session import set_rls_context, transaction
from tests.integration.test_schema_guards import FORCED_RLS
from tests.integration.world import Actor, World

TENANT_TABLES = sorted(FORCED_RLS - {"tenants"})


async def _count(engine: AsyncEngine, sql: str, actor: Actor | None = None) -> int:
    async with transaction(engine) as session:
        if actor is not None:
            await set_rls_context(
                session,
                user_id=actor.user_id,
                tenant_id=actor.tenant_id,
                membership_id=actor.membership_id,
            )
        return (await session.execute(text(sql))).scalar_one()


@pytest.mark.parametrize("table", sorted(FORCED_RLS))
async def test_no_context_sees_no_rows(
    world_ro: World, app_engine: AsyncEngine, table: str
) -> None:
    assert await _count(app_engine, f"SELECT count(*) FROM {table}") == 0


@pytest.mark.parametrize("table", ["users", "user_credentials", "auth_sessions", "refresh_tokens"])
async def test_no_context_sees_no_identity_rows(
    world_ro: World, app_engine: AsyncEngine, table: str
) -> None:
    assert await _count(app_engine, f"SELECT count(*) FROM {table}") == 0


@pytest.mark.parametrize("table", TENANT_TABLES)
async def test_tenant_context_sees_only_own_tenant(
    world_ro: World, app_engine: AsyncEngine, table: str
) -> None:
    foreign = await _count(
        app_engine,
        f"SELECT count(*) FROM {table} WHERE tenant_id <> '{world_ro.a.tenant_id}'",
        world_ro.alice,
    )
    assert foreign == 0


async def test_tenant_context_sees_only_own_tenant_row(
    world_ro: World, app_engine: AsyncEngine
) -> None:
    ids = await _count(
        app_engine,
        f"SELECT count(*) FROM tenants WHERE id = '{world_ro.b.tenant_id}'",
        world_ro.alice,
    )
    assert ids == 0


async def test_insert_without_context_is_rejected(app_engine: AsyncEngine, world_ro: World) -> None:
    with pytest.raises(DBAPIError, match="row-level security"):
        async with transaction(app_engine) as session:
            await session.execute(
                text(
                    "INSERT INTO tenants (id, name, slug, tenant_type)"
                    " VALUES (:id, 'x', :slug, 'family')"
                ),
                {"id": uuid.uuid4(), "slug": f"x-{uuid.uuid4().hex[:6]}"},
            )


async def test_cannot_write_rows_into_another_tenant(
    app_engine: AsyncEngine, world_ro: World
) -> None:
    alice = world_ro.alice
    with pytest.raises(DBAPIError, match="row-level security"):
        async with transaction(app_engine) as session:
            await set_rls_context(
                session,
                user_id=alice.user_id,
                tenant_id=alice.tenant_id,
                membership_id=alice.membership_id,
            )
            await session.execute(
                text(
                    "INSERT INTO roles (id, tenant_id, key, display_name)"
                    " VALUES (:id, :tenant, 'intruder', 'Intruder')"
                ),
                {"id": uuid.uuid4(), "tenant": world_ro.b.tenant_id},
            )


async def test_composite_foreign_keys_block_cross_tenant_references(
    app_engine: AsyncEngine, world_ro: World
) -> None:
    """Even inside its own tenant, a row cannot point at another tenant's member."""
    frank = world_ro.frank
    with pytest.raises(DBAPIError, match="foreign key"):
        async with transaction(app_engine) as session:
            await set_rls_context(
                session,
                user_id=frank.user_id,
                tenant_id=frank.tenant_id,
                membership_id=frank.membership_id,
            )
            await session.execute(
                text(
                    "INSERT INTO vault_members (tenant_id, vault_id, membership_id, access_level)"
                    " VALUES (:tenant, :vault, :foreign_member, 'read')"
                ),
                {
                    "tenant": frank.tenant_id,
                    "vault": world_ro.b.tenant_vault_id,
                    "foreign_member": world_ro.alice.membership_id,
                },
            )


async def test_rls_hides_other_members_private_vaults(
    app_engine: AsyncEngine, world_ro: World
) -> None:
    w = world_ro
    sql = "SELECT count(*) FROM vaults WHERE id = '{}'"
    # bob cannot see alice's private vault at the database level...
    assert await _count(app_engine, sql.format(w.personal_vaults["alice"]), w.bob) == 0
    # ...nor its files.
    assert (
        await _count(
            app_engine,
            f"SELECT count(*) FROM stored_objects WHERE id = '{w.personal_objects['alice']}'",
            w.bob,
        )
        == 0
    )
    # alice (explicit guardian) can see her children's vaults; bob and siblings cannot.
    assert await _count(app_engine, sql.format(w.personal_vaults["dan"]), w.alice) == 1
    assert await _count(app_engine, sql.format(w.personal_vaults["dan"]), w.bob) == 0
    assert await _count(app_engine, sql.format(w.personal_vaults["dan"]), w.eve) == 0
    # The tenant owner gets no database-level access to an adult's private vault.
    assert await _count(app_engine, sql.format(w.personal_vaults["bob"]), w.alice) == 0


async def test_transaction_context_never_leaks_through_the_pool(
    db_urls: tuple[str, str], world_ro: World
) -> None:
    # One pooled connection, so the second transaction reuses the first's connection.
    engine = create_async_engine(db_urls[0], pool_size=1, max_overflow=0)
    try:
        alice = world_ro.alice
        visible = await _count(engine, "SELECT count(*) FROM vaults", alice)
        assert visible > 0
        async with engine.connect() as conn:
            settings = (
                await conn.execute(
                    text(
                        "SELECT current_setting('app.tenant_id', true),"
                        " current_setting('app.user_id', true),"
                        " current_setting('app.membership_id', true)"
                    )
                )
            ).one()
        assert all(not value for value in settings)
        assert await _count(engine, "SELECT count(*) FROM vaults") == 0
    finally:
        await engine.dispose()


async def test_audit_rows_cannot_be_modified(app_engine: AsyncEngine, world_ro: World) -> None:
    alice = world_ro.alice
    for statement in ("UPDATE audit_events SET result = 'success'", "DELETE FROM audit_events"):
        with pytest.raises(DBAPIError, match="permission denied"):
            async with transaction(app_engine) as session:
                await set_rls_context(
                    session,
                    user_id=alice.user_id,
                    tenant_id=alice.tenant_id,
                    membership_id=alice.membership_id,
                )
                await session.execute(text(statement))
