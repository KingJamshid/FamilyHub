"""Personal access tokens, for using Jarvis's tools from another AI app over MCP."""

import uuid
from datetime import datetime

from fastapi import APIRouter, status
from pydantic import BaseModel, Field

from app import mcp_server
from app.api.dependencies import CurrentTenant, DbSession
from app.api.schemas import RequestModel
from app.database.entities import AccessToken

router = APIRouter(tags=["access-tokens"])


class TokenOut(BaseModel):
    """Never includes the token itself, only its last few characters."""

    id: uuid.UUID
    name: str
    hint: str
    created_at: datetime
    expires_at: datetime | None
    last_used_at: datetime | None


class CreatedToken(TokenOut):
    token: str  # shown once, at creation


class CreateToken(RequestModel):
    name: str = Field(min_length=1, max_length=80)
    days: int | None = Field(default=90, ge=1, le=366)


def _out(row: AccessToken) -> TokenOut:
    return TokenOut(
        id=row.id,
        name=row.name,
        hint=row.hint,
        created_at=row.created_at,
        expires_at=row.expires_at,
        last_used_at=row.last_used_at,
    )


@router.get("/access-tokens")
async def list_tokens(session: DbSession, ctx: CurrentTenant) -> list[TokenOut]:
    return [_out(r) for r in await mcp_server.list_tokens(session, ctx)]


@router.post("/access-tokens", status_code=status.HTTP_201_CREATED)
async def create_token(body: CreateToken, session: DbSession, ctx: CurrentTenant) -> CreatedToken:
    row, token = await mcp_server.create_token(session, ctx, body.name, body.days)
    await session.refresh(row)
    return CreatedToken(**_out(row).model_dump(), token=token)


@router.delete("/access-tokens/{token_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_token(token_id: uuid.UUID, session: DbSession, ctx: CurrentTenant) -> None:
    await mcp_server.revoke_token(session, ctx, token_id)
