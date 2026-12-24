import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy import insert, select

from app.api.dependencies import CurrentTenant, DbSession, EngineDep, SettingsDep
from app.api.schemas import RequestModel
from app.database.entities import ConversationMessage, ToolConfirmation
from app.models.services import AIServices
from app.tenancy.transactions import tenant_transaction
from app.tools.base import ToolContext
from app.tools.executor import decide_confirmation

router = APIRouter(tags=["tools"])


class ConfirmationDecision(RequestModel):
    confirm: bool


class ConfirmationOutcome(BaseModel):
    status: str
    tool: str
    message: str


class PendingConfirmation(BaseModel):
    id: uuid.UUID
    tool: str
    summary: str
    conversation_id: uuid.UUID | None
    expires_at: datetime


@router.get("/confirmations")
async def list_pending(
    session: DbSession, _ctx: CurrentTenant, conversation_id: uuid.UUID | None = None
) -> list[PendingConfirmation]:
    """The caller's own actions waiting for Confirm or Cancel (RLS: own rows only)."""
    query = select(ToolConfirmation).where(
        ToolConfirmation.status == "pending", ToolConfirmation.expires_at > datetime.now(UTC)
    )
    if conversation_id is not None:
        query = query.where(ToolConfirmation.conversation_id == conversation_id)
    rows = (await session.execute(query.order_by(ToolConfirmation.created_at))).scalars()
    return [
        PendingConfirmation(
            id=r.id,
            tool=r.tool_name,
            summary=r.summary,
            conversation_id=r.conversation_id,
            expires_at=r.expires_at,
        )
        for r in rows
    ]


@router.post("/confirmations/{confirmation_id}")
async def decide(
    confirmation_id: uuid.UUID,
    body: ConfirmationDecision,
    request: Request,
    engine: EngineDep,
    settings: SettingsDep,
    ctx: CurrentTenant,
) -> ConfirmationOutcome:
    """Confirm or cancel a pending action. Only the member it belongs to can do this."""
    ai: AIServices = request.app.state.ai
    tool_ctx = ToolContext(engine, ctx, settings, ai.secrets)
    outcome = await decide_confirmation(ai.tools, tool_ctx, confirmation_id, confirm=body.confirm)
    if outcome.status == "cancelled":
        message = f"Cancelled: {outcome.summary}"
    elif outcome.status == "success":
        message = f"Done: {outcome.summary}"
    else:
        message = f"That didn't work: {outcome.result.content}"
    # Record the outcome in the conversation, so history shows what actually happened.
    async with tenant_transaction(engine, ctx) as session:
        conversation_id = (
            await session.execute(
                select(ToolConfirmation.conversation_id).where(
                    ToolConfirmation.id == confirmation_id
                )
            )
        ).scalar_one_or_none()
        if conversation_id is not None:
            await session.execute(
                insert(ConversationMessage).values(
                    id=uuid.uuid4(),
                    tenant_id=ctx.tenant_id,
                    conversation_id=conversation_id,
                    role="assistant",
                    content=message,
                    sources=[
                        {
                            "kind": "tool",
                            "id": outcome.tool,
                            "label": outcome.tool,
                            "scope": outcome.status,
                        }
                    ],
                )
            )
    return ConfirmationOutcome(status=outcome.status, tool=outcome.tool, message=message)
