"""The weekly planning chat, the week plan and its picture (app/planning)."""

from collections.abc import Iterator, Sequence
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.integrations import ical
from app.messaging.base import SendResult
from app.models.base import ChatMessage, ToolCall, ToolSpec
from app.models.fake import FakeLLM
from app.models.services import AIServices, default_tools
from app.planning import share
from tests.integration.world import Actor, World

WORLD_FEED = "https://school.example.com/smith.ics"  # the world's family calendar
WEEK = "2027-01-04"
FEED = """BEGIN:VCALENDAR
VERSION:2.0
X-WR-TIMEZONE:Europe/London
BEGIN:VEVENT
UID:row-1
DTSTART;TZID=Europe/London:20270105T180000
DTEND;TZID=Europe/London:20270105T200000
SUMMARY:Lila rowing
LOCATION:Thames Rowing Club
END:VEVENT
BEGIN:VEVENT
UID:row-2
DTSTART;TZID=Europe/London:20270107T180000
DTEND;TZID=Europe/London:20270107T200000
SUMMARY:Lila rowing
LOCATION:Thames Rowing Club
END:VEVENT
BEGIN:VEVENT
UID:foot-1
DTSTART;TZID=Europe/London:20270109T084500
DTEND;TZID=Europe/London:20270109T104500
SUMMARY:Ayda football v KGS
LOCATION:Ditton Field
END:VEVENT
BEGIN:VEVENT
UID:pilates-1
DTSTART;TZID=Europe/London:20270106T110000
DTEND;TZID=Europe/London:20270106T120000
SUMMARY:Pilates
END:VEVENT
BEGIN:VEVENT
UID:pilates-2
DTSTART;TZID=Europe/London:20270108T110000
DTEND;TZID=Europe/London:20270108T120000
SUMMARY:Pilates
END:VEVENT
BEGIN:VEVENT
UID:bins
DTSTART;VALUE=DATE:20270107
DTEND;VALUE=DATE:20270108
SUMMARY:Bin day
END:VEVENT
END:VCALENDAR
"""


