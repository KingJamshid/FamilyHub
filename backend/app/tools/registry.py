"""Tool registry: the closed set of tools the agent may be offered.

Built-in tools are registered once. Tenant-specific tools (MCP servers a family owner
switched on) come from *sources* asked per request, so one family's tools are never
visible to another. Every tool, whatever its source, goes through the same executor.
"""

from collections.abc import Awaitable, Callable, Iterable, Sequence

from app.models.base import ToolSpec
from app.tools.base import ToolContext, ToolDefinition

# Returns the extra tools for this member's tenant (may be empty).
ToolSource = Callable[[ToolContext], Awaitable[Sequence[ToolDefinition]]]


class ToolRegistry:
    def __init__(
        self, tools: Iterable[ToolDefinition] = (), sources: Iterable[ToolSource] = ()
    ) -> None:
        self._tools: dict[str, ToolDefinition] = {}
        self._sources: list[ToolSource] = list(sources)
        for tool in tools:
            self.register(tool)

    def register(self, tool: ToolDefinition) -> None:
        if tool.name in self._tools or any(
            t.model_name == tool.model_name for t in self._tools.values()
        ):
            raise ValueError(f"Duplicate tool {tool.name}")
        self._tools[tool.name] = tool

    def add_source(self, source: ToolSource) -> None:
        self._sources.append(source)

    def get(self, name: str) -> ToolDefinition | None:
        """A built-in tool, by internal ("web.search") or model-facing ("web_search") name."""
        if name in self._tools:
            return self._tools[name]
        return next((t for t in self._tools.values() if t.model_name == name), None)

    async def _dynamic(self, tool_ctx: ToolContext) -> list[ToolDefinition]:
        found: list[ToolDefinition] = []
        for source in self._sources:
            found += [t for t in await source(tool_ctx) if self.get(t.name) is None]
        return found

    async def lookup(self, tool_ctx: ToolContext, name: str) -> ToolDefinition | None:
        """Any tool this tenant has, built-in or from a source."""
        tool = self.get(name)
        if tool is not None:
            return tool
        return next(
            (t for t in await self._dynamic(tool_ctx) if name in (t.name, t.model_name)), None
        )

    def all(self) -> list[ToolDefinition]:
        return list(self._tools.values())

    async def available_for(self, tool_ctx: ToolContext) -> list[ToolDefinition]:
        """Tools this member may use right now. Others are never shown to the model."""
        ctx = tool_ctx.ctx
        offered: list[ToolDefinition] = []
        for tool in [*self._tools.values(), *await self._dynamic(tool_ctx)]:
            if ctx.tenant_type not in tool.tenant_types:
                continue
            if not all(ctx.has(p) for p in tool.permissions):
                continue
            if await tool.available(tool_ctx):
                offered.append(tool)
        return offered


def specs(tools: Iterable[ToolDefinition]) -> list[ToolSpec]:
    return [ToolSpec(t.model_name, t.description, t.parameters_schema()) for t in tools]
