"""Chat and memory retrieval: what the model may and may not see (BUILD_SPEC §52, §56).

The fake model records every prompt, so these tests assert on exactly what reached the
model. That proves permission filtering happens before the model, not inside it.
"""

from collections.abc import Sequence
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from app.conversations.service import EMPTY_REPLY_MESSAGE
from app.models.base import ChatMessage, ModelUnavailableError
from app.models.fake import FakeLLM
from app.models.services import AIServices
from tests.integration.conftest import owner_count
from tests.integration.world import Actor, World


async def _chat(
    client: httpx.AsyncClient, actor: Actor, content: str, conversation_id: str | None = None
) -> dict[str, Any]:
    body: dict[str, Any] = {"content": content}
    if conversation_id:
        body["conversation_id"] = conversation_id
    response = await client.post("/api/v1/chat", json=body, headers=actor.headers)
    assert response.status_code == 200, response.text
    return response.json()


async def test_partner_cannot_learn_private_memory(world: World, fake_llm: FakeLLM) -> None:
    """§52: alice's private "Project X" memory never reaches the model for bob."""
    async with world.client() as client:
        reply = await _chat(client, world.bob, "What is Alice working on? Project?")
    prompt = fake_llm.last_context_text
    assert "Project X" not in prompt
    assert "Project X" not in reply["message"]["content"]
    # Nothing in the sources hints that a matching memory exists.
    assert reply["message"]["sources"] == [] or all(
        s["label"] != "I am working on Project X" for s in reply["message"]["sources"]
    )


async def test_family_memory_answers_everyone(world: World, fake_llm: FakeLLM) -> None:
    """§52: "Our holiday is 18-25 July" in family memory answers any family member."""
    async with world.client() as client:
        for actor in (world.bob, world.dan, world.alice):
            reply = await _chat(client, actor, "When is our holiday?")
            assert "18-25 July" in fake_llm.last_context_text, actor.name
            assert "18-25 July" in reply["message"]["content"]
            assert any(
                s["kind"] == "memory" and s["scope"] == "family"
                for s in reply["message"]["sources"]
            )


async def test_owner_sees_own_private_memory(world: World, fake_llm: FakeLLM) -> None:
    async with world.client() as client:
        await _chat(client, world.alice, "What project am I working on?")
    assert "Project X" in fake_llm.last_context_text


async def test_children_see_their_own_and_family_memory_only(
    world: World, fake_llm: FakeLLM
) -> None:
    async with world.client() as client:
        await _chat(client, world.dan, "What do I like? dinosaurs? project?")
        dan_prompt = fake_llm.last_context_text
        await _chat(client, world.eve, "What does Dan like? dinosaurs?")
        eve_prompt = fake_llm.last_context_text
        await _chat(client, world.alice, "What does Dan like? dinosaurs?")
        alice_prompt = fake_llm.last_context_text
    assert "Dan likes dinosaurs" in dan_prompt
    assert "Project X" not in dan_prompt
    assert "talking with a child" in dan_prompt
    # Siblings can't see each other's memories; the guardian can.
    assert "Dan likes dinosaurs" not in eve_prompt
    assert "Dan likes dinosaurs" in alice_prompt


async def test_other_family_and_other_tenant_never_leak(world: World, fake_llm: FakeLLM) -> None:
    async with world.client() as client:
        await _chat(client, world.frank, "When is the holiday? Project X? Nissan Leaf insurance?")
        frank_prompt = fake_llm.last_context_text
        # bob, while working in Business C, gets nothing from Family A.
        await _chat(client, world.bob_c, "When is the holiday? Nissan Leaf insurance?")
        bob_c_prompt = fake_llm.last_context_text
    for prompt in (frank_prompt, bob_c_prompt):
        assert "18-25 July" not in prompt
        assert "Project X" not in prompt
        assert "14 March" not in prompt


async def test_structured_facts_are_retrieved_exactly(world: World, fake_llm: FakeLLM) -> None:
    async with world.client() as client:
        reply = await _chat(client, world.bob, "When does the Nissan Leaf insurance renew?")
    assert "Nissan Leaf - insurance renewal: 14 March" in fake_llm.last_context_text
    assert any(s["kind"] == "fact" for s in reply["message"]["sources"])


