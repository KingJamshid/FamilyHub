"""The OpenAI provider's message mapping and streaming, with a fake client (no network)."""

from types import SimpleNamespace
from typing import Any

import httpx2
import openai

from app.models.base import ChatMessage, GenerationOptions, ToolCall, ToolSpec
from app.models.openai_provider import CUT_OFF, REFUSED, OpenAIProvider


def _delta(
    content: str | None = None,
    calls: list[Any] | None = None,
    finish: str | None = None,
    refusal: str | None = None,
) -> Any:
    delta = SimpleNamespace(content=content, tool_calls=calls, refusal=refusal)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=finish)], usage=None)


def _call(index: int, name: str | None, arguments: str) -> Any:
    return SimpleNamespace(index=index, function=SimpleNamespace(name=name, arguments=arguments))


USAGE = SimpleNamespace(choices=[], usage=SimpleNamespace(prompt_tokens=900, completion_tokens=80))


class FakeClient:
    def __init__(self, *streams: list[Any]) -> None:
        self.requests: list[dict[str, Any]] = []
        self._streams = list(streams)
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, **request: Any) -> Any:
        self.requests.append(request)
        chunks = self._streams.pop(0)

        async def stream() -> Any:
            for chunk in chunks:
                yield chunk

        return stream()


async def _run(
    provider: OpenAIProvider, messages: list[ChatMessage], tools: tuple[ToolSpec, ...] = ()
) -> list[Any]:
    return [
        c
        async for c in provider.stream(
            messages, model="gpt-5.4-mini", options=GenerationOptions(), tools=tools
        )
    ]


TOOL = ToolSpec("reminders_list", "List reminders", {"type": "object", "properties": {}})


async def test_streams_text_and_assembles_tool_calls() -> None:
    client = FakeClient(
        [
            _delta("Let me "),
            _delta("check."),
            _delta(calls=[_call(0, "reminders_list", '{"da'), _call(1, "web_fetch", "{}")]),
            _delta(calls=[_call(0, None, 'ys": 7}')], finish="tool_calls"),
            USAGE,
        ]
    )
    chunks = await _run(OpenAIProvider("k", client=client), [ChatMessage("user", "hi")], (TOOL,))
    assert "".join(c.text for c in chunks) == "Let me check."
    done = chunks[-1]
    assert done.tool_calls == (ToolCall("reminders_list", {"days": 7}), ToolCall("web_fetch", {}))
    assert done.usage.prompt_tokens == 900 and done.usage.completion_tokens == 80
    request = client.requests[0]
    assert request["tools"][0]["function"]["name"] == "reminders_list"
    assert request["stream_options"] == {"include_usage": True}


async def test_replays_tool_turns_with_matching_ids() -> None:
    client = FakeClient([_delta("Done.", finish="stop"), USAGE])
    history = [
        ChatMessage("system", "You are Jarvis."),
        ChatMessage("user", "What's on?"),
        ChatMessage(
            "assistant",
            "",
            tool_calls=(ToolCall("reminders_list", {}), ToolCall("web_fetch", {"url": "x"})),
        ),
        ChatMessage("tool", "Dentist at 3pm", tool_name="reminders_list"),
        # The second call was over the per-round cap and never ran.
        ChatMessage("user", "Thanks"),
    ]
    await _run(OpenAIProvider("k", client=client), history, (TOOL,))
    sent = client.requests[0]["messages"]
    assert sent[0] == {"role": "system", "content": "You are Jarvis."}
    ids = [c["id"] for c in sent[2]["tool_calls"]]
    assert sent[3] == {"role": "tool", "tool_call_id": ids[0], "content": "Dentist at 3pm"}
    assert sent[4] == {"role": "tool", "tool_call_id": ids[1], "content": "Not run."}
    assert sent[5] == {"role": "user", "content": "Thanks"}


async def test_without_tools_history_is_plain_text() -> None:
    client = FakeClient([_delta("Hi", finish="stop"), USAGE])
    history = [
        ChatMessage("assistant", "", tool_calls=(ToolCall("reminders_list", {}),)),
        ChatMessage("tool", "Dentist", tool_name="reminders_list"),
    ]
    await _run(OpenAIProvider("k", client=client), history)
    sent = client.requests[0]["messages"]
    assert all("tool_calls" not in m and m["role"] != "tool" for m in sent)
    assert "tools" not in client.requests[0]


async def test_refused_or_cut_off_answers_never_run_tools() -> None:
    refused = FakeClient(
        [_delta(refusal="No.", calls=[_call(0, "reminders_list", "{}")], finish="stop"), USAGE]
    )
    chunks = await _run(OpenAIProvider("k", client=refused), [ChatMessage("user", "x")], (TOOL,))
    assert chunks[-1].tool_calls == () and chunks[0].text == REFUSED
    cut = FakeClient([_delta(calls=[_call(0, "reminders_list", '{"da')], finish="length"), USAGE])
    chunks = await _run(OpenAIProvider("k", client=cut), [ChatMessage("user", "x")], (TOOL,))
    assert chunks[-1].tool_calls == () and chunks[0].text == CUT_OFF


async def test_key_check_names_the_problem() -> None:
    request = httpx2.Request("GET", "https://api.openai.com/v1/models/gpt-5.5")

    def client(status: int | None) -> Any:
        async def retrieve(model: str) -> Any:
            if status is None:
                return SimpleNamespace(id=model)
            error = {401: openai.AuthenticationError, 404: openai.NotFoundError}[status]
            raise error("nope", response=httpx2.Response(status, request=request), body=None)

        return SimpleNamespace(models=SimpleNamespace(retrieve=retrieve))

    assert await OpenAIProvider("k", client=client(None)).check("gpt-5.5") is None
    bad = await OpenAIProvider("k", client=client(401)).check("gpt-5.5")
    assert bad == "OpenAI didn't accept that API key."
    missing = await OpenAIProvider("k", client=client(404)).check("gpt-5.5")
    assert missing == "That model isn't available to this API key."