@pytest.fixture
def week_tools(
    fake_ai: AIServices, fake_llm: FakeLLM, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    async def download(url: str) -> str:
        return FEED if url == WORLD_FEED else "BEGIN:VCALENDAR\nVERSION:2.0\nEND:VCALENDAR\n"

    monkeypatch.setattr(ical, "download_feed", download)
    ical._cache.clear()  # pyright: ignore[reportPrivateUsage]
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


async def _tool(client: httpx.AsyncClient, llm: FakeLLM, actor: Actor, *calls: ToolCall) -> str:
    llm.tool_script = _calls(list(calls))
    response = await client.post("/api/v1/chat", json={"content": "go"}, headers=actor.headers)
    assert response.status_code == 200, response.text
    return "\n".join(m.content for m in llm.prompts[-1] if m.role == "tool")


@pytest.mark.usefixtures("week_tools")
async def test_planning_the_week_in_chat(world: World, fake_llm: FakeLLM) -> None:
    async with world.client() as client:
        # The children, described on the Inbox page (they aren't Jarvis members).
        about = await client.put(
            "/api/v1/inbox/profile",
            json={
                "people": [
                    {"name": "Ayda", "about": "Year 7"},
                    {"name": "Lila", "about": "Year 10"},
                ]
            },
            headers=world.alice.headers,
        )
        assert about.status_code == 200, about.text
        before = await _tool(
            client, fake_llm, world.alice, ToolCall("plan_week", {"week_of": WEEK})
        )
        recorded = await _tool(
            client,
            fake_llm,
            world.alice,
            # Several lifts and dinners in one call each (as when the family lists them).
            ToolCall(
                "plan_lift",
                {
                    "lifts": [
                        {
                            "day": "2027-01-05",
                            "kind": "pick-up",
                            "person": "Lila",
                            "driver": "Bob",
                            "time": "20.00",
                            "place": "Thames Rowing Club",
                        },
                        {
                            "day": "2027-01-09",
                            "kind": "drop-off",
                            "person": "Ayda",
                            "driver": "Grandma",
                            "time": "8:30",
                        },
                    ]
                },
            ),
            ToolCall(
                "plan_dinner",
                {
                    "nights": [
                        {"day": "2027-01-04", "dinner": "Pasta bake", "cook": "Alice"},
                        {"day": "2027-01-05", "dinner": "Fajitas"},
                    ]
                },
            ),
            ToolCall("plan_notes", {"week_of": WEEK, "notes": "Grandma here Saturday."}),
        )
        # Saying it again replaces it (one pick-up per person, day and kind).
        await _tool(
            client,
            fake_llm,
            world.bob,
            ToolCall(
                "plan_lift",
                {
                    "lifts": [
                        {
                            "day": "2027-01-05",
                            "kind": "pick-up",
                            "person": "Lila",
                            "driver": "Alice",
                            "time": "20:00",
                        }
                    ]
                },
            ),
        )
        child = await _tool(
            client,
            fake_llm,
            world.dan,
            ToolCall("plan_dinner", {"nights": [{"day": "2027-01-06", "dinner": "Ice cream"}]}),
        )
        after = await _tool(client, fake_llm, world.dan, ToolCall("plan_week", {"week_of": WEEK}))
        page = await client.get(
            "/api/v1/plan/week", params={"week_of": WEEK}, headers=world.dan.headers
        )
        picture = await client.get(
            "/api/v1/plan/week.png", params={"week_of": WEEK}, headers=world.bob.headers
        )
        elsewhere = await client.get(
            "/api/v1/plan/week", params={"week_of": WEEK}, headers=world.frank.headers
        )
    assert "Tuesday 05 Jan:" in before
    assert "- Lila: Lila rowing (18:00-20:00) @ Thames Rowing Club" in before
    assert "No lift planned yet" in before and "Sat 09 Jan Ayda: Ayda football v KGS" in before
    assert "Planned: Bob does the pick-up for Lila on Tue 05 Jan at 20:00." in recorded
    assert "Dinner on Mon 04 Jan: Pasta bake (Alice cooking)." in recorded
    assert "aren't allowed" in child or "Only parents" in child  # children only look
    assert "- Pick-up: Alice takes Lila at 20:00\n" in after  # the new one has no place
    assert "Bob takes Lila" not in after  # replaced
    assert "- Drop-off: Grandma takes Ayda at 08:30" in after
    assert "- Dinner: Fajitas" in after and "Ice cream" not in after
    assert "Notes: Grandma here Saturday." in after
    week = page.json()
    assert week["can_change"] is False  # Dan sees it, but can't change it
    assert {"Ayda", "Lila", "Grandma", "Everyone"} <= set(week["people"])  # Bin day: everyone's
    assert "Smith" not in week["people"]  # the calendar's name ("Smith school") isn't a person
    # A word that often starts a title isn't a person: Pilates is everyone's row.
    assert "Pilates" not in week["people"]
    everyone = [c for c in week["cells"] if c["person"] == "Everyone"]
    assert any(e["title"] == "Pilates" for c in everyone for e in c["events"])
    assert [(m["day"], m["dinner"]) for m in week["meals"]] == [
        ("2027-01-04", "Pasta bake"),
        ("2027-01-05", "Fajitas"),
    ]
    assert picture.headers["content-type"] == "image/png"
    assert picture.content[:8] == b"\x89PNG\r\n\x1a\n"
    assert elsewhere.json()["lifts"] == [] and elsewhere.json()["meals"] == []


class FakeBridge:
    def __init__(self) -> None:
        self.sent: list[tuple[str, bytes, str]] = []

    async def send_image_to_group(self, group: str, png: bytes, caption: str) -> SendResult:
        self.sent.append((group, png, caption))
        return SendResult(True, provider_message_id="img-1")


class FakeChannels:
    def __init__(self, bridge: FakeBridge) -> None:
        self.bridge = bridge

    def for_tenant(self, _tenant_id: object) -> dict[str, object]:
        return {"whatsapp": self.bridge}


@pytest.mark.usefixtures("week_tools")
async def test_posting_the_week_to_the_family_group(
    world: World, owner_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    bridge = FakeBridge()
    monkeypatch.setattr(share, "channels_provider", lambda: FakeChannels(bridge))
    async with world.client() as client:
        unknown = await client.post(
            "/api/v1/plan/week/share", json={"week_of": WEEK}, headers=world.alice.headers
        )
        # Jarvis learns the family group when a family member writes in it.
        async with owner_engine.begin() as conn:
            await conn.execute(text("ALTER TABLE tenants NO FORCE ROW LEVEL SECURITY"))
            await conn.execute(
                text(
                    "UPDATE tenants SET settings = settings || jsonb_build_object("
                    "'whatsapp_group', jsonb_build_object('id', '1203@g.us', 'name', 'Smiths'))"
                    " WHERE id = :t"
                ),
                {"t": world.alice.tenant_id},
            )
            await conn.execute(text("ALTER TABLE tenants FORCE ROW LEVEL SECURITY"))
        child = await client.post(
            "/api/v1/plan/week/share", json={"week_of": WEEK}, headers=world.dan.headers
        )
        posted = await client.post(
            "/api/v1/plan/week/share", json={"week_of": WEEK}, headers=world.bob.headers
        )
        page = await client.get(
            "/api/v1/plan/week", params={"week_of": WEEK}, headers=world.bob.headers
        )
    assert unknown.status_code == 400 and "doesn't know your family WhatsApp group" in unknown.text
    assert child.status_code == 400 and "Only parents" in child.text
    assert posted.json() == {"posted_to": "Smiths"}
    [(group, png, caption)] = bridge.sent
    assert group == "1203@g.us" and png[:4] == b"\x89PNG"
    assert caption.startswith("The week of 4 Jan to 10 Jan")
    assert page.json()["family_group"] == "Smiths"
