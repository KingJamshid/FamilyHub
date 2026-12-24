"""Tenant-scoped background jobs.

A job always runs *as the member who created it*. Before the payload is read, the
worker re-resolves that member's tenant context from the database; if the membership
was removed or suspended in the meantime, the job is rejected and audited.

`job_queue` is a scheduling index holding only identifiers (no tenant content) so that
workers can find due work without a tenant context. Payloads stay in the RLS-protected
`jobs` table. The full scheduler (APScheduler/worker loop) arrives in Phase 4.
"""

import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import structlog
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.audit.service import record, record_event
from app.database.entities import Job, JobQueueEntry
from app.database.session import set_rls_context, transaction
from app.tenancy.context import TenantContext, UserContext, resolve_tenant_context

logger = structlog.get_logger(__name__)

JobHandler = Callable[[AsyncSession, TenantContext, dict[str, Any]], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class QueuedJob:
    job_id: uuid.UUID
    tenant_id: uuid.UUID
    user_id: uuid.UUID
    membership_id: uuid.UUID


async def enqueue(
    session: AsyncSession,
    ctx: TenantContext,
    job_type: str,
    payload: dict[str, Any],
    *,
    run_at: datetime | None = None,
) -> uuid.UUID:
    job = Job(
        tenant_id=ctx.tenant_id,
        initiated_by_membership_id=ctx.membership_id,
        job_type=job_type,
        payload=payload,
    )
    session.add(job)
    await session.flush()
    session.add(
        JobQueueEntry(
            job_id=job.id,
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            membership_id=ctx.membership_id,
            run_at=run_at or datetime.now(UTC),
        )
    )
    await record(
        session,
        ctx,
        "job.enqueued",
        resource_type="job",
        resource_id=job.id,
        metadata={"job_type": job_type},
    )
    return job.id


async def claim_due(engine: AsyncEngine, *, limit: int = 10) -> list[QueuedJob]:
    async with transaction(engine) as session:
        entries = (
            (
                await session.execute(
                    select(JobQueueEntry)
                    .where(
                        JobQueueEntry.state == "pending", JobQueueEntry.run_at <= datetime.now(UTC)
                    )
                    .order_by(JobQueueEntry.run_at)
                    .limit(limit)
                    .with_for_update(skip_locked=True)
                )
            )
            .scalars()
            .all()
        )
        now = datetime.now(UTC)
        for entry in entries:
            entry.state = "claimed"
            entry.claimed_at = now
        return [QueuedJob(e.job_id, e.tenant_id, e.user_id, e.membership_id) for e in entries]


async def run_job(
    engine: AsyncEngine, queued: QueuedJob, handlers: Mapping[str, JobHandler]
) -> str:
    """Execute one claimed job. Returns the final status."""
    async with transaction(engine) as session:
        user = UserContext(user_id=queued.user_id, session_id=None)
        ctx = await resolve_tenant_context(session, user, queued.tenant_id)
        if ctx is None or ctx.membership_id != queued.membership_id:
            # Access was revoked after the job was queued: refuse to run it.
            await set_rls_context(session, user_id=queued.user_id, tenant_id=queued.tenant_id)
            await session.execute(
                update(Job).where(Job.id == queued.job_id).values(status="rejected")
            )
            await record_event(
                session,
                event_type="job.rejected",
                result="denied",
                tenant_id=queued.tenant_id,
                user_id=queued.user_id,
                membership_id=queued.membership_id,
                resource_type="job",
                resource_id=queued.job_id,
                metadata={"reason": "membership_not_active"},
            )
            await _mark_done(session, queued.job_id)
            return "rejected"

        job = (await session.execute(select(Job).where(Job.id == queued.job_id))).scalar_one()
        handler = handlers.get(job.job_type)
        job.attempts += 1
        if handler is None:
            job.status, job.last_error = "failed", "unknown_job_type"
        else:
            try:
                async with session.begin_nested():
                    await handler(session, ctx, dict(job.payload))
                job.status = "completed"
            except Exception as exc:
                logger.exception("job_failed", job_id=str(job.id), job_type=job.job_type)
                job.status, job.last_error = "failed", type(exc).__name__
        await record(session, ctx, f"job.{job.status}", resource_type="job", resource_id=job.id)
        await _mark_done(session, queued.job_id)
        return job.status


async def _mark_done(session: AsyncSession, job_id: uuid.UUID) -> None:
    await session.execute(
        update(JobQueueEntry).where(JobQueueEntry.job_id == job_id).values(state="done")
    )
