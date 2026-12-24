"""Deterministic stand-ins for tests and offline development.

`FakeEmbedder` maps words to a hashed bag-of-words vector, so texts sharing words are
close in cosine space. `FakeLLM` records every prompt it receives (so tests can prove
what the model was and wasn't shown) and replies with a configurable function.
"""

import hashlib
import math
import re
from collections.abc import AsyncIterator, Callable, Sequence

from app.models.base import (
    ChatMessage,
    GenerationOptions,
    GenerationResult,
    StreamChunk,
    ToolCall,
    ToolSpec,
    Usage,
)

_WORD = re.compile(r"[a-z0-9]+")


def _default_reply(messages: Sequence[ChatMessage]) -> str:
    return f"(fake reply to: {messages[-1].content[:80]})"


class FakeLLM:
    name = "fake"
    is_local = True

    def __init__(self, reply: Callable[[Sequence[ChatMessage]], str] = _default_reply) -> None:
        self.reply = reply
        self.prompts: list[list[ChatMessage]] = []
        self.tools_offered: list[list[str]] = []
        # Tests script tool calls: given the messages and offered tools, return calls to
        # make (or None to answer normally). Called once per model round.
        self.tool_script: (
            Callable[[Sequence[ChatMessage], Sequence[ToolSpec]], list[ToolCall] | None] | None
        ) = None

    @property
    def last_prompt_text(self) -> str:
        return "\n".join(m.content for m in self.prompts[-1]) if self.prompts else ""

    @property
    def last_context_text(self) -> str:
        """Only what Jarvis supplied (system messages), excluding the user's own words."""
        if not self.prompts:
            return ""
        return "\n".join(m.content for m in self.prompts[-1] if m.role == "system")

    async def generate(
        self, messages: Sequence[ChatMessage], *, model: str, options: GenerationOptions
    ) -> GenerationResult:
        self.prompts.append(list(messages))
        return GenerationResult(self.reply(messages), model, self.name, Usage(10, 5, 1))

    async def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        model: str,
        options: GenerationOptions,
        tools: Sequence[ToolSpec] = (),
    ) -> AsyncIterator[StreamChunk]:
        self.prompts.append(list(messages))
        self.tools_offered.append([t.name for t in tools])
        calls = self.tool_script(messages, tools) if (self.tool_script and tools) else None
        if calls:
            yield StreamChunk(done=True, usage=Usage(10, 5, 1), tool_calls=tuple(calls))
            return
        for word in self.reply(messages).split(" "):
            yield StreamChunk(text=word + " ")
        yield StreamChunk(done=True, usage=Usage(10, 5, 1))


class FakeEmbedder:
    name = "fake"
    is_local = True

    def __init__(self, dimensions: int = 768) -> None:
        self.dimensions = dimensions

    async def embed(self, texts: Sequence[str], *, model: str) -> list[list[float]]:
        return [self._vector(t) for t in texts]

    def _vector(self, text: str) -> list[float]:
        vec = [0.0] * self.dimensions
        for word in _WORD.findall(text.lower()):
            if len(word) < 3:
                continue
            index = int(hashlib.sha256(word.encode()).hexdigest(), 16) % self.dimensions
            vec[index] += 1.0
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]
