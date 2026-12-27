"""Jarvis looks in the calendars before the model answers (calendar pre-search).

Through the real chat path: a family feed and a private feed are connected, the family's
questions are asked, and the tests check what the model was given. No tool call is
scripted, so these answers come from the pre-search alone. "Now" is Sunday 27 December
2026, 10:00.
"""

from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, tzinfo
from typing import Any

import httpx
import pytest

from app.agent import calendar_context
from app.integrations import event_cache, ical
from app.models.base import ChatMessage, ToolCall, ToolSpec
from app.models.fake import FakeLLM
from app.models.services import AIServices, default_tools
from tests.integration.world import Actor, World

FAMILY_URL = "https://p01-caldav.icloud.com/published/2/family-token"
ALICE_URL = "https://p01-caldav.icloud.com/published/2/alice-private-token"

FAMILY = """BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:row-1
DTSTART;TZID=Europe/London:20270102T080000
DTEND;TZID=Europe/London:20270102T100000
RRULE:FREQ=WEEKLY;BYDAY=SA
SUMMARY:Lila rowing
LOCATION:Thames Rowing Club
END:VEVENT
BEGIN:VEVENT
UID:row-pickup-1
DTSTART;TZID=Europe/London:20261229T183000
DTEND;TZID=Europe/London:20261229T184500
RRULE:FREQ=WEEKLY;BYDAY=TU
SUMMARY:Lila row pick up
LOCATION:Boathouse car park
END:VEVENT
BEGIN:VEVENT
UID:ayda-pickup-1
DTSTART;TZID=Europe/London:20261230T151500
DTEND;TZID=Europe/London:20261230T153000
RRULE:FREQ=WEEKLY;BYDAY=WE
SUMMARY:Ayda pickup
LOCATION:St Mary's school gate
END:VEVENT
BEGIN:VEVENT
UID:holiday-1
DTSTART;VALUE=DATE:20261230
DTEND;VALUE=DATE:20270103
SUMMARY:Isle of white
END:VEVENT
END:VCALENDAR
"""

ALICE = """BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:secret-1
DTSTART;TZID=Europe/London:20261230T120000
DTEND;TZID=Europe/London:20261230T130000
SUMMARY:Lila surprise party planning
END:VEVENT
END:VCALENDAR
"""

FEEDS = {
    "https://school.example.com/smith.ics": "BEGIN:VCALENDAR\nVERSION:2.0\nEND:VCALENDAR\n",
    FAMILY_URL: FAMILY,
    ALICE_URL: ALICE,
}
NOW = datetime(2026, 12, 27, 10, 0, tzinfo=UTC)  # London is on UTC in December


@pytest.fixture(autouse=True)
def calendars(monkeypatch: pytest.MonkeyPatch, fake_llm: FakeLLM) -> Iterator[None]:
    async def fake_download(url: str) -> str:
        if url not in FEEDS:
            raise ical.FeedError("The calendar returned 404.")
        return FEEDS[url]

    def fixed_now(tz: tzinfo) -> datetime:
        return NOW.astimezone(tz)

    monkeypatch.setattr(ical, "download_feed", fake_download)
    monkeypatch.setattr(calendar_context, "_now", fixed_now)
    ical._cache.clear()  # pyright: ignore[reportPrivateUsage]
    event_cache.clear()
    fake_llm.tool_script = None
    yield
    event_cache.clear()


async def _connect(client: httpx.AsyncClient, world: World) -> None:
    for actor, name, url, scope in (
        (world.alice, "Family", FAMILY_URL, "family"),
        (world.alice, "Alice iPhone", ALICE_URL, "personal"),
    ):
        response = await client.post(
            "/api/v1/integrations/ical",
            json={"name": name, "url": url, "scope": scope},
            headers=actor.headers,
        )
        assert response.status_code == 201, response.text


async def _ask(
    client: httpx.AsyncClient, actor: Actor, content: str, conversation: str | None = None
) -> dict[str, Any]:
    body: dict[str, Any] = {"content": content}
    if conversation:
        body["conversation_id"] = conversation
    response = await client.post("/api/v1/chat", json=body, headers=actor.headers)
    assert response.status_code == 200, response.text
    return response.json()


async def test_family_questions_are_answered_from_the_calendar(
    world: World, fake_llm: FakeLLM
) -> None:
    async with world.client() as client:
        await _connect(client, world)
        rowing = await _ask(client, world.alice, "when is lila rowing next")
        rowing_context = fake_llm.last_context_text
        where = await _ask(client, world.alice, "where is she rowing", rowing["conversation_id"])
        where_context = fake_llm.last_context_text
        pickup = await _ask(client, world.bob, "where is pickup on Wednesday for Ayda")
        pickup_context = fake_llm.last_context_text
        joke = await _ask(client, world.bob, "tell me a joke")
        joke_context = fake_llm.last_context_text
    assert (
        "Saturday 2 January (in 6 days), 08:00-10:00: Lila rowing @ Thames Rowing Club [Family]"
        in rowing_context
    )
    assert {"kind": "calendar", "label": "Family"}.items() <= rowing["message"]["sources"][
        0
    ].items()
    assert "Thames Rowing Club" in where_context  # "she" is Lila, from the question before
    assert where["message"]["sources"]
    assert "15:15-15:30: Ayda pickup @ St Mary's school gate [Family]" in pickup_context
    assert pickup["message"]["sources"]
    assert "CALENDAR" not in joke_context
    assert not joke["message"]["sources"]


async def test_the_presearch_sees_only_your_calendars(world: World, fake_llm: FakeLLM) -> None:
    async with world.client() as client:
        await _connect(client, world)
        seen: dict[str, str] = {}
        for actor in (world.alice, world.dan, world.bob, world.frank):
            await _ask(client, actor, "what is lila doing on wednesday")
            seen[actor.name] = fake_llm.last_context_text
    assert "Lila surprise party planning" in seen["alice"]  # her own private calendar
    for name in ("dan", "bob"):  # the family feed only, even after Alice's turn
        assert "Ayda pickup" in seen[name], name
        assert "surprise party" not in seen[name], name
    assert "CALENDAR" not in seen["frank"]  # another family: no calendars at all


async def test_the_calendar_tool_finds_a_misspelt_entry(
    world: World, fake_llm: FakeLLM, fake_ai: AIServices
) -> None:
    """The real chat: the model searched "Isle of Wight", the entry says "Isle of white"."""

    def search(messages: Sequence[ChatMessage], _t: Sequence[ToolSpec]) -> list[ToolCall] | None:
        if any(m.role == "tool" for m in messages):
            return None
        query = {"query": "Isle of Wight", "start_date": "2026-12-27", "days": 30}
        return [ToolCall("calendar_list", query)]

    saved = fake_ai.tools
    fake_ai.tools = default_tools()
    fake_llm.tool_script = search
    try:
        async with world.client() as client:
            await _connect(client, world)
            await _ask(client, world.alice, "no the isle of wight")
    finally:
        fake_ai.tools = saved
    output = next(m.content for m in fake_llm.prompts[-1] if m.role == "tool")
    assert "No entry mentions “wight”" in output
    # All four days of the trip, not just the first (the calendar's end is 3 Jan, exclusive).
    assert "Wed 30 Dec to Sat 02 Jan (all day, 4 days): Isle of white [Family]" in output
