"""Claude (Anthropic) as an optional cloud chat provider (BUILD_SPEC §17-18, Phase 5).

Used only when the operator allows cloud models and the family's owner added the
family's own key and chose to (app/models/cloud.py, and the policy in conversations).

Mapping Jarvis's provider-neutral messages to the Messages API:
* system messages -> the top-level `system` prompt;
* an assistant turn that called tools -> its original content blocks, replayed exactly
  (tool_use ids, and thinking blocks, which Claude needs back unchanged in a tool loop);
* tool results -> `tool_result` blocks in one user message, matched by id.
A turn this provider didn't produce (or when no tools are offered) is rendered as plain
text instead, which the API always accepts.
"""

import json
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Sequence
from typing import Any, cast

import anthropic
import structlog

from app.models.base import (
    ChatMessage,
    GenerationOptions,
    GenerationResult,
    ModelUnavailableError,
    StreamChunk,
    ToolCall,
    ToolSpec,
    Usage,
)

logger = structlog.get_logger(__name__)

DEFAULT_MODEL = "claude-opus-5"
# Thinking counts towards max_tokens, so the local models' small default is far too low.
MAX_TOKENS = 16000
# US dollars per million tokens (input, output), for the usage record's estimate.
PRICES: dict[str, tuple[float, float]] = {
    "claude-opus-5": (5.0, 25.0),
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5": (2.0, 10.0),
    "claude-haiku-4-5": (1.0, 5.0),
}
REFUSED = "Sorry, I can't help with that one."
# Refused requests are retried on a suitable fallback model, server-side.
FALLBACK_BETA = "server-side-fallback-2026-07-01"


def _signature(calls: Sequence[ToolCall]) -> str:
    return json.dumps([[c.name, c.arguments] for c in calls], sort_keys=True, default=str)


def cost(model: str, input_tokens: int, output_tokens: int) -> float:
    price_in, price_out = PRICES.get(model, PRICES[DEFAULT_MODEL])
    return (input_tokens * price_in + output_tokens * price_out) / 1_000_000


