"""Tool definitions (BUILD_SPEC §11, §68.10).

Every tool declares what it needs and how risky it is. The executor enforces all of it;
a tool's handler only runs after validation, permission, policy and confirmation checks.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config.settings import Settings
from app.integrations.secrets import SecretBox
from app.tenancy.catalogue import ALL_TENANT_TYPES
from app.tenancy.context import TenantContext


class Risk(StrEnum):
    LOW = "low"  # read-only, internal
    MEDIUM = "medium"  # creates or changes the member's own data
    HIGH = "high"  # external effect: sends, deletes, buys, controls devices


class ToolArgs(BaseModel):
    """Base for tool input schemas. Unknown fields are rejected (no smuggled arguments)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


@dataclass(frozen=True, slots=True)
class ToolContext:
    engine: AsyncEngine
    ctx: TenantContext
    settings: Settings
    secrets: SecretBox
    conversation_id: Any = None
    # True when the answer is seen by the whole family (the family WhatsApp group): only
    # family-shared data may be used, never anyone's personal accounts.
    family_only: bool = False


@dataclass(frozen=True, slots=True)
class ToolResult:
    ok: bool
    # Text for the model. Always passed back as untrusted content.
    content: str
    error_code: str | None = None
    # What happened, for the person (e.g. "Added “Dentist” … to Home"); never sent to
    # the model in place of `content`.
    done: str | None = None

    @classmethod
    def error(cls, code: str, message: str) -> "ToolResult":
        return cls(False, message, code)


Handler = Callable[[ToolContext, Any], Awaitable[ToolResult]]
Availability = Callable[[ToolContext], Awaitable[bool]]
Summary = Callable[[Any], str]


async def _always(_tool_ctx: ToolContext) -> bool:
    return True


@dataclass(frozen=True)
class ToolDefinition:
    name: str  # e.g. "web.search"
    version: int
    description: str  # what the model is told
    input_model: type[ToolArgs]
    handler: Handler
    permissions: tuple[str, ...]
    risk: Risk
    # Ask the member to confirm before running (always true for HIGH risk).
    requires_confirmation: bool = False
    # Children need a guardian's approval for this tool.
    child_requires_approval: bool = False
    # May run without a human in the loop (scheduled tasks, Phase 4b).
    autonomous: bool = False
    data_scopes: tuple[str, ...] = ()
    tenant_types: tuple[str, ...] = ALL_TENANT_TYPES
    timeout_seconds: float = 20.0
    # Whether the tool can be offered right now (e.g. a connection exists).
    available: Availability = _always
    # Human-readable description of a specific call, shown in confirmations.
    summarise: Summary = field(default=lambda args: "")
    # For tools described at runtime (MCP): the schema shown to the model. input_model
    # must then validate against the same schema.
    json_schema: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        if self.risk is Risk.HIGH and not self.requires_confirmation:
            raise ValueError(f"High-risk tool {self.name} must require confirmation")

    @property
    def model_name(self) -> str:
        """Name as shown to the model (dots aren't valid in function names)."""
        return self.name.replace(".", "_")

    def parameters_schema(self) -> dict[str, Any]:
        if self.json_schema is not None:  # tools described at runtime (MCP)
            return self.json_schema
        schema = self.input_model.model_json_schema()
        schema.pop("title", None)
        return schema