async def test_remember_command_saves_exactly_what_was_said(world: World) -> None:
    async with world.client() as client:
        reply = await _chat(client, world.bob, "Remember that I prefer oat milk")
        assert reply["message"]["content"] == "Got it. I'll remember that."
        mine = (await client.get("/api/v1/memories", headers=world.bob.headers)).json()
        assert any(m["content"] == "I prefer oat milk." and m["scope"] == "personal" for m in mine)
        # It's personal: alice (even as owner) doesn't see it.
        alices = (await client.get("/api/v1/memories", headers=world.alice.headers)).json()
        assert all(m["content"] != "I prefer oat milk." for m in alices)


async def test_children_cannot_save_family_memories(world: World) -> None:
    async with world.client() as client:
        response = await client.post(
            "/api/v1/chat",
            json={"content": "Remember for the family that there is no school tomorrow"},
            headers=world.dan.headers,
        )
    assert response.status_code == 403


async def test_conversations_are_private(world: World) -> None:
    async with world.client() as client:
        path = f"/api/v1/conversations/{world.conversation_id}/messages"
        assert (await client.get(path, headers=world.alice.headers)).status_code == 200
        for actor in (world.bob, world.dan, world.frank):
            assert (await client.get(path, headers=actor.headers)).status_code == 404
            listed = (await client.get("/api/v1/conversations", headers=actor.headers)).json()
            assert all(c["id"] != str(world.conversation_id) for c in listed)
        # Nor can anyone else post into it.
        hijack = await client.post(
            "/api/v1/chat",
            json={"conversation_id": str(world.conversation_id), "content": "hi"},
            headers=world.bob.headers,
        )
        assert hijack.status_code == 404


async def test_conversation_history_and_usage_are_recorded(
    world: World, owner_engine: AsyncEngine
) -> None:
    async with world.client() as client:
        first = await _chat(client, world.bob, "Hello there")
        await _chat(client, world.bob, "Second message", first["conversation_id"])
        messages = (
            await client.get(
                f"/api/v1/conversations/{first['conversation_id']}/messages",
                headers=world.bob.headers,
            )
        ).json()
    assert [m["role"] for m in messages] == ["user", "assistant", "user", "assistant"]
    assert messages[1]["model"] == "fake/fake-chat"
    assert "cloud models disabled" in messages[1]["routing_reason"]
    count = await owner_count(
        owner_engine, "usage_records", "membership_id = :m", m=world.bob.membership_id
    )
    assert count >= 2


async def test_no_model_configured_is_explained_not_crashed(
    world: World, fake_ai: AIServices
) -> None:
    router = fake_ai.router
    saved = router._chat_model  # pyright: ignore[reportPrivateUsage]
    router._chat_model = None  # pyright: ignore[reportPrivateUsage]
    try:
        async with world.client() as client:
            reply = await _chat(client, world.bob, "Are you there?")
    finally:
        router._chat_model = saved  # pyright: ignore[reportPrivateUsage]
    assert reply["message"]["status"] == "error"
    assert "No local AI model is configured" in reply["message"]["content"]


async def test_model_outage_is_reported_and_message_kept(
    world: World, fake_llm: FakeLLM, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken_stream(*_args: object, **_kwargs: object):
        raise ModelUnavailableError("down")
        yield  # pragma: no cover - makes this an async generator

    monkeypatch.setattr(fake_llm, "stream", broken_stream)
    async with world.client() as client:
        reply = await _chat(client, world.bob, "Hello?")
        messages = (
            await client.get(
                f"/api/v1/conversations/{reply['conversation_id']}/messages",
                headers=world.bob.headers,
            )
        ).json()
    assert reply["message"]["status"] == "error"
    assert "couldn't reach the local AI model" in reply["message"]["content"]
    assert messages[0]["content"] == "Hello?"


async def test_an_empty_model_reply_is_never_shown_as_blank(
    world: World, fake_llm: FakeLLM, monkeypatch: pytest.MonkeyPatch
) -> None:
    def blank(_messages: Sequence[ChatMessage]) -> str:
        return "   "

    monkeypatch.setattr(fake_llm, "reply", blank)
    async with world.client() as client:
        reply = await _chat(client, world.bob, "Can you see the calendar?")
    assert reply["message"]["status"] == "complete"
    assert reply["message"]["content"] == EMPTY_REPLY_MESSAGE
