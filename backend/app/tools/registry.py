"""Tool registry: the closed set of tools the agent may be offered."""

from collections.abc import Iterable

from app.models.base import ToolSpec
from app.tools.base import ToolContext, ToolDefinition


class ToolRegistry:
    def __init__(self, tools: Iterable[ToolDefinition] = ()) -> None:
        self._tools: dict[str, ToolDefinition] = {}
        for tool in tools:
            self.register(tool)

    def register(self, tool: ToolDefinition) -> None:
        if tool.name in self._tools or any(
            t.model_name == tool.model_name for t in self._tools.values()
        ):
            raise ValueError(f"Duplicate tool {tool.name}")
        self._tools[tool.name] = tool

    def get(self, name: str) -> ToolDefinition | None:
        """Look up by internal ("web.search") or model-facing ("web_search") name."""
        if name in self._tools:
            return self._tools[name]
        return next((t for t in self._tools.values() if t.model_name == name), None)

    def all(self) -> list[ToolDefinition]:
        return list(self._tools.values())

    async def available_for(self, tool_ctx: ToolContext) -> list[ToolDefinition]:
        """Tools this member may use right now. Others are never shown to the model."""
        ctx = tool_ctx.ctx
        offered: list[ToolDefinition] = []
        for tool in self._tools.values():
            if ctx.tenant_type not in tool.tenant_types:
                continue
            if not all(ctx.has(p) for p in tool.permissions):
                continue
            if await tool.available(tool_ctx):
                offered.append(tool)
        return offered


def specs(tools: Iterable[ToolDefinition]) -> list[ToolSpec]:
    return [ToolSpec(t.model_name, t.description, t.parameters_schema()) for t in tools]
