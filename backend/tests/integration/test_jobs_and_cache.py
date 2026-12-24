"""Background jobs re-validate tenant context; cache keys are tenant/user scoped."""

import uuid
from typing import Any

import httpx
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.database.entities import AuditEvent, Job
from app.database.session import set_rls_context, transaction
from app.scheduler import jobs
from app.tenancy.cache import tenant_cache_key
from app.tenancy.context import TenantContext, UserContext, resolve_tenant_context
from tests.integration.world import Actor, World


async def _ctx(engine: AsyncEngine, actor: Actor) -> TenantContext:
    async with transaction(engine) as session:
        ctx = await resolve_tenant_context(
            session, UserContext(actor.user_id, actor.session_id), actor.tenant_id
        )
        assert ctx is not None
        return ctx


async def _enqueue(engine: AsyncEngine, actor: Actor, payload: dict[str, Any]) -> uuid.UUID:
    async with transaction(engine) as session:
        ctx = await resolve_tenant_context(
            session, UserContext(actor.user_id, actor.session_id), actor.tenant_id
        )
        assert ctx is not None
        return await jobs.enqueue(session, ctx, "test.echo", payload)


async def _drain_queue(owner_engine: AsyncEngine) -> None:
    """The world's uploads queue document-indexing jobs; set them aside for these tests."""
    async with owner_engine.begin() as conn:
        await conn.execute(text("UPDATE job_queue SET state = 'done'"))


async def test_job_runs_as_its_initiator(
    world: World, app_engine: AsyncEngine, owner_engine: AsyncEngine
) -> None:
    await _drain_queue(owner_engine)
    seen: list[TenantContext] = []

    async def handler(_session: AsyncSession, ctx: TenantContext, payload: dict[str, Any]) -> None:
        assert payload == {"x": 1}
        seen.append(ctx)

    job_id = await _enqueue(app_engine, world.bob, {"x": 1})
    claimed = await jobs.claim_due(app_engine)
    assert [c.job_id for c in claimed] == [job_id]
    assert await jobs.run_job(app_engine, claimed[0], {"test.echo": handler}) == "completed"
    assert seen[0].tenant_id == world.a.tenant_id
    assert seen[0].membership_id == world.bob.membership_id
    assert await jobs.claim_due(app_engine) == []


async def test_job_is_rejected_after_membership_removal(
    world: World, app_engine: AsyncEngine, owner_engine: AsyncEngine
) -> None:
    await _drain_queue(owner_engine)
    called = False

    async def handler(
        _session: AsyncSession, _ctx: TenantContext, _payload: dict[str, Any]
    ) -> None:
        nonlocal called
        called = True

    job_id = await _enqueue(app_engine, world.bob, {"secret": "do not run"})
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=world.app), base_url="http://test"
    ) as client:
        removed = await client.delete(
            f"/api/v1/tenants/current/members/{world.bob.membership_id}",
            headers=world.alice.headers,
        )
        assert removed.status_code == 204

    claimed = await jobs.claim_due(app_engine)
    assert await jobs.run_job(app_engine, claimed[0], {"test.echo": handler}) == "rejected"
    assert called is False

    alice_ctx = await _ctx(app_engine, world.alice)
    async with transaction(app_engine) as session:
        await set_rls_context(
            session,
            user_id=alice_ctx.user_id,
            tenant_id=alice_ctx.tenant_id,
            membership_id=alice_ctx.membership_id,
        )
        status = (await session.execute(select(Job.status).where(Job.id == job_id))).scalar_one()
        events = (
            (
                await session.execute(
                    select(AuditEvent.event_type).where(AuditEvent.resource_id == str(job_id))
                )
            )
            .scalars()
            .all()
        )
    assert status == "rejected"
    assert "job.rejected" in events


async def test_job_queue_holds_no_payload(owner_engine: AsyncEngine, world: World) -> None:
    async with owner_engine.connect() as conn:
        columns = set(
            (
                await conn.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns"
                        " WHERE table_name = 'job_queue'"
                    )
                )
            ).scalars()
        )
    assert columns == {
        "job_id",
        "tenant_id",
        "user_id",
        "membership_id",
        "state",
        "run_at",
        "claimed_at",
        "created_at",
    }


async def test_cache_keys_are_scoped(world: World, app_engine: AsyncEngine) -> None:
    alice = await _ctx(app_engine, world.alice)
    bob = await _ctx(app_engine, world.bob)
    frank = await _ctx(app_engine, world.frank)
    assert tenant_cache_key(alice, "user", "briefing") != tenant_cache_key(bob, "user", "briefing")
    assert tenant_cache_key(alice, "tenant", "calendar") == tenant_cache_key(
        bob, "tenant", "calendar"
    )
    assert tenant_cache_key(alice, "tenant", "calendar") != tenant_cache_key(
        frank, "tenant", "calendar"
    )
    assert str(alice.tenant_id) in tenant_cache_key(alice, "tenant", "x")
