"""MCP servers and tools for a family (owners/admins only; ADR 0006)."""

import uuid
from datetime import datetime

from fastapi import APIRouter, Request, status
from pydantic import BaseModel, Field

from app.api.dependencies import CurrentTenant, DbSession, EngineDep, SettingsDep
from app.api.schemas import RequestModel
from app.database.entities import McpServer, McpTool
from app.integrations import mcp, mcp_service
from app.integrations.secrets import SecretBox
from app.tenancy.catalogue import P
from app.tenancy.transactions import tenant_transaction

router = APIRouter(tags=["mcp"])


class ToolOut(BaseModel):
    id: uuid.UUID
    name: str
    description: str
    enabled: bool
    read_only: bool
    missing: bool


class ServerOut(BaseModel):
    """Never includes the token, or a platform server's command."""

    id: uuid.UUID
    name: str
    kind: str
    url: str | None
    status: str
    last_error: str | None
    refreshed_at: datetime | None
    tools: list[ToolOut]


class PlatformOut(BaseModel):
    key: str
    name: str


class AddRemote(RequestModel):
    name: str = Field(min_length=1, max_length=80)
    url: str = Field(min_length=10, max_length=500)
    token: str | None = Field(default=None, max_length=2000)


class AddPlatform(RequestModel):
    key: str = Field(min_length=1, max_length=40)


class ToolSettings(RequestModel):
    enabled: bool
    read_only: bool = False


def _box(request: Request) -> SecretBox:
    return request.app.state.ai.secrets


def _out(server: McpServer, tools: list[McpTool]) -> ServerOut:
    return ServerOut(
        id=server.id,
        name=server.display_name,
        kind=server.kind,
        url=server.url,
        status=server.status,
        last_error=server.last_error,
        refreshed_at=server.refreshed_at,
        tools=[
            ToolOut(
                id=t.id,
                name=t.name,
                description=t.description,
                enabled=t.enabled,
                read_only=t.read_only,
                missing=t.missing,
            )
            for t in tools
        ],
    )


@router.get("/mcp/servers")
async def list_servers(session: DbSession, ctx: CurrentTenant) -> list[ServerOut]:
    return [_out(s, t) for s, t in await mcp_service.list_servers(session, ctx)]


@router.get("/mcp/platform")
async def platform_servers(settings: SettingsDep, ctx: CurrentTenant) -> list[PlatformOut]:
    """Servers the operator offers on this Jarvis (names only)."""
    if not ctx.has(P.ADMIN_INTEGRATIONS):
        return []
    return [PlatformOut(key=p.key, name=p.name) for p in mcp.platform_servers(settings).values()]


async def _refreshed(
    request: Request,
    engine: EngineDep,
    settings: SettingsDep,
    ctx: CurrentTenant,
    server_id: uuid.UUID,
) -> ServerOut:
    await mcp_service.refresh(engine, ctx, settings, _box(request), server_id)
    async with tenant_transaction(engine, ctx) as session:
        [match] = [
            (s, t) for s, t in await mcp_service.list_servers(session, ctx) if s.id == server_id
        ]
    return _out(*match)


@router.post("/mcp/servers", status_code=status.HTTP_201_CREATED)
async def add_remote(
    body: AddRemote, request: Request, engine: EngineDep, settings: SettingsDep, ctx: CurrentTenant
) -> ServerOut:
    async with tenant_transaction(engine, ctx) as session:
        server = await mcp_service.add_remote(
            session, ctx, _box(request), name=body.name, url=body.url, token=body.token
        )
    return await _refreshed(request, engine, settings, ctx, server.id)


@router.post("/mcp/servers/platform", status_code=status.HTTP_201_CREATED)
async def add_platform(
    body: AddPlatform,
    request: Request,
    engine: EngineDep,
    settings: SettingsDep,
    ctx: CurrentTenant,
) -> ServerOut:
    async with tenant_transaction(engine, ctx) as session:
        server = await mcp_service.add_platform(session, ctx, settings, body.key)
    return await _refreshed(request, engine, settings, ctx, server.id)


@router.post("/mcp/servers/{server_id}/refresh")
async def refresh(
    server_id: uuid.UUID,
    request: Request,
    engine: EngineDep,
    settings: SettingsDep,
    ctx: CurrentTenant,
) -> ServerOut:
    return await _refreshed(request, engine, settings, ctx, server_id)


@router.put("/mcp/servers/{server_id}/tools/{tool_id}")
async def set_tool(
    server_id: uuid.UUID,
    tool_id: uuid.UUID,
    body: ToolSettings,
    session: DbSession,
    ctx: CurrentTenant,
) -> ToolOut:
    tool = await mcp_service.update_tool(
        session, ctx, server_id, tool_id, enabled=body.enabled, read_only=body.read_only
    )
    return ToolOut(
        id=tool.id,
        name=tool.name,
        description=tool.description,
        enabled=tool.enabled,
        read_only=tool.read_only,
        missing=tool.missing,
    )


@router.delete("/mcp/servers/{server_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove(server_id: uuid.UUID, session: DbSession, ctx: CurrentTenant) -> None:
    await mcp_service.remove(session, ctx, server_id)
