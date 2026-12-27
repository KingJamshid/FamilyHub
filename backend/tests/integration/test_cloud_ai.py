"""Privacy-aware routing to an optional cloud model (BUILD_SPEC §18, Phase 5).

The operator must enable a cloud model, then each family's owner decides: off (the
default), general questions only, or everything. A stand-in cloud model records what it
was sent, so the tests can prove family data never reaches it unless the family chose.
"""

from collections.abc import Iterator, Sequence
from typing import Any

import httpx
import pytest

from app.models.base import ChatMessage
from app.models.fake import FakeLLM
from app.models.services import AIServices, default_tools
from tests.integration.world import Actor, World


def _cloud_reply(messages: Sequence[ChatMessage]) -> str:
    return "Cloud answer"


@pytest.fixture
def cloud(fake_ai: AIServices, monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeLLM]:
    model = FakeLLM(_cloud_reply)
    model.name, model.is_local = "anthropic", False  # pyright: ignore[reportAttributeAccessIssue]
    router = fake_ai.router
    monkeypatch.setattr(router, "_cloud_llm", model)
    monkeypatch.setattr(router, "_cloud_model", "claude-opus-5")
    saved = fake_ai.tools
    fake_ai.tools = default_tools()
    yield model
    fake_ai.tools = saved


async def _set(client: httpx.AsyncClient, actor: Actor, policy: str) -> httpx.Response:
    return await client.put("/api/v1/ai/settings", json={"cloud_ai": policy}, headers=actor.headers)


async def _chat(
    client: httpx.AsyncClient, actor: Actor, content: str, conversation_id: str | None = None
) -> dict[str, Any]:
    body: dict[str, Any] = {"content": content}
    if conversation_id:
        body["conversation_id"] = conversation_id
    response = await client.post("/api/v1/chat", json=body, headers=actor.headers)
    assert response.status_code == 200, response.text
    return response.json()


def _sent(model: FakeLLM) -> str:
    return "\n".join(m.content for m in model.prompts[-1]) if model.prompts else ""


async def test_off_by_default_and_only_admins_can_change_it(world: World, cloud: FakeLLM) -> None:
    async with world.client() as client:
        before = (await client.get("/api/v1/ai/settings", headers=world.alice.headers)).json()
        reply = await _chat(client, world.alice, "What's the capital of Peru?")
        bob = await _set(client, world.bob, "all")  # an adult member, not an admin
        dan = await _set(client, world.dan, "all")
        alice = await _set(client, world.alice, "general")
        audit = (await client.get("/api/v1/audit", headers=world.alice.headers)).json()
    assert before == {
        "cloud_available": True,
        "cloud_model": "claude-opus-5",
        "cloud_ai": "off",
        "can_change": True,
    }
    assert cloud.prompts == []  # nothing went to the cloud
    assert "keeps AI on this computer" in reply["message"]["routing_reason"]
    assert bob.status_code == dan.status_code == 403
    assert alice.json()["cloud_ai"] == "general"
    assert any(e["event_type"] == "ai.cloud_policy_changed" for e in audit)


async def test_general_questions_go_to_the_cloud_with_internet_tools_only(
    world: World, cloud: FakeLLM
) -> None:
    async with world.client() as client:
        await _set(client, world.alice, "general")
        reply = await _chat(client, world.bob, "What's the capital of Peru?")
    assert reply["message"]["content"] == "Cloud answer"
    assert reply["message"]["model"] == "anthropic/claude-opus-5"
    assert "general question with no family data" in reply["message"]["routing_reason"]
    # Never the family's calendars, email, reminders or MCP tools.
    assert all(t.startswith("web_") for t in cloud.tools_offered[-1])


async def test_family_data_keeps_a_conversation_local(
    world: World, cloud: FakeLLM, fake_llm: FakeLLM
) -> None:
    async with world.client() as client:
        await _set(client, world.alice, "general")
        # "18-25 July" is a family memory in the test world: it's retrieved, so local.
        holiday = await _chat(client, world.alice, "When is our holiday in July?")
        assert holiday["message"]["model"] != "anthropic/claude-opus-5"
        assert "family data involved" in holiday["message"]["routing_reason"]
        # The rest of that conversation stays local too, even a general question.
        follow_up = await _chat(
            client, world.alice, "What's the capital of Peru?", holiday["conversation_id"]
        )
    assert follow_up["message"]["model"] != "anthropic/claude-opus-5"
    assert "18-25 July" not in _sent(cloud)


async def test_everything_mode_sends_family_context(world: World, cloud: FakeLLM) -> None:
    async with world.client() as client:
        await _set(client, world.alice, "all")
        reply = await _chat(client, world.alice, "When is our holiday in July?")
    assert reply["message"]["content"] == "Cloud answer"
    assert "allows cloud AI for everything" in reply["message"]["routing_reason"]
    assert "18-25 July" in _sent(cloud)  # the owner chose this


async def test_no_cloud_model_means_no_choice(world: World, fake_ai: AIServices) -> None:
    async with world.client() as client:
        settings = (await client.get("/api/v1/ai/settings", headers=world.alice.headers)).json()
    assert settings["cloud_available"] is False
    assert fake_ai.router.cloud_available is False
