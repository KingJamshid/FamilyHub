"""Privacy-aware routing to each family's own cloud model (BUILD_SPEC §18, ADR 0009).

The operator must allow cloud models, then each family's owner adds the family's own key
for one provider (Claude or OpenAI) and decides: off (the default), general questions
only, or everything. Stand-in providers record which key each request used and what it
was sent, so the tests can prove family data never reaches the cloud unless the family
chose, and that one family's key is never used for another.
"""

from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, tzinfo
from typing import Any

import httpx
import pytest

from app.agent import calendar_context
from app.config.settings import Settings
from app.integrations import ical
from app.models.base import ChatMessage
from app.models.cloud import CloudProviders
from app.models.fake import FakeLLM
from app.models.services import AIServices, default_tools
from tests.integration.world import Actor, World, remove_family_calendar

A_KEY = "sk-ant-api03-family-a-secret-0001"
OPENAI_KEY = "sk-proj-family-a-openai-secret-0002"
BAD_KEY = "sk-ant-api03-not-a-real-key-9999"


class FakeCloud(FakeLLM):
    is_local = False

    def __init__(self, provider: str, key: str) -> None:
        super().__init__(lambda _messages: "Cloud answer")
        self.name = provider  # pyright: ignore[reportAttributeAccessIssue]
        self.key = key

    async def check(self, model: str) -> str | None:
        return "The provider didn't accept that API key." if self.key == BAD_KEY else None


class Anthropic:
    """Builds a FakeCloud per key, as the real CloudProviders builds a client per key."""

    def __init__(self) -> None:
        self.by_key: dict[str, FakeCloud] = {}

    def __call__(self, provider: str, key: str) -> FakeCloud:
        return self.by_key.setdefault(key, FakeCloud(provider, key))

    def prompts(self) -> list[Sequence[ChatMessage]]:
        return [p for model in self.by_key.values() for p in model.prompts]

    def sent(self) -> str:
        return "\n".join(m.content for p in self.prompts() for m in p)


@pytest.fixture
def anthropic(
    fake_ai: AIServices, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Anthropic]:
    fake = Anthropic()
    monkeypatch.setattr(settings, "allow_cloud_models", True)
    monkeypatch.setattr(fake_ai, "cloud", CloudProviders(fake))
    saved = fake_ai.tools
    fake_ai.tools = default_tools()
    yield fake
    fake_ai.tools = saved


async def _add_key(
    client: httpx.AsyncClient,
    actor: Actor,
    key: str | None = A_KEY,
    model: str = "claude-sonnet-5",
    provider: str = "anthropic",
) -> httpx.Response:
    body: dict[str, Any] = {"provider": provider, "model": model}
    if key:
        body["api_key"] = key
    return await client.put("/api/v1/ai/key", json=body, headers=actor.headers)


async def _set(client: httpx.AsyncClient, actor: Actor, policy: str) -> httpx.Response:
    return await client.put("/api/v1/ai/settings", json={"cloud_ai": policy}, headers=actor.headers)


async def _settings(client: httpx.AsyncClient, actor: Actor) -> dict[str, Any]:
    return (await client.get("/api/v1/ai/settings", headers=actor.headers)).json()


async def _chat(
    client: httpx.AsyncClient, actor: Actor, content: str, conversation_id: str | None = None
) -> dict[str, Any]:
    body: dict[str, Any] = {"content": content}
    if conversation_id:
        body["conversation_id"] = conversation_id
    response = await client.post("/api/v1/chat", json=body, headers=actor.headers)
    assert response.status_code == 200, response.text
    return response.json()


async def _family_cloud(client: httpx.AsyncClient, actor: Actor, policy: str) -> None:
    assert (await _add_key(client, actor)).status_code == 200
    assert (await _set(client, actor, policy)).status_code == 200


