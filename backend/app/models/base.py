"""Provider-neutral interfaces for language and embedding models (BUILD_SPEC §16).

The application depends only on these protocols. Ollama is the first implementation;
cloud providers (Phase 5) implement the same interfaces, so the model is replaceable.
"""

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

Role = Literal["system", "user", "assistant", "tool"]


@dataclass(frozen=True, slots=True)
class ToolCall:
    """A model's request to run a tool. Only a proposal: the backend decides (§68.10)."""

    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """A tool as offered to a model (MCP/OpenAI-compatible shape: name, description, schema)."""

    name: str
    description: str
    parameters: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ChatMessage:
    role: Role
    content: str
    # Assistant messages that requested tools, and the tool a "tool" message answers.
    tool_calls: tuple[ToolCall, ...] = ()
    tool_name: str | None = None


@dataclass(frozen=True, slots=True)
class GenerationOptions:
    temperature: float = 0.3
    max_tokens: int = 800


@dataclass(slots=True)
class Usage:
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    duration_ms: int | None = None
    # Estimated cost in US dollars (cloud providers; local models cost nothing).
    cost_estimate: float = 0.0


@dataclass(frozen=True, slots=True)
class StreamChunk:
    """A piece of streamed output. The final chunk has `done=True` and carries usage."""

    text: str = ""
    done: bool = False
    usage: Usage = field(default_factory=Usage)
    tool_calls: tuple[ToolCall, ...] = ()


@dataclass(frozen=True, slots=True)
class GenerationResult:
    text: str
    model: str
    provider: str
    usage: Usage


class ModelUnavailableError(Exception):
    """The provider couldn't be reached or the model isn't installed."""


class LLMProvider(Protocol):
    name: str
    is_local: bool

    async def generate(
        self, messages: Sequence[ChatMessage], *, model: str, options: GenerationOptions
    ) -> GenerationResult: ...

    def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        model: str,
        options: GenerationOptions,
        tools: Sequence[ToolSpec] = (),
    ) -> AsyncIterator[StreamChunk]: ...


class EmbeddingProvider(Protocol):
    name: str
    is_local: bool
    dimensions: int

    async def embed(self, texts: Sequence[str], *, model: str) -> list[list[float]]: ...
