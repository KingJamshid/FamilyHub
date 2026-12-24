"""Guardian approvals for actions a child may not perform alone (BUILD_SPEC §68.4, §68.10).

An approval is bound to the exact action type and an immutable hash of its arguments,
the requesting child, the tenant, the deciding guardian and an expiry. It is single-use.
A model-generated claim that a parent approved something is never an approval: only a
record decided here by an authenticated guardian counts.

Phase 4 tools call `authorise_action` before doing anything high-impact.
"""

import hashlib
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.api.errors import AppError, NotFoundError, PermissionDeniedError
from app.audit.service import record
from app.database.entities import Approval, GuardianRelationship
from app.database.session import set_rls_context, transaction
from app.tenancy.context import TenantContext

APPROVAL_TTL = timedelta(hours=24)


class ApprovalRequiredError(AppError):
    status_code = 409
    code = "APPROVAL_REQUIRED"
    message = "A guardian needs to approve this first."

    def __init__(self, approval_id: uuid.UUID) -> None:
        super().__init__()
        self.approval_id = approval_id
        self.details = {"approval_id": str(approval_id)}


class ApprovalInvalidError(AppError):
    status_code = 403
    code = "APPROVAL_INVALID"
    message = "That approval can't be used for this action."


def payload_hash(action_type: str, payload: dict[str, Any]) -> str:
    canonical = json.dumps(
        {"action": action_type, "payload": payload},
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def _now() -> datetime:
    return datetime.now(UTC)


async def _has_guardian(session: AsyncSession, ctx: TenantContext) -> bool:
    return (
        await session.execute(
            select(GuardianRelationship.id).where(
                GuardianRelationship.child_membership_id == ctx.membership_id
            )
        )
    ).first() is not None


async def request_approval(
    session: AsyncSession,
    ctx: TenantContext,
    *,
    action_type: str,
    payload: dict[str, Any],
    summary: str,
) -> Approval:
    if not await _has_guardian(session, ctx):
        raise PermissionDeniedError
    approval = Approval(
        tenant_id=ctx.tenant_id,
        requested_by_membership_id=ctx.membership_id,
        action_type=action_type,
        action_payload=payload,
        payload_hash=payload_hash(action_type, payload),
        summary=summary[:300],
        expires_at=_now() + APPROVAL_TTL,
    )
    session.add(approval)
    await session.flush()
    await record(
        session,
        ctx,
        "approval.requested",
        resource_type="approval",
        resource_id=approval.id,
        metadata={"action_type": action_type},
    )
    return approval


async def list_approvals(session: AsyncSession, ctx: TenantContext) -> list[Approval]:
    """My own requests, plus requests from children I am guardian of (RLS agrees)."""
    rows = await session.execute(
        select(Approval)
        .where(
            Approval.tenant_id == ctx.tenant_id,
            (Approval.requested_by_membership_id == ctx.membership_id)
            | Approval.requested_by_membership_id.in_(ctx.guardian_of or {uuid.UUID(int=0)}),
        )
        .order_by(Approval.created_at.desc())
        .limit(100)
    )
    return list(rows.scalars().all())


async def decide(
    session: AsyncSession, ctx: TenantContext, approval_id: uuid.UUID, *, approve: bool
) -> Approval:
    approval = (
        await session.execute(select(Approval).where(Approval.id == approval_id).with_for_update())
    ).scalar_one_or_none()
    if approval is None:
        raise NotFoundError
    # Only a stored guardian of the requesting child, in an authenticated session.
    if (
        approval.requested_by_membership_id == ctx.membership_id
        or approval.requested_by_membership_id not in ctx.guardian_of
    ):
        raise PermissionDeniedError
    if approval.status != "pending" or approval.expires_at <= _now():
        raise ApprovalInvalidError("This request has already been decided or has expired.")
    approval.status = "approved" if approve else "rejected"
    approval.decided_by_membership_id = ctx.membership_id
    approval.decided_at = _now()
    await record(
        session,
        ctx,
        f"approval.{approval.status}",
        resource_type="approval",
        resource_id=approval.id,
        metadata={"action_type": approval.action_type},
    )
    return approval


async def consume(
    session: AsyncSession,
    ctx: TenantContext,
    approval_id: uuid.UUID,
    *,
    action_type: str,
    payload: dict[str, Any],
) -> None:
    approval = (
        await session.execute(select(Approval).where(Approval.id == approval_id).with_for_update())
    ).scalar_one_or_none()
    valid = (
        approval is not None
        and approval.requested_by_membership_id == ctx.membership_id
        and approval.status == "approved"
        and approval.expires_at > _now()
        and approval.action_type == action_type
        and approval.payload_hash == payload_hash(action_type, payload)
    )
    if not valid or approval is None:
        raise ApprovalInvalidError
    approval.status = "consumed"
    approval.consumed_at = _now()
    await record(
        session, ctx, "approval.consumed", resource_type="approval", resource_id=approval.id
    )


async def authorise_action(
    engine: AsyncEngine,
    session: AsyncSession,
    ctx: TenantContext,
    *,
    permission: str,
    action_type: str,
    payload: dict[str, Any],
    summary: str,
    approval_id: uuid.UUID | None = None,
) -> None:
    """Allow an action if the member holds `permission`, or a matching approval exists.

    Otherwise, for a member with guardians, create an approval request (committed in its
    own transaction so it survives this request's rollback) and raise APPROVAL_REQUIRED.
    """
    if ctx.has(permission) and not ctx.is_child:
        return
    if approval_id is not None:
        await consume(session, ctx, approval_id, action_type=action_type, payload=payload)
        return
    async with transaction(engine) as own:
        await set_rls_context(
            own, user_id=ctx.user_id, tenant_id=ctx.tenant_id, membership_id=ctx.membership_id
        )
        if not await _has_guardian(own, ctx):
            raise PermissionDeniedError
        approval = await request_approval(
            own, ctx, action_type=action_type, payload=payload, summary=summary
        )
    raise ApprovalRequiredError(approval.id)
