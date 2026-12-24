"""Ollama provider (local models) for chat and embeddings."""

import json
import time
from collections.abc import AsyncIterator, Sequence
from typing import Any, cast

import httpx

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


def _message(m: ChatMessage) -> dict[str, Any]:
    out: dict[str, Any] = {"role": m.role, "content": m.content}
    if m.tool_calls:
        out["tool_calls"] = [
            {"function": {"name": c.name, "arguments": c.arguments}} for c in m.tool_calls
        ]
    if m.tool_name:
        out["tool_name"] = m.tool_name
    return out


def _tool_calls(message: dict[str, Any]) -> tuple[ToolCall, ...]:
    calls: list[ToolCall] = []
    raw_calls: list[dict[str, Any]] = message.get("tool_calls") or []
    for raw in raw_calls:
        function: dict[str, Any] = raw.get("function") or {}
        name = function.get("name")
        arguments: Any = function.get("arguments") or {}
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except json.JSONDecodeError:
                arguments = {}
        if isinstance(arguments, dict) and name:
            calls.append(ToolCall(str(name), cast(dict[str, Any], arguments)))
    return tuple(calls)


def _payload(
    messages: Sequence[ChatMessage],
    model: str,
    options: GenerationOptions,
    *,
    stream: bool,
    tools: Sequence[ToolSpec] = (),
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": model,
        "messages": [_message(m) for m in messages],
        "stream": stream,
        # Reasoning models can "think" first; we never expose chain-of-thought (§32), and
        # on CPU it would make replies much slower.
        "think": False,
        "options": {"temperature": options.temperature, "num_predict": options.max_tokens},
    }
    if tools:
        payload["tools"] = [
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
    return payload


def _usage(data: dict[str, Any], started: float) -> Usage:
    return Usage(
        prompt_tokens=data.get("prompt_eval_count"),
        completion_tokens=data.get("eval_count"),
        duration_ms=int((time.perf_counter() - started) * 1000),
    )


class OllamaProvider:
    name = "ollama"
    is_local = True

    def __init__(self, base_url: str, *, timeout: float, dimensions: int) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = httpx.Timeout(timeout, connect=5.0)
        self.dimensions = dimensions

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self._base_url, timeout=self._timeout)

    async def generate(
        self, messages: Sequence[ChatMessage], *, model: str, options: GenerationOptions
    ) -> GenerationResult:
        started = time.perf_counter()
        try:
            async with self._client() as client:
                response = await client.post(
                    "/api/chat", json=_payload(messages, model, options, stream=False)
                )
                response.raise_for_status()
        except httpx.HTTPError as exc:
            raise ModelUnavailableError(f"Ollama request failed: {type(exc).__name__}") from exc
        data = response.json()
        return GenerationResult(
            text=data.get("message", {}).get("content", ""),
            model=model,
            provider=self.name,
            usage=_usage(data, started),
        )

    async def stream(
        self,
        messages: Sequence[ChatMessage],
        *,
        model: str,
        options: GenerationOptions,
        tools: Sequence[ToolSpec] = (),
    ) -> AsyncIterator[StreamChunk]:
        started = time.perf_counter()
        try:
            async with (
                self._client() as client,
                client.stream(
                    "POST",
                    "/api/chat",
                    json=_payload(messages, model, options, stream=True, tools=tools),
                ) as response,
            ):
                if response.status_code >= 400:
                    raise ModelUnavailableError(f"Ollama returned {response.status_code}")
                async for line in response.aiter_lines():
                    if not line.strip():
                        continue
                    data = json.loads(line)
                    if data.get("error"):
                        raise ModelUnavailableError("Ollama reported an error")
                    message = data.get("message", {})
                    text = message.get("content", "")
                    calls = _tool_calls(message)
                    if data.get("done"):
                        yield StreamChunk(
                            text=text, done=True, usage=_usage(data, started), tool_calls=calls
                        )
                        return
                    if text or calls:
                        yield StreamChunk(text=text, tool_calls=calls)
        except httpx.HTTPError as exc:
            raise ModelUnavailableError(f"Ollama request failed: {type(exc).__name__}") from exc

    async def embed(self, texts: Sequence[str], *, model: str) -> list[list[float]]:
        try:
            async with self._client() as client:
                response = await client.post(
                    "/api/embed", json={"model": model, "input": list(texts)}
                )
                response.raise_for_status()
        except httpx.HTTPError as exc:
            raise ModelUnavailableError(f"Ollama embed failed: {type(exc).__name__}") from exc
        vectors: list[list[float]] = response.json().get("embeddings", [])
        if len(vectors) != len(texts) or any(len(v) != self.dimensions for v in vectors):
            raise ModelUnavailableError(
                f"Embedding model returned unexpected dimensions (expected {self.dimensions})"
            )
        return vectors

    async def installed_models(self) -> set[str]:
        try:
            async with self._client() as client:
                response = await client.get("/api/tags")
                response.raise_for_status()
        except httpx.HTTPError as exc:
            raise ModelUnavailableError("Ollama is not reachable") from exc
        names: set[str] = set()
        for m in response.json().get("models", []):
            name = str(m.get("name", ""))
            names.add(name)
            names.add(name.removesuffix(":latest"))
        return names
