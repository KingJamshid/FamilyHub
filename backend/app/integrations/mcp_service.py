"""Managing a family's MCP servers, and offering their switched-on tools (ADR 0006).

* Adding, removing, refreshing and switching tools on or off needs admin.integrations;
  children never can.
* A discovered tool starts *off*. When on, it asks the member to confirm every call
  unless the owner marked it read-only. It needs mcp.use (not given to children), its
  arguments are checked against the server's own JSON Schema, and its results are
  untrusted content.
"""

import hashlib
import json
import re
import uuid
from datetime import UTC, datetime
from typing import Any, ClassVar

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from pydantic import ConfigDict, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.api.errors import ConflictError, NotFoundError, PermissionDeniedError
from app.audit.service import record
from app.config.settings import Settings
from app.database.entities import McpServer, McpTool
from app.integrations import mcp
from app.integrations.secrets import SecretBox
from app.tenancy.catalogue import P
from app.tenancy.context import TenantContext
from app.tenancy.permissions import require
from app.tenancy.transactions import tenant_transaction
from app.tools.base import Risk, ToolArgs, ToolContext, ToolDefinition, ToolResult

TOOL_NAME = re.compile(r"^[A-Za-z0-9_-]{1,40}$")


def _admin(ctx: TenantContext) -> None:
    if ctx.is_child:
        raise PermissionDeniedError("Children can't manage MCP servers.")
    require(ctx, P.ADMIN_INTEGRATIONS)


async def _unique_slug(session: AsyncSession, ctx: TenantContext, name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "", name.lower())[:12] or "server"
    taken = set(
        (
            await session.execute(
                select(McpServer.slug).where(McpServer.tenant_id == ctx.tenant_id)
            )
        ).scalars()
    )
    slug, n = base, 2
    while slug in taken:
        slug, n = f"{base[:10]}{n}", n + 1
    return slug


async def list_servers(
    session: AsyncSession, ctx: TenantContext
) -> list[tuple[McpServer, list[McpTool]]]:
    # Read-only view for adults (no secrets in it); children see nothing.
    if ctx.is_child:
        return []
    servers = list(
        (
            await session.execute(
                select(McpServer)
                .where(McpServer.tenant_id == ctx.tenant_id)
                .order_by(McpServer.created_at)
            )
        ).scalars()
    )
    tools = list(
        (
            await session.execute(
                select(McpTool).where(McpTool.tenant_id == ctx.tenant_id).order_by(McpTool.name)
            )
        ).scalars()
    )
    return [(s, [t for t in tools if t.server_id == s.id]) for s in servers]


async def add_remote(
    session: AsyncSession,
    ctx: TenantContext,
    box: SecretBox,
    *,
    name: str,
    url: str,
    token: str | None,
) -> McpServer:
    _admin(ctx)
    await mcp.check_remote_url(url)
    server = McpServer(
        tenant_id=ctx.tenant_id,
        slug=await _unique_slug(session, ctx, name),
        display_name=name.strip()[:80],
        kind="remote",
        url=url,
        created_by_membership_id=ctx.membership_id,
    )
    session.add(server)
    await session.flush()
    if token:
        server.secret_ciphertext = box.seal(ctx.tenant_id, server.id, {"token": token})
    await record(
        session,
        ctx,
        "mcp.server_added",
        resource_type="mcp_server",
        resource_id=server.id,
        metadata={"kind": "remote"},
    )
    return server


