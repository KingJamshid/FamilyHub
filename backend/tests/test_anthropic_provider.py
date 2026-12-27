"""The Claude provider's message mapping, with a fake Anthropic client (no network)."""

from types import SimpleNamespace
from typing import Any

import anthropic
import httpx2

from app.models.anthropic_provider import REFUSED, AnthropicProvider, cost
from app.models.base import ChatMessage, GenerationOptions, ToolCall, ToolSpec


class Block(SimpleNamespace):
    def model_dump(self, **_: Any) -> dict[str, Any]:
        return dict(vars(self))


class FakeStream:
    def __init__(self, texts: list[str], final: Any) -> None:
        self._texts, self._final = texts, final

    async def __aenter__(self) -> "FakeStream":
        return self

    async def __aexit__(self, *_: Any) -> None:
        return None

    def __aiter__(self) -> Any:
        async def events() -> Any:
            for t in self._texts:
                yield SimpleNamespace(type="text", text=t)

        return events()

    async def get_final_message(self) -> Any:
        return self._final


class FakeClient:
    def __init__(self, *responses: tuple[list[str], Any]) -> None:
        self.requests: list[dict[str, Any]] = []
        self._responses = list(responses)
        self.beta = SimpleNamespace(messages=SimpleNamespace(stream=self._stream))

    def _stream(self, **request: Any) -> FakeStream:
        self.requests.append(request)
        texts, final = self._responses.pop(0)
        return FakeStream(texts, final)


def _final(content: list[Block], stop: str = "end_turn") -> Any:
    return SimpleNamespace(
        content=content,
        stop_reason=stop,
        usage=SimpleNamespace(input_tokens=1000, output_tokens=200),
    )


async def _run(
    provider: AnthropicProvider, messages: list[ChatMessage], tools: tuple[ToolSpec, ...] = ()
) -> list[Any]:
    return [
        c
        async for c in provider.stream(
            messages, model="claude-opus-5", options=GenerationOptions(), tools=tools
        )
    ]


SEARCH = ToolSpec(
    "web_search", "Search the web", {"type": "object", "properties": {"q": {"type": "string"}}}
)


async def test_tool_turns_are_replayed_exactly_with_their_ids_and_thinking() -> None:
    thinking = Block(type="thinking", thinking="", signature="sig-123")
    call = Block(type="tool_use", id="toolu_1", name="web_search", input={"q": "tides"})
    client = FakeClient(
        ([], _final([thinking, call], "tool_use")),
        (["High tide ", "is at 3pm."], _final([Block(type="text", text="High tide is at 3pm.")])),
    )
    provider = AnthropicProvider("key", client=client)
    history = [
        ChatMessage("system", "Policy"),
        ChatMessage("system", "Context"),
        ChatMessage("user", "When is high tide?"),
    ]
    first = await _run(provider, history, (SEARCH,))
    assert first[-1].tool_calls == (ToolCall("web_search", {"q": "tides"}),)

    history += [
        ChatMessage("assistant", "", tool_calls=first[-1].tool_calls),
        ChatMessage("tool", "<untrusted_content>3pm</untrusted_content>", tool_name="web.search"),
    ]
    second = await _run(provider, history, (SEARCH,))
    request = client.requests[1]
    assert request["system"] == "Policy\n\nContext"
    assert request["messages"][1] == {"role": "assistant", "content": [vars(thinking), vars(call)]}
    assert request["messages"][2] == {
        "role": "user",
        "content": [
            {
                "type": "tool_result",
                "tool_use_id": "toolu_1",
                "content": "<untrusted_content>3pm</untrusted_content>",
            }
        ],
    }
    assert request["fallbacks"] == "default" and request["betas"] == [
        "server-side-fallback-2026-07-01"
    ]
    assert "".join(c.text for c in second) == "High tide is at 3pm."
    assert second[-1].usage.cost_estimate == cost("claude-opus-5", 1000, 200)


async def test_unanswered_calls_get_a_result_and_tool_free_turns_use_text() -> None:
    client = FakeClient(
        (
            [],
            _final(
                [
                    Block(type="tool_use", id="a", name="web_search", input={"q": "1"}),
                    Block(type="tool_use", id="b", name="web_search", input={"q": "2"}),
                ],
                "tool_use",
            ),
        ),
        (["ok"], _final([Block(type="text", text="ok")])),
        (["done"], _final([Block(type="text", text="done")])),
    )
    provider = AnthropicProvider("key", client=client)
    history = [ChatMessage("user", "Search twice")]
    calls = (await _run(provider, history, (SEARCH,)))[-1].tool_calls
    # The executor only ran the first call.
    history += [
        ChatMessage("assistant", "", tool_calls=calls),
        ChatMessage("tool", "one", tool_name="web.search"),
    ]
    await _run(provider, history, (SEARCH,))
    results = client.requests[1]["messages"][-1]["content"]
    assert [(r["tool_use_id"], r.get("is_error", False)) for r in results] == [
        ("a", False),
        ("b", True),
    ]
    # The final round offers no tools: earlier tool use is shown as plain text.
    await _run(provider, history, ())
    final = client.requests[2]
    assert "tools" not in final
    assert final["messages"][1]["content"].startswith("[used web_search with")
    assert final["messages"][2] == {"role": "user", "content": "Result from web.search:\none"}


async def test_refusals_never_run_tools() -> None:
    client = FakeClient(
        (
            [],
            _final(
                [Block(type="tool_use", id="x", name="web_search", input={"q": "half"})], "refusal"
            ),
        ),
    )
    chunks = await _run(
        AnthropicProvider("key", client=client), [ChatMessage("user", "...")], (SEARCH,)
    )
    assert chunks[0].text == REFUSED
    assert chunks[-1].tool_calls == ()


async def test_key_check_names_the_problem_without_echoing_the_key() -> None:
    request = httpx2.Request("GET", "https://api.anthropic.com/v1/models/claude-opus-5")

    def failing(status: int) -> Any:
        async def retrieve(model: str) -> Any:
            response = httpx2.Response(status, request=request)
            error = {401: anthropic.AuthenticationError, 404: anthropic.NotFoundError}[status]
            raise error("nope", response=response, body=None)

        return SimpleNamespace(models=SimpleNamespace(retrieve=retrieve))

    async def works(model: str) -> Any:
        return SimpleNamespace(id=model)

    ok = AnthropicProvider("k", client=SimpleNamespace(models=SimpleNamespace(retrieve=works)))
    assert await ok.check("claude-opus-5") is None
    bad_key = await AnthropicProvider("k", client=failing(401)).check("claude-opus-5")
    assert bad_key == "Anthropic didn't accept that API key."
    no_model = await AnthropicProvider("k", client=failing(404)).check("claude-opus-5")
    assert no_model == "That model isn't available to this API key."
