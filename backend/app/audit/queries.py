"""Reading the tenant audit log (requires admin.audit)."""

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.entities import AuditEvent
from app.tenancy.catalogue import P
from app.tenancy.context import TenantContext
from app.tenancy.permissions import require


async def list_events(
    session: AsyncSession, ctx: TenantContext, *, limit: int = 50, before: datetime | None = None
) -> list[AuditEvent]:
    require(ctx, P.ADMIN_AUDIT)
    query = (
        select(AuditEvent)
        .where(AuditEvent.tenant_id == ctx.tenant_id)
        .order_by(AuditEvent.created_at.desc())
        .limit(min(max(limit, 1), 200))
    )
    if before is not None:
        query = query.where(AuditEvent.created_at < before)
    return list((await session.execute(query)).scalars().all())
