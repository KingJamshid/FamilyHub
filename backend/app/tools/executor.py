"""The only path by which a tool runs (BUILD_SPEC §68.10 tool execution flow).

1. The model proposes a tool and arguments (a proposal, nothing more).
2. Arguments are validated against the tool's schema.
3. The member's permissions and tenant type are checked.
4. Children: high-impact tools need a guardian's approval for this exact action.
5. High-risk tools: a pending confirmation is stored and execution stops. Only the
   member, from an authenticated session, can confirm. The model can't.
6. On confirmation, permissions and expiry are re-checked and the arguments must hash
   to exactly what was confirmed.
7. The tool runs with a timeout; the outcome is recorded and audited.
"""

import asyncio
import hashlib
import json
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog
from pydantic import ValidationError
from sqlalchemy import insert, select, update

from app.api.errors import NotFoundError
from app.approvals import service as approvals
from app.approvals.service import ApprovalInvalidError, ApprovalRequiredError, payload_hash
from app.audit.service import record
from app.database.entities import Approval, ToolConfirmation, ToolExecution
from app.tenancy.transactions import tenant_transaction
from app.tools.base import ToolContext, ToolDefinition, ToolResult
from app.tools.registry import ToolRegistry

logger = structlog.get_logger(__name__)

CONFIRMATION_TTL = timedelta(minutes=15)
MAX_RESULT_CHARS = 6000


