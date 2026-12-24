"""Per-unit-of-work transactions and the row-level security context.

Every database interaction runs inside an explicit transaction. The RLS context is set
with `set_config(..., is_local => true)`, so it exists only for that transaction and
PostgreSQL discards it on COMMIT/ROLLBACK. A pooled connection therefore cannot carry
one request's tenant or user into the next.
"""

import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession


@asynccontextmanager
async def transaction(engine: AsyncEngine) -> AsyncGenerator[AsyncSession]:
    """Open a session with one transaction: commit on success, roll back on error."""
    async with (
        AsyncSession(engine, expire_on_commit=False, autoflush=True) as session,
        session.begin(),
    ):
        yield session


async def set_rls_context(
    session: AsyncSession,
    *,
    user_id: uuid.UUID | None = None,
    tenant_id: uuid.UUID | None = None,
    membership_id: uuid.UUID | None = None,
) -> None:
    """Set (or clear) the transaction-local identity used by RLS policies."""
    await session.execute(
        text(
            "SELECT set_config('app.user_id', :user_id, true),"
            " set_config('app.tenant_id', :tenant_id, true),"
            " set_config('app.membership_id', :membership_id, true)"
        ),
        {
            "user_id": str(user_id) if user_id else "",
            "tenant_id": str(tenant_id) if tenant_id else "",
            "membership_id": str(membership_id) if membership_id else "",
        },
    )