async def test_only_owners_and_admins_add_a_key_and_it_is_never_shown(
    world: World, anthropic: Anthropic
) -> None:
    async with world.client() as client:
        before = await _settings(client, world.alice)
        reply = await _chat(client, world.alice, "What's the capital of Peru?")
        no_key = await _set(client, world.alice, "general")
        bob = await _add_key(client, world.bob)  # an adult member, not an admin
        dan = await _add_key(client, world.dan)
        added = await _add_key(client, world.alice)
        after = await _settings(client, world.bob)
        audit = (await client.get("/api/v1/audit", headers=world.alice.headers)).json()
    assert before["key_set"] is False and before["cloud_ai"] == "off"
    assert anthropic.prompts() == []  # nothing went to the cloud
    assert "cloud models disabled" in reply["message"]["routing_reason"]
    assert no_key.status_code == 400  # no key yet, so no cloud policy
    assert bob.status_code == dan.status_code == 403
    assert added.status_code == 200
    assert after["key_set"] is True
    assert after["key_hint"] == "0001" and after["model"] == "claude-sonnet-5"
    assert after["provider"] == "anthropic"
    assert {p["id"] for p in after["providers"]} == {"anthropic", "openai"}
    assert after["can_change"] is False
    assert "family-a-secret" not in added.text + str(after) + str(audit)
    assert any(e["event_type"] == "ai.key_set" for e in audit)


async def test_a_bad_key_is_rejected_and_not_stored(world: World, anthropic: Anthropic) -> None:
    async with world.client() as client:
        bad = await _add_key(client, world.alice, BAD_KEY)
        not_anthropic = await _add_key(client, world.alice, "sk-proj-0123456789abcdefghij")
        unknown_model = await _add_key(client, world.alice, model="gpt-5")
        settings = await _settings(client, world.alice)
    assert bad.status_code == not_anthropic.status_code == unknown_model.status_code == 400
    assert "didn't accept" in bad.json()["error"]["message"]
    assert "start with sk-ant-" in not_anthropic.json()["error"]["message"]
    assert settings["key_set"] is False


async def test_general_questions_go_to_the_family_model_with_internet_tools_only(
    world: World, anthropic: Anthropic
) -> None:
    async with world.client() as client:
        await _family_cloud(client, world.alice, "general")
        reply = await _chat(client, world.bob, "What's the capital of Peru?")
    assert reply["message"]["content"] == "Cloud answer"
    assert reply["message"]["model"] == "anthropic/claude-sonnet-5"
    assert "general question with no family data" in reply["message"]["routing_reason"]
    claude = anthropic.by_key[A_KEY]  # billed to Family A's own key
    # Never the family's calendars, email, reminders or MCP tools.
    assert all(t.startswith("web_") for t in claude.tools_offered[-1])


async def test_family_data_keeps_a_conversation_local(
    world: World, anthropic: Anthropic, fake_llm: FakeLLM
) -> None:
    async with world.client() as client:
        await _family_cloud(client, world.alice, "general")
        # "18-25 July" is a family memory in the test world: it's retrieved, so local.
        holiday = await _chat(client, world.alice, "When is our holiday in July?")
        assert holiday["message"]["model"] != "anthropic/claude-sonnet-5"
        assert "family data involved" in holiday["message"]["routing_reason"]
        # The rest of that conversation stays local too, even a general question.
        follow_up = await _chat(
            client, world.alice, "What's the capital of Peru?", holiday["conversation_id"]
        )
    assert follow_up["message"]["model"] != "anthropic/claude-sonnet-5"
    assert "18-25 July" not in anthropic.sent()


async def test_everything_mode_sends_family_context(world: World, anthropic: Anthropic) -> None:
    async with world.client() as client:
        await _family_cloud(client, world.alice, "all")
        reply = await _chat(client, world.alice, "When is our holiday in July?")
    assert reply["message"]["content"] == "Cloud answer"
    assert "allows cloud AI for everything" in reply["message"]["routing_reason"]
    assert "18-25 July" in anthropic.sent()  # the owner chose this


async def test_a_familys_key_is_used_only_for_that_family(
    world: World, anthropic: Anthropic
) -> None:
    async with world.client() as client:
        await _family_cloud(client, world.alice, "all")
        frank = await _chat(client, world.frank, "What's the capital of Peru?")  # Family B
        bob_at_work = await _chat(client, world.bob_c, "What's the capital of Peru?")  # C
        frank_settings = await _settings(client, world.frank)
    assert frank["message"]["model"] == bob_at_work["message"]["model"] == "fake/fake-chat"
    assert frank_settings["key_set"] is False
    assert anthropic.prompts() == []