async def add_platform(
    session: AsyncSession, ctx: TenantContext, settings: Settings, key: str
) -> McpServer:
    _admin(ctx)
    platform = mcp.platform_servers(settings).get(key)
    if platform is None:
        raise NotFoundError
    existing = (
        await session.execute(
            select(McpServer).where(
                McpServer.tenant_id == ctx.tenant_id, McpServer.platform_key == key
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise ConflictError("That server is already switched on for this family.")
    server = McpServer(
        tenant_id=ctx.tenant_id,
        slug=await _unique_slug(session, ctx, key),
        display_name=platform.name,
        kind="platform",
        platform_key=key,
        created_by_membership_id=ctx.membership_id,
    )
    session.add(server)
    await session.flush()
    await record(
        session,
        ctx,
        "mcp.server_added",
        resource_type="mcp_server",
        resource_id=server.id,
        metadata={"kind": "platform", "key": key},
    )
    return server


async def _server(session: AsyncSession, ctx: TenantContext, server_id: uuid.UUID) -> McpServer:
    server = (
        await session.execute(
            select(McpServer).where(McpServer.id == server_id, McpServer.tenant_id == ctx.tenant_id)
        )
    ).scalar_one_or_none()
    if server is None:
        raise NotFoundError
    return server


async def remove(session: AsyncSession, ctx: TenantContext, server_id: uuid.UUID) -> None:
    _admin(ctx)
    server = await _server(session, ctx, server_id)
    await session.delete(server)  # its tools go with it
    await record(
        session, ctx, "mcp.server_removed", resource_type="mcp_server", resource_id=server_id
    )


def target_for(server: McpServer, settings: Settings, box: SecretBox) -> mcp.Target | None:
    if server.kind == "platform":
        platform = mcp.platform_servers(settings).get(server.platform_key or "")
        return platform.target if platform else None
    headers: dict[str, str] = {}
    if server.secret_ciphertext:
        secret = box.open(server.tenant_id, server.id, server.secret_ciphertext)
        headers["Authorization"] = f"Bearer {secret['token']}"
    return mcp.Target(name=server.display_name, url=server.url, headers=headers)


async def refresh(
    engine: AsyncEngine,
    ctx: TenantContext,
    settings: Settings,
    box: SecretBox,
    server_id: uuid.UUID,
) -> McpServer:
    """Ask the server which tools it has. New tools arrive switched off; tools that have
    gone are kept (with their settings) but marked missing."""
    _admin(ctx)
    async with tenant_transaction(engine, ctx) as session:
        server = await _server(session, ctx, server_id)
        target = target_for(server, settings, box)
    error: str | None = None
    found: list[mcp.ToolInfo] = []
    if target is None:
        error = "This server is no longer offered on this Jarvis."
    else:
        try:
            if target.url and server.kind == "remote":
                await mcp.check_remote_url(target.url)  # DNS may have changed since it was added
            found = [t for t in await mcp.client.list_tools(target) if TOOL_NAME.match(t.name)]
        except mcp.McpError as exc:
            error = exc.message
    async with tenant_transaction(engine, ctx) as session:
        server = await _server(session, ctx, server_id)
        server.status, server.last_error = ("error", error[:300]) if error else ("active", None)
        server.refreshed_at = datetime.now(UTC)
        if error is None:
            existing = {
                t.name: t
                for t in (
                    await session.execute(select(McpTool).where(McpTool.server_id == server.id))
                ).scalars()
            }
            for info in found:
                tool = existing.pop(info.name, None)
                if tool is None:
                    session.add(
                        McpTool(
                            tenant_id=ctx.tenant_id,
                            server_id=server.id,
                            name=info.name,
                            description=info.description,
                            input_schema=info.input_schema,
                        )
                    )
                else:
                    tool.description, tool.input_schema, tool.missing = (
                        info.description,
                        info.input_schema,
                        False,
                    )
            for tool in existing.values():
                tool.missing = True
        await record(
            session,
            ctx,
            "mcp.server_refreshed",
            resource_type="mcp_server",
            resource_id=server.id,
            result="failure" if error else "success",
        )
        await session.flush()
        return server


async def update_tool(
    session: AsyncSession,
    ctx: TenantContext,
    server_id: uuid.UUID,
    tool_id: uuid.UUID,
    *,
    enabled: bool,
    read_only: bool,
) -> McpTool:
    _admin(ctx)
    tool = (
        await session.execute(
            select(McpTool).where(
                McpTool.id == tool_id,
                McpTool.server_id == server_id,
                McpTool.tenant_id == ctx.tenant_id,
            )
        )
    ).scalar_one_or_none()
    if tool is None:
        raise NotFoundError
    tool.enabled, tool.read_only = enabled, read_only
    await record(
        session,
        ctx,
        "mcp.tool_updated",
        resource_type="mcp_tool",
        resource_id=tool.id,
        metadata={"tool": tool.name, "enabled": enabled, "read_only": read_only},
    )
    return tool


# --- Offering enabled tools to the agent ------------------------------------------------

_models: dict[str, type[ToolArgs]] = {}


def _args_model(schema: dict[str, Any]) -> type[ToolArgs] | None:
    """A pydantic model that validates arguments against the server's JSON Schema, so bad
    arguments are refused by the executor exactly like a built-in tool's."""
    key = hashlib.sha256(json.dumps(schema, sort_keys=True).encode()).hexdigest()
    if key in _models:
        return _models[key]
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError:
        return None
    validator: Any = Draft202012Validator(schema)  # jsonschema is untyped

    class McpArgs(ToolArgs):
        model_config: ClassVar[ConfigDict] = ConfigDict(extra="allow")

        @model_validator(mode="before")
        @classmethod
        def _matches_schema(cls, data: Any) -> Any:
            problems = [e.message for e in validator.iter_errors(data)][:3]
            if problems:
                raise ValueError("; ".join(problems))
            return data

    _models[key] = McpArgs
    return McpArgs


def _definition(server: McpServer, tool: McpTool) -> ToolDefinition | None:
    schema = dict(tool.input_schema or {})
    schema.setdefault("type", "object")
    model = _args_model(schema)
    if model is None or schema.get("type") != "object":
        return None
    server_id, tool_name = server.id, tool.name

    async def handler(tool_ctx: ToolContext, args: ToolArgs) -> ToolResult:
        async with tenant_transaction(tool_ctx.engine, tool_ctx.ctx) as session:
            current = await _server(session, tool_ctx.ctx, server_id)
            target = target_for(current, tool_ctx.settings, tool_ctx.secrets)
        if target is None:
            return ToolResult.error("MCP_UNAVAILABLE", "That server isn't available any more.")
        if target.url and current.kind == "remote":
            try:
                await mcp.check_remote_url(target.url)
            except mcp.McpError as exc:
                return ToolResult.error("MCP_BLOCKED", exc.message)
        ok, text = await mcp.client.call_tool(target, tool_name, args.model_dump(mode="json"))
        return (
            ToolResult(True, text or "(no output)")
            if ok
            else ToolResult.error("MCP_TOOL_ERROR", text)
        )

    def preview(a: ToolArgs) -> str:
        return json.dumps(a.model_dump(mode="json"), ensure_ascii=False)[:300]

    read_only = tool.read_only
    return ToolDefinition(
        name=f"mcp.{server.slug}.{tool.name}",
        version=1,
        description=f"[{server.display_name}, via MCP] {tool.description}"[:1000],
        input_model=model,
        json_schema=schema,
        handler=handler,
        permissions=(P.MCP_USE,),
        risk=Risk.LOW if read_only else Risk.HIGH,
        requires_confirmation=not read_only,
        child_requires_approval=True,
        data_scopes=("mcp",),
        timeout_seconds=45.0,
        summarise=lambda a: f"Use {server.display_name}: {tool_name} {preview(a)}",
    )


async def mcp_tools(tool_ctx: ToolContext) -> list[ToolDefinition]:
    """Tool source for the registry: this tenant's switched-on tools."""
    if not tool_ctx.ctx.has(P.MCP_USE):
        return []
    async with tenant_transaction(tool_ctx.engine, tool_ctx.ctx) as session:
        rows = (
            await session.execute(
                select(McpServer, McpTool)
                .join(McpTool, McpTool.server_id == McpServer.id)
                .where(
                    McpServer.tenant_id == tool_ctx.ctx.tenant_id,
                    McpServer.status == "active",
                    McpTool.enabled.is_(True),
                    McpTool.missing.is_(False),
                )
            )
        ).all()
    return [d for d in (_definition(s, t) for s, t in rows) if d is not None]
