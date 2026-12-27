"""The task tools in chat: what's left to do, adding a task, ticking one off (§22)."""

from collections.abc import Iterator, Sequence
from typing import Any

import httpx
import pytest

from app.models.base import ChatMessage, ToolCall, ToolSpec
from app.models.fake import FakeLLM
from app.models.services import AIServices, default_tools
from tests.integration.world import Actor, World


@pytest.fixture
def task_tools(fake_ai: AIServices, fake_llm: FakeLLM) -> Iterator[None]:
    saved = fake_ai.tools
    fake_ai.tools = default_tools()
    yield
    fake_ai.tools = saved
    fake_llm.tool_script = None


def _calls(*rounds: list[ToolCall]) -> Any:
    queue = list(rounds)

    def script(_m: Sequence[ChatMessage], _t: Sequence[ToolSpec]) -> list[ToolCall] | None:
        return queue.pop(0) if queue else None

    return script


async def _tool(client: httpx.AsyncClient, fake_llm: FakeLLM, actor: Actor, call: ToolCall) -> str:
    fake_llm.tool_script = _calls([call])
    response = await client.post("/api/v1/chat", json={"content": "go"}, headers=actor.headers)
    assert response.status_code == 200, response.text
    return "\n".join(m.content for m in fake_llm.prompts[-1] if m.role == "tool")


@pytest.mark.usefixtures("task_tools")
async def test_add_list_and_tick_off_tasks(world: World, fake_llm: FakeLLM) -> None:
    async with world.client() as client:
        added = await _tool(
            client,
            fake_llm,
            world.alice,
            ToolCall(
                "tasks_create",
                {"title": "Sign the trip form", "due": "2027-01-08T09:00", "for_person": "Dan"},
            ),
        )
        dans = await _tool(client, fake_llm, world.dan, ToolCall("tasks_list", {}))
        task_id = dans.split("Sign the trip form", 1)[1].split("(id: ", 1)[1].split(")", 1)[0]
        franks = await _tool(client, fake_llm, world.frank, ToolCall("tasks_list", {}))
        done = await _tool(
            client, fake_llm, world.dan, ToolCall("tasks_complete", {"task_id": task_id})
        )
        after = await _tool(
            client, fake_llm, world.alice, ToolCall("tasks_list", {"person": "Dan"})
        )
        unknown = await _tool(
            client, fake_llm, world.alice, ToolCall("tasks_list", {"person": "Nobody"})
        )
    assert "Added the task: [to do] Sign the trip form" in added
    assert "for Dan" in added and "due Fri 08 Jan 09:00" in added
    assert "Sign the trip form" in dans  # assigned to him, so he sees it
    assert "Sign the trip form" not in franks  # another family
    assert "Ticked off" in done or "waiting for a parent" in done
    assert "[to do] Sign the trip form" not in after
    assert "There's no one called “Nobody”" in unknown