async def test_removing_the_key_turns_cloud_off(world: World, anthropic: Anthropic) -> None:
    async with world.client() as client:
        await _family_cloud(client, world.alice, "all")
        child = await client.delete("/api/v1/ai/key", headers=world.dan.headers)
        removed = await client.delete("/api/v1/ai/key", headers=world.alice.headers)
        settings = await _settings(client, world.alice)
        reply = await _chat(client, world.alice, "What's the capital of Peru?")
    assert child.status_code == 403
    assert removed.status_code == 204
    assert settings["key_set"] is False and settings["cloud_ai"] == "off"
    assert reply["message"]["model"] == "fake/fake-chat"


async def test_the_server_switch_overrides_family_keys(
    world: World, anthropic: Anthropic, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with world.client() as client:
        await _family_cloud(client, world.alice, "all")
        monkeypatch.setattr(settings, "allow_cloud_models", False)
        shown = await _settings(client, world.alice)
        reply = await _chat(client, world.alice, "What's the capital of Peru?")
        refused = await _add_key(client, world.alice)
    assert shown["cloud_allowed"] is False
    assert reply["message"]["model"] == "fake/fake-chat"
    assert refused.status_code == 403


async def test_openai_works_the_same_way_one_provider_at_a_time(
    world: World, anthropic: Anthropic
) -> None:
    async with world.client() as client:
        await _family_cloud(client, world.alice, "all")
        # Switching provider needs that provider's key; a Claude key is caught early.
        no_key = await _add_key(client, world.alice, None, "gpt-5.4-mini", "openai")
        wrong = await _add_key(client, world.alice, A_KEY, "gpt-5.4-mini", "openai")
        switched = await _add_key(client, world.alice, OPENAI_KEY, "gpt-5.4-mini", "openai")
        reply = await _chat(client, world.alice, "What's the capital of Peru?")
        settings = await _settings(client, world.alice)
    assert no_key.status_code == wrong.status_code == 400
    assert "Claude key" in wrong.json()["error"]["message"]
    assert switched.status_code == 200
    assert settings["provider"] == "openai" and settings["key_hint"] == "0002"
    assert settings["cloud_ai"] == "all"  # the family's policy carries over
    assert reply["message"]["model"] == "openai/gpt-5.4-mini"
    assert anthropic.by_key[OPENAI_KEY].prompts  # billed to the family's OpenAI key
    assert "openai-secret" not in switched.text + str(settings)


FAMILY_FEED = "https://p01-caldav.icloud.com/published/2/family-token"
TRIP = """BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:trip-1
DTSTART;VALUE=DATE:20261230
DTEND;VALUE=DATE:20270103
SUMMARY:Isle of white
END:VEVENT
END:VCALENDAR
"""


async def test_calendar_questions_give_the_cloud_model_the_whole_agenda(
    world: World, anthropic: Anthropic, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def feed(url: str) -> str:
        return TRIP if url == FAMILY_FEED else "BEGIN:VCALENDAR\nVERSION:2.0\nEND:VCALENDAR\n"

    def fixed_now(tz: tzinfo) -> datetime:
        return datetime(2026, 12, 27, 10, 0, tzinfo=UTC).astimezone(tz)

    monkeypatch.setattr(ical, "download_feed", feed)
    monkeypatch.setattr(calendar_context, "_now", fixed_now)
    async with world.client() as client:
        await remove_family_calendar(client, world)
        added = await client.post(
            "/api/v1/integrations/ical",
            json={"name": "Family", "url": FAMILY_FEED},
            headers=world.alice.headers,
        )
        assert added.status_code == 201, added.text
        await _family_cloud(client, world.alice, "all")
        trip = await _chat(client, world.alice, "When are we going to the Isle of Wight?")
        trip_prompt = anthropic.sent()
        follow_up = await _chat(
            client, world.alice, "How long are we there for?", trip["conversation_id"]
        )
        follow_up_prompt = "\n".join(m.content for m in anthropic.prompts()[-1])
        await _chat(client, world.alice, "Tell me a joke")
        joke_prompt = "\n".join(m.content for m in anthropic.prompts()[-1])
    assert "CALENDAR: every entry for the next 8 weeks" in trip_prompt
    assert "all day to Sat 2 Jan (4 days): Isle of white" in trip_prompt
    assert "all day to Sat 2 Jan (4 days): Isle of white" in follow_up_prompt
    assert follow_up["message"]["sources"]
    assert "CALENDAR" not in joke_prompt  # unrelated questions stay lean
