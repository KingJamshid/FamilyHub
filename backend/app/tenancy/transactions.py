"""A transaction already carrying a member's RLS context (for work outside a request)."""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.database.session import set_rls_context, transaction
from app.tenancy.context import TenantContext


@asynccontextmanager
async def tenant_transaction(
    engine: AsyncEngine, ctx: TenantContext
) -> AsyncGenerator[AsyncSession]:
    async with transaction(engine) as session:
        await set_rls_context(
            session, user_id=ctx.user_id, tenant_id=ctx.tenant_id, membership_id=ctx.membership_id
        )
        yield session
