"""OpenAI (ChatGPT models) as an optional cloud chat provider (BUILD_SPEC §17-18, Phase 5).

The same rules as Claude apply (app/models/cloud.py): only on a server that allows cloud
models, with the family's own key, under the family's policy.

Mapping Jarvis's provider-neutral messages to Chat Completions:
* system messages -> one leading system message;
* an assistant turn that called tools -> `tool_calls` with ids generated here, and each
  tool result -> a `tool` message answering the next id, in order;
* calls the executor didn't run still get a "Not run." result (every id needs one).
When no tools are offered, earlier tool turns are rendered as plain text instead.
"""

import json
import time
from collections.abc import AsyncIterator, Sequence
from typing import Any, cast

import openai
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

# Reasoning tokens count towards the limit, so the local models' small default is too low.
MAX_TOKENS = 16000
REFUSED = "Sorry, I can't help with that one."
CUT_OFF = "Sorry, that answer ran too long to finish. Could you ask a narrower question?"


class OpenAIProvider:
    name = "openai"
    is_local = False

    def __init__(self, api_key: str, *, client: Any = None) -> None:
        self._client: Any = client or openai.AsyncOpenAI(api_key=api_key)

    @staticmethod
    def _convert(messages: Sequence[ChatMessage], with_tools: bool) -> list[dict[str, Any]]:
        system = "\n\n".join(m.content for m in messages if m.role == "system")
        out: list[dict[str, Any]] = [{"role": "system", "content": system}] if system else []
        pending: list[str] = []  # tool call ids still waiting for a result
        count = 0

        def close_pending() -> None:
            out.extend({"role": "tool", "tool_call_id": i, "content": "Not run."} for i in pending)
            pending.clear()

        for m in messages:
            if m.role == "system":
                continue
            if m.role == "tool":
                if pending:
                    out.append(
                        {"role": "tool", "tool_call_id": pending.pop(0), "content": m.content}
                    )
                else:
                    out.append(
                        {"role": "user", "content": f"Result from {m.tool_name}:\n{m.content}"}
                    )
                continue
            close_pending()
            if m.role == "assistant" and m.tool_calls and with_tools:
                calls: list[dict[str, Any]] = []
                for c in m.tool_calls:
                    count += 1
                    call_id = f"call_{count}"
                    pending.append(call_id)
                    calls.append(
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {"name": c.name, "arguments": json.dumps(c.arguments)},
                        }
                    )
                out.append({"role": "assistant", "content": m.content or None, "tool_calls": calls})
            elif m.role == "assistant" and m.tool_calls:
                used = "; ".join(
                    f"used {c.name} with {json.dumps(c.arguments)}" for c in m.tool_calls
                )
                out.append({"role": "assistant", "content": f"{m.content}\n[{used}]".strip()})
            elif m.content:
                out.append({"role": m.role, "content": m.content})
        close_pending()
        return out

    async def check(self, model: str) -> str | None:
        """None if this key can use `model`; otherwise a message safe to show."""
        try:
            await self._client.models.retrieve(model)
        except openai.AuthenticationError:
            return "OpenAI didn't accept that API key."
        except openai.PermissionDeniedError:
            return "That API key isn't allowed to use this model."
        except openai.NotFoundError:
            return "That model isn't available to this API key."
        except openai.APIConnectionError:
            return "Couldn't reach OpenAI to check the key. Try again."
        except openai.APIStatusError as exc:
            return f"OpenAI returned an error ({exc.status_code}). Try again."
        return None

    async def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        model: str,
        options: GenerationOptions,
        tools: Sequence[ToolSpec] = (),
    ) -> AsyncIterator[StreamChunk]:
        del options  # sampling is fixed by reasoning models; the token limit is set above
        started = time.perf_counter()
        request: dict[str, Any] = {
            "model": model,
            "messages": self._convert(messages, bool(tools)),
            "max_completion_tokens": MAX_TOKENS,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if tools:
            request["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.parameters,
                    },
                }
                for t in tools
            ]
        wrote = False
        refused = False
        finish: str | None = None
        parts: dict[int, list[str]] = {}  # tool call index -> [name, arguments]
        usage: Any = None
        try:
            stream = await self._client.chat.completions.create(**request)
            async for chunk in stream:
                if chunk.usage is not None:
                    usage = chunk.usage
                for choice in chunk.choices:
                    delta = choice.delta
                    if delta.content:
                        wrote = True
                        yield StreamChunk(text=delta.content)
                    if delta.refusal:
                        refused = True
                    for call in delta.tool_calls or ():
                        part = parts.setdefault(call.index, ["", ""])
                        if call.function is not None:
                            part[0] += call.function.name or ""
                            part[1] += call.function.arguments or ""
                    if choice.finish_reason:
                        finish = choice.finish_reason
        except openai.APIConnectionError as exc:
            raise ModelUnavailableError("Couldn't reach OpenAI") from exc
        except openai.RateLimitError as exc:
            raise ModelUnavailableError("OpenAI is busy (rate limited)") from exc
        except openai.APIStatusError as exc:
            logger.warning("openai_request_failed", status=exc.status_code)
            raise ModelUnavailableError(f"OpenAI returned {exc.status_code}") from exc
        calls: list[ToolCall] = []
        if refused or finish == "content_filter":
            # Never run a tool from a refused or filtered answer.
            if not wrote:
                yield StreamChunk(text=REFUSED)
        elif finish == "length":
            # Tool arguments may be cut off mid-way, so none are run.
            if not wrote:
                yield StreamChunk(text=CUT_OFF)
        else:
            for _index, (name, arguments) in sorted(parts.items()):
                try:
                    parsed: object = json.loads(arguments or "{}")
                except json.JSONDecodeError:
                    logger.warning("openai_tool_arguments_invalid", tool=name)
                    continue
                if name and isinstance(parsed, dict):
                    calls.append(ToolCall(name, cast(dict[str, Any], parsed)))
        yield StreamChunk(
            done=True,
            tool_calls=tuple(calls),
            usage=Usage(
                prompt_tokens=getattr(usage, "prompt_tokens", None),
                completion_tokens=getattr(usage, "completion_tokens", None),
                duration_ms=int((time.perf_counter() - started) * 1000),
                # No cost estimate: prices aren't recorded for OpenAI models (tokens are).
            ),
        )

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