class AnthropicProvider:
    name = "anthropic"
    is_local = False

    def __init__(self, api_key: str, *, client: Any = None) -> None:
        self._client: Any = client or anthropic.AsyncAnthropic(api_key=api_key)
        # Raw assistant content of recent tool turns, so they can be replayed exactly.
        self._turns: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()

    def _remember(self, calls: Sequence[ToolCall], content: list[dict[str, Any]]) -> None:
        self._turns[_signature(calls)] = content
        while len(self._turns) > 256:
            self._turns.popitem(last=False)

    def _convert(
        self, messages: Sequence[ChatMessage], with_tools: bool
    ) -> tuple[str, list[dict[str, Any]]]:
        system = "\n\n".join(m.content for m in messages if m.role == "system")
        out: list[dict[str, Any]] = []
        pending: list[str] = []  # tool_use ids still waiting for a result

        def close_pending() -> None:
            # Calls the executor didn't run (over the per-round cap) still need a result.
            if pending:
                last = out[-1] if out else None
                if last and last["role"] == "user" and isinstance(last["content"], list):
                    # Same message as the turn's other results.
                    cast(list[dict[str, Any]], last["content"]).extend(
                        {
                            "type": "tool_result",
                            "tool_use_id": i,
                            "content": "Not run.",
                            "is_error": True,
                        }
                        for i in pending
                    )
                    pending.clear()
                    return
                results = [
                    {
                        "type": "tool_result",
                        "tool_use_id": i,
                        "content": "Not run.",
                        "is_error": True,
                    }
                    for i in pending
                ]
                out.append({"role": "user", "content": results})
                pending.clear()

        for m in messages:
            if m.role == "system":
                continue
            if m.role == "tool":
                if pending:
                    block = {
                        "type": "tool_result",
                        "tool_use_id": pending.pop(0),
                        "content": m.content,
                    }
                    last = out[-1] if out else None
                    if last and last["role"] == "user" and isinstance(last["content"], list):
                        results = cast(list[dict[str, Any]], last["content"])
                        results.append(block)  # all results of a turn in one message
                    else:
                        out.append({"role": "user", "content": [block]})
                else:
                    out.append(
                        {"role": "user", "content": f"Result from {m.tool_name}:\n{m.content}"}
                    )
                continue
            close_pending()
            if m.role == "assistant" and m.tool_calls:
                raw = self._turns.get(_signature(m.tool_calls)) if with_tools else None
                if raw is not None:
                    out.append({"role": "assistant", "content": raw})
                    pending.extend(b["id"] for b in raw if b.get("type") == "tool_use")
                else:
                    used = "; ".join(
                        f"used {c.name} with {json.dumps(c.arguments)}" for c in m.tool_calls
                    )
                    out.append({"role": "assistant", "content": f"{m.content}\n[{used}]".strip()})
            elif m.content:
                out.append({"role": m.role, "content": m.content})
        close_pending()
        return system, out

    async def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        model: str,
        options: GenerationOptions,
        tools: Sequence[ToolSpec] = (),
    ) -> AsyncIterator[StreamChunk]:
        del options  # sampling settings are fixed by the model; max_tokens is set above
        started = time.perf_counter()
        system, converted = self._convert(messages, bool(tools))
        request: dict[str, Any] = {
            "model": model,
            "max_tokens": MAX_TOKENS,
            "messages": converted,
            "betas": [FALLBACK_BETA],
            "fallbacks": "default",
        }
        if system:
            request["system"] = system
        if tools:
            request["tools"] = [
                {"name": t.name, "description": t.description, "input_schema": t.parameters}
                for t in tools
            ]
        wrote = False
        try:
            async with self._client.beta.messages.stream(**request) as stream:
                async for event in stream:
                    if event.type == "text" and event.text:
                        wrote = True
                        yield StreamChunk(text=event.text)
                final = await stream.get_final_message()
        except anthropic.APIConnectionError as exc:
            raise ModelUnavailableError("Couldn't reach Claude") from exc
        except anthropic.RateLimitError as exc:
            raise ModelUnavailableError("Claude is busy (rate limited)") from exc
        except anthropic.APIStatusError as exc:
            logger.warning("claude_request_failed", status=exc.status_code)
            raise ModelUnavailableError(f"Claude returned {exc.status_code}") from exc
        calls = tuple(
            ToolCall(str(b.name), dict(b.input or {}))
            for b in final.content
            if b.type == "tool_use"
        )
        if final.stop_reason == "refusal":
            calls = ()  # a refusal can cut a tool call off mid-input: never run it
            if not wrote:
                yield StreamChunk(text=REFUSED)
        if calls:
            self._remember(
                calls, [b.model_dump(mode="json", exclude_none=True) for b in final.content]
            )
        usage = final.usage
        yield StreamChunk(
            done=True,
            tool_calls=calls,
            usage=Usage(
                prompt_tokens=usage.input_tokens,
                completion_tokens=usage.output_tokens,
                duration_ms=int((time.perf_counter() - started) * 1000),
                cost_estimate=cost(model, usage.input_tokens or 0, usage.output_tokens or 0),
            ),
        )

    async def check(self, model: str) -> str | None:
        """None if this key can use `model`; otherwise a message safe to show."""
        try:
            await self._client.models.retrieve(model)
        except anthropic.AuthenticationError:
            return "Anthropic didn't accept that API key."
        except anthropic.PermissionDeniedError:
            return "That API key isn't allowed to use this model."
        except anthropic.NotFoundError:
            return "That model isn't available to this API key."
        except anthropic.APIConnectionError:
            return "Couldn't reach Anthropic to check the key. Try again."
        except anthropic.APIStatusError as exc:
            return f"Anthropic returned an error ({exc.status_code}). Try again."
        return None

    async def generate(
        self, messages: Sequence[ChatMessage], *, model: str, options: GenerationOptions
    ) -> GenerationResult:
        parts: list[str] = []
        usage = Usage()
        async for chunk in self.stream(messages, model=model, options=options):
            parts.append(chunk.text)
            if chunk.done:
                usage = chunk.usage
        return GenerationResult("".join(parts), model, self.name, usage)
