import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Request
from pydantic import BaseModel
from sqlalchemy import select

from app.api.dependencies import CurrentTenant, DbSession, EngineDep, SettingsDep
from app.api.schemas import RequestModel
from app.conversations.service import decide_and_record
from app.database.entities import ToolConfirmation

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
    outcome, message = await decide_and_record(
        engine,
        request.app.state.ai,
        ctx,
        settings=settings,
        confirmation_id=confirmation_id,
        confirm=body.confirm,
    )
    return ConfirmationOutcome(status=outcome.status, tool=outcome.tool, message=message)