def arguments_hash(tool: str, arguments: dict[str, Any]) -> str:
    canonical = json.dumps(
        {"tool": tool, "args": arguments}, sort_keys=True, separators=(",", ":"), default=str
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Outcome:
    status: str  # success | error | denied | invalid | confirmation_required | approval_required
    tool: str
    result: ToolResult
    confirmation_id: uuid.UUID | None = None
    approval_id: uuid.UUID | None = None
    summary: str = ""


async def _log(
    tool_ctx: ToolContext,
    tool: ToolDefinition | None,
    name: str,
    args_hash: str,
    status: str,
    *,
    error_code: str | None = None,
    duration_ms: int | None = None,
) -> None:
    ctx = tool_ctx.ctx
    async with tenant_transaction(tool_ctx.engine, ctx) as session:
        await session.execute(
            insert(ToolExecution).values(
                id=uuid.uuid4(),
                tenant_id=ctx.tenant_id,
                membership_id=ctx.membership_id,
                conversation_id=tool_ctx.conversation_id,
                tool_name=name[:80],
                tool_version=tool.version if tool else 0,
                arguments_hash=args_hash,
                status=status,
                error_code=error_code,
                duration_ms=duration_ms,
            )
        )
        await record(
            session,
            ctx,
            f"tool.{status}",
            resource_type="tool",
            resource_id=name[:80],
            metadata={"error": error_code} if error_code else None,
        )


async def _run(tool_ctx: ToolContext, tool: ToolDefinition, args: Any, args_hash: str) -> Outcome:
    started = time.perf_counter()
    try:
        result = await asyncio.wait_for(tool.handler(tool_ctx, args), timeout=tool.timeout_seconds)
    except TimeoutError:
        result = ToolResult.error("TIMEOUT", f"{tool.name} took too long and was stopped.")
    except Exception:
        logger.exception("tool_failed", tool=tool.name)
        result = ToolResult.error("TOOL_FAILED", f"{tool.name} failed unexpectedly.")
    if len(result.content) > MAX_RESULT_CHARS:
        result = ToolResult(
            result.ok, result.content[:MAX_RESULT_CHARS] + "\n[truncated]", result.error_code
        )
    status = "success" if result.ok else "error"
    await _log(
        tool_ctx,
        tool,
        tool.name,
        args_hash,
        status,
        error_code=result.error_code,
        duration_ms=int((time.perf_counter() - started) * 1000),
    )
    return Outcome(status, tool.name, result)


async def _matching_guardian_approval(
    tool_ctx: ToolContext, tool: ToolDefinition, payload: dict[str, Any]
) -> uuid.UUID | None:
    async with tenant_transaction(tool_ctx.engine, tool_ctx.ctx) as session:
        return (
            (
                await session.execute(
                    select(Approval.id).where(
                        Approval.requested_by_membership_id == tool_ctx.ctx.membership_id,
                        Approval.action_type == tool.name,
                        Approval.payload_hash == payload_hash(tool.name, payload),
                        Approval.status == "approved",
                        Approval.expires_at > datetime.now(UTC),
                    )
                )
            )
            .scalars()
            .first()
        )


async def execute(
    registry: ToolRegistry, tool_ctx: ToolContext, name: str, raw_arguments: dict[str, Any]
) -> Outcome:
    ctx = tool_ctx.ctx
    tool = await registry.lookup(tool_ctx, name)
    args_hash = arguments_hash(name, raw_arguments)
    if tool is None:
        await _log(tool_ctx, None, name, args_hash, "invalid", error_code="UNKNOWN_TOOL")
        return Outcome(
            "invalid", name, ToolResult.error("UNKNOWN_TOOL", f"There is no tool called {name}.")
        )

    try:
        args = tool.input_model.model_validate(raw_arguments)
    except ValidationError as exc:
        await _log(tool_ctx, tool, tool.name, args_hash, "invalid", error_code="INVALID_ARGUMENTS")
        problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
        return Outcome(
            "invalid",
            tool.name,
            ToolResult.error("INVALID_ARGUMENTS", f"Invalid arguments: {problems}"),
        )
    arguments = args.model_dump(mode="json")
    args_hash = arguments_hash(tool.name, arguments)

    # Never trust that the model only proposed offered tools: check everything again.
    if (
        ctx.tenant_type not in tool.tenant_types
        or not all(ctx.has(p) for p in tool.permissions)
        or not await tool.available(tool_ctx)
    ):
        await _log(tool_ctx, tool, tool.name, args_hash, "denied", error_code="PERMISSION_DENIED")
        return Outcome(
            "denied",
            tool.name,
            ToolResult.error("PERMISSION_DENIED", "You aren't allowed to use that."),
        )

    summary = tool.summarise(args) or f"Run {tool.name}"
    if ctx.is_child and tool.child_requires_approval:
        approval_id = await _matching_guardian_approval(tool_ctx, tool, arguments)
        try:
            async with tenant_transaction(tool_ctx.engine, ctx) as session:
                await approvals.authorise_action(
                    tool_ctx.engine,
                    session,
                    ctx,
                    permission="__never__",  # children always need a guardian for these
                    action_type=tool.name,
                    payload=arguments,
                    summary=summary,
                    approval_id=approval_id,
                )
        except ApprovalRequiredError as exc:
            await _log(tool_ctx, tool, tool.name, args_hash, "approval_required")
            return Outcome(
                "approval_required",
                tool.name,
                ToolResult.error(
                    "APPROVAL_REQUIRED",
                    "A parent needs to approve this first. I've sent them a request.",
                ),
                approval_id=exc.approval_id,
                summary=summary,
            )
        except ApprovalInvalidError:
            await _log(
                tool_ctx, tool, tool.name, args_hash, "denied", error_code="APPROVAL_INVALID"
            )
            return Outcome(
                "denied",
                tool.name,
                ToolResult.error("APPROVAL_INVALID", "That approval can't be used."),
            )
        return await _run(tool_ctx, tool, args, args_hash)

    if tool.requires_confirmation:
        confirmation_id = uuid.uuid4()
        async with tenant_transaction(tool_ctx.engine, ctx) as session:
            await session.execute(
                insert(ToolConfirmation).values(
                    id=confirmation_id,
                    tenant_id=ctx.tenant_id,
                    membership_id=ctx.membership_id,
                    conversation_id=tool_ctx.conversation_id,
                    tool_name=tool.name,
                    arguments=arguments,
                    arguments_hash=args_hash,
                    summary=summary,
                    expires_at=datetime.now(UTC) + CONFIRMATION_TTL,
                )
            )
        await _log(tool_ctx, tool, tool.name, args_hash, "confirmation_required")
        return Outcome(
            "confirmation_required",
            tool.name,
            ToolResult(
                False, f"Waiting for the user to confirm: {summary}", "CONFIRMATION_REQUIRED"
            ),
            confirmation_id=confirmation_id,
            summary=summary,
        )

    return await _run(tool_ctx, tool, args, args_hash)


async def decide_confirmation(
    registry: ToolRegistry, tool_ctx: ToolContext, confirmation_id: uuid.UUID, *, confirm: bool
) -> Outcome:
    """The member confirms or cancels a pending action from an authenticated request."""
    ctx = tool_ctx.ctx
    async with tenant_transaction(tool_ctx.engine, ctx) as session:
        pending = (
            await session.execute(
                select(ToolConfirmation)
                .where(
                    ToolConfirmation.id == confirmation_id,
                    ToolConfirmation.membership_id == ctx.membership_id,
                    ToolConfirmation.status == "pending",
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if pending is None or pending.expires_at <= datetime.now(UTC):
            raise NotFoundError
        tool = await registry.lookup(tool_ctx, pending.tool_name)
        if tool is None:
            raise NotFoundError
        arguments = dict(pending.arguments)
        if arguments_hash(tool.name, arguments) != pending.arguments_hash:
            raise NotFoundError
        # Claimed now (single use), even if what follows fails.
        pending.status = "executed" if confirm else "cancelled"
        pending.decided_at = datetime.now(UTC)
        summary = pending.summary
    if not confirm:
        return Outcome(
            "cancelled",
            tool.name,
            ToolResult(True, "Cancelled."),
            confirmation_id=confirmation_id,
            summary=summary,
        )

    if not all(ctx.has(p) for p in tool.permissions) or not await tool.available(tool_ctx):
        outcome = Outcome(
            "denied",
            tool.name,
            ToolResult.error("PERMISSION_DENIED", "You're no longer allowed to do that."),
        )
    else:
        outcome = await _run(
            tool_ctx, tool, tool.input_model.model_validate(arguments), pending.arguments_hash
        )
    async with tenant_transaction(tool_ctx.engine, ctx) as session:
        await session.execute(
            update(ToolConfirmation)
            .where(ToolConfirmation.id == confirmation_id)
            .values(
                status="executed" if outcome.status == "success" else "failed",
                result_summary=outcome.result.content[:500],
            )
        )
    return Outcome(
        outcome.status, tool.name, outcome.result, confirmation_id=confirmation_id, summary=summary
    )
