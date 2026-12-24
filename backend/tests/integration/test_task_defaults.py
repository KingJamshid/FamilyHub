"""Default task lists are created once, even when the page asks twice at the same moment.

React's development mode runs the Tasks page's effect twice, so two "create defaults"
requests arrive together. Both used to see "no list yet" and both created "My tasks".
"""

import asyncio

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from app.database.entities import TaskList
from app.database.session import transaction
from app.tasks.service import ensure_default_lists
from app.tenancy.context import TenantContext, UserContext, resolve_tenant_context
from app.tenancy.transactions import tenant_transaction
from tests.integration.world import World


async def _alice(engine: AsyncEngine, world: World) -> TenantContext:
    async with transaction(engine) as session:
        ctx = await resolve_tenant_context(
            session, UserContext(world.alice.user_id, world.alice.session_id), world.alice.tenant_id
        )
    assert ctx is not None
    return ctx


async def test_overlapping_requests_create_one_list(world: World) -> None:
    engine: AsyncEngine = world.app.state.engine
    ctx = await _alice(engine, world)
    async with tenant_transaction(engine, ctx) as session:
        await session.execute(
            update(TaskList)
            .where(TaskList.owner_membership_id == ctx.membership_id)
            .values(archived_at=func.now())
        )

    async def second_request() -> None:
        async with tenant_transaction(engine, ctx) as session:
            await ensure_default_lists(session, ctx)

    async with tenant_transaction(engine, ctx) as first:
        await ensure_default_lists(first, ctx)  # created, not yet committed
        second = asyncio.create_task(second_request())
        await asyncio.sleep(0.5)
        # The second request waits for the first instead of creating its own list.
        assert not second.done()
    await asyncio.wait_for(second, timeout=10)

    async with tenant_transaction(engine, ctx) as session:
        mine = (
            await session.execute(
                select(func.count()).where(
                    TaskList.owner_membership_id == ctx.membership_id,
                    TaskList.category == "personal",
                    TaskList.archived_at.is_(None),
                )
            )
        ).scalar_one()
    assert mine == 1
