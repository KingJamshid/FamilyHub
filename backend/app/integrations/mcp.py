"""Talking to MCP servers with the official SDK (ADR 0006).

Two kinds of server:

* Platform: a local program (stdio) or URL the *operator* lists in MCP_SERVERS_FILE.
  Only the operator can add these, because a local program runs on this machine. A
  family owner can only switch one on for their family.
* Remote: an https URL a family owner adds. It's held to the same public-address rule
  as web fetches, and redirects aren't followed.

Local programs get only the SDK's safe default environment (PATH and the like) plus what
the operator lists, never Jarvis's own secrets. Everything a server returns, including
its tool descriptions, is untrusted text.
"""

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, TypeVar, cast

import structlog

from app.api.errors import AppError
from app.config.settings import Settings
from app.tools.web import BlockedAddressError, check_url

logger = structlog.get_logger(__name__)

MAX_RESULT_CHARS = 6000
T = TypeVar("T")
TIMEOUT_SECONDS = 30.0


class McpError(AppError):
    status_code = 502
    code = "MCP_ERROR"
    message = "The MCP server couldn't complete that request."


@dataclass(frozen=True, slots=True)
class Target:
    """How to reach one server."""

    name: str
    command: str | None = None
    args: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict[str, str])
    url: str | None = None
    headers: dict[str, str] = field(default_factory=dict[str, str])


@dataclass(frozen=True, slots=True)
class ToolInfo:
    name: str
    description: str
    input_schema: dict[str, Any]
    read_only_hint: bool


class Client(Protocol):
    async def list_tools(self, target: Target) -> list[ToolInfo]: ...

    async def call_tool(
        self, target: Target, name: str, arguments: dict[str, Any]
    ) -> tuple[bool, str]: ...


# --- Operator-configured (platform) servers ---------------------------------------------


@dataclass(frozen=True, slots=True)
class PlatformServer:
    key: str
    name: str
    target: Target


def platform_servers(settings: Settings) -> dict[str, PlatformServer]:
    """MCP_SERVERS_FILE: a JSON list of
    {"key", "name", "command", "args", "env"} (local program) or {"key", "name", "url",
    "headers"} (URL). Unreadable or invalid entries are skipped with a warning."""
    if not settings.mcp_servers_file:
        return {}
    try:
        raw = json.loads(Path(settings.mcp_servers_file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning("mcp_servers_file_unreadable")
        return {}
    servers: dict[str, PlatformServer] = {}
    for entry in cast(list[dict[str, Any]], raw if isinstance(raw, list) else []):
        key, name = str(entry.get("key", "")), str(entry.get("name", ""))
        if not key.isidentifier() or not name or ("command" in entry) == ("url" in entry):
            logger.warning("mcp_server_entry_invalid", key=key)
            continue
        servers[key] = PlatformServer(
            key,
            name,
            Target(
                name=name,
                command=entry.get("command"),
                args=tuple(str(a) for a in cast(list[Any], entry.get("args") or [])),
                env={
                    str(k): str(v) for k, v in cast(dict[str, Any], entry.get("env") or {}).items()
                },
                url=entry.get("url"),
                headers={
                    str(k): str(v)
                    for k, v in cast(dict[str, Any], entry.get("headers") or {}).items()
                },
            ),
        )
    return servers


async def check_remote_url(url: str) -> None:
    if not url.startswith("https://"):
        raise McpError("MCP server addresses must start with https://")
    try:
        await check_url(url)
    except BlockedAddressError as exc:
        raise McpError(
            "That address isn't allowed (it must be a public internet address)."
        ) from exc


# --- The SDK-backed client ------------------------------------------------------------------


def _text(result: Any) -> str:
    parts: list[str] = []
    for item in cast(list[Any], getattr(result, "content", []) or []):
        kind = getattr(item, "type", "")
        if kind == "text":
            parts.append(str(getattr(item, "text", "")))
        else:
            parts.append(f"[{kind or 'content'} not shown]")
    structured = getattr(result, "structured_content", None)
    if not parts and structured is not None:
        parts.append(json.dumps(structured, default=str))
    return "\n".join(parts)[:MAX_RESULT_CHARS]


class SdkClient:
    async def _with_session(self, target: Target, work: Callable[[Any], Awaitable[T]]) -> T:
        """Open a session, run `work(session)`, close it. One session per operation keeps
        servers stateless from Jarvis's side (and a crashed local program harmless)."""
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import get_default_environment, stdio_client
        from mcp.client.streamable_http import streamable_http_client
        from mcp.shared._httpx_utils import create_mcp_http_client

        if target.command:
            params = StdioServerParameters(
                command=target.command,
                args=list(target.args),
                env={**get_default_environment(), **target.env},
            )
            async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
                await session.initialize()
                return await work(session)
        if target.url is None:
            raise McpError(f"{target.name} has no address.")
        http = create_mcp_http_client(headers=target.headers or None)
        http.follow_redirects = False  # a redirect could point somewhere private
        async with (
            http,
            streamable_http_client(target.url, http_client=http) as (read, write),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            return await work(session)

    async def list_tools(self, target: Target) -> list[ToolInfo]:
        async def work(session: Any) -> Any:
            return await session.list_tools()

        try:
            listed = await self._with_session(target, work)
        except Exception as exc:
            logger.warning("mcp_list_failed", server=target.name, error=type(exc).__name__)
            raise McpError(f"Couldn't reach {target.name}.") from exc
        tools: list[ToolInfo] = []
        for tool in cast(list[Any], listed.tools):
            annotations = getattr(tool, "annotations", None)
            tools.append(
                ToolInfo(
                    name=str(tool.name),
                    description=str(tool.description or "")[:1000],
                    input_schema=dict(tool.input_schema or {"type": "object"}),
                    read_only_hint=bool(getattr(annotations, "read_only_hint", False)),
                )
            )
        return tools

    async def call_tool(
        self, target: Target, name: str, arguments: dict[str, Any]
    ) -> tuple[bool, str]:
        async def work(session: Any) -> Any:
            return await session.call_tool(name, arguments, read_timeout_seconds=TIMEOUT_SECONDS)

        try:
            result = await self._with_session(target, work)
        except Exception as exc:
            logger.warning("mcp_call_failed", server=target.name, error=type(exc).__name__)
            return False, f"{target.name} couldn't be reached."
        return not bool(getattr(result, "is_error", False)), _text(result)


# Tests replace this with a fake.
client: Client = SdkClient()
