"""Audit trail.

Events are appended with a plain INSERT (no RETURNING, no UPDATE/DELETE grants), and
metadata is scrubbed of secret-looking keys. Successful actions are audited inside the
same transaction as the action. Denials are audited in a separate transaction so the
record survives the rollback of the denied request.
"""

import uuid
from typing import Any

import structlog
from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.database.entities import AuditEvent
from app.database.session import set_rls_context, transaction
from app.observability.logging import REDACTED, is_sensitive_key
from app.tenancy.context import TenantContext

logger = structlog.get_logger(__name__)


def _scrub(metadata: dict[str, Any] | None) -> dict[str, Any]:
    if not metadata:
        return {}
    return {k: (REDACTED if is_sensitive_key(k) else v) for k, v in metadata.items()}


async def record_event(
    session: AsyncSession,
    *,
    event_type: str,
    result: str = "success",
    tenant_id: uuid.UUID | None = None,
    user_id: uuid.UUID | None = None,
    membership_id: uuid.UUID | None = None,
    resource_type: str | None = None,
    resource_id: uuid.UUID | str | None = None,
    request_id: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> None:
    await session.execute(
        insert(AuditEvent).values(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            user_id=user_id,
            membership_id=membership_id,
            event_type=event_type,
            resource_type=resource_type,
            resource_id=str(resource_id) if resource_id is not None else None,
            result=result,
            request_id=request_id,
            event_metadata=_scrub(metadata),
        )
    )


async def record(
    session: AsyncSession,
    ctx: TenantContext,
    event_type: str,
    *,
    result: str = "success",
    resource_type: str | None = None,
    resource_id: uuid.UUID | str | None = None,
    metadata: dict[str, Any] | None = None,
) -> None:
    """Record a tenant event inside the caller's transaction."""
    await record_event(
        session,
        event_type=event_type,
        result=result,
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        membership_id=ctx.membership_id,
        resource_type=resource_type,
        resource_id=resource_id,
        request_id=ctx.request_id,
        metadata=metadata,
    )


async def record_detached(
    engine: AsyncEngine,
    ctx: TenantContext,
    event_type: str,
    *,
    result: str = "denied",
    resource_type: str | None = None,
    resource_id: uuid.UUID | str | None = None,
    metadata: dict[str, Any] | None = None,
) -> None:
    """Record a tenant event in its own transaction (survives the caller's rollback)."""
    try:
        async with transaction(engine) as session:
            await set_rls_context(
                session,
                user_id=ctx.user_id,
                tenant_id=ctx.tenant_id,
                membership_id=ctx.membership_id,
            )
            await record(
                session,
                ctx,
                event_type,
                result=result,
                resource_type=resource_type,
                resource_id=resource_id,
                metadata=metadata,
            )
    except Exception:
        # Auditing a denial must never turn a 403 into a 500.
        logger.exception("audit_record_failed", event_type=event_type)
