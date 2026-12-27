"""Reminders, repeats, the morning briefing and the reminder tool (BUILD_SPEC §68.14).

Reminders are delivered by a job that runs as whoever set them. Here the job queue is run
by hand, and a fake WhatsApp channel (with an open free window) shows what was sent.
"""

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config.settings import Settings
from app.messaging.fake import FakeChannel
from app.models.base import ToolCall
from app.models.fake import FakeLLM
from app.models.services import AIServices, default_tools
from app.reminders.service import REMINDER_JOB, reminder_handler
from app.scheduler.worker import run_once
from app.tenancy.context import TenantContext
from tests.integration.test_tools import script
from tests.integration.world import ALICE_WHATSAPP, Actor, World


@pytest.fixture
def whatsapp(world: World, owner_engine: AsyncEngine) -> Iterator[FakeChannel]:
    channel = FakeChannel()
    world.app.state.channels["whatsapp"] = channel
    yield channel
    world.app.state.channels.pop("whatsapp", None)


async def _open_window(owner_engine: AsyncEngine) -> None:
    """Alice messaged Jarvis just now, so WhatsApp replies are free."""
    async with owner_engine.begin() as conn:
        await conn.execute(
            text("UPDATE channel_identities SET last_inbound_at = now() WHERE address = :a"),
            {"a": ALICE_WHATSAPP},
        )


async def _run_due(
    world: World, settings: Settings, owner_engine: AsyncEngine, calendar: str = ""
) -> None:
    """Make every pending reminder job due, then run the queue."""
    async with owner_engine.begin() as conn:
        # jobs is FORCE RLS, which binds the owner too: lift it inside this transaction.
        await conn.execute(text("ALTER TABLE jobs NO FORCE ROW LEVEL SECURITY"))
        await conn.execute(
            text(
                "UPDATE job_queue SET run_at = now() - interval '1 second' WHERE state = 'pending'"
                " AND job_id IN (SELECT id FROM jobs WHERE job_type = :t"
                " AND payload->>'reminder_id' <> :keep)"
            ),
            # Leave the shared test world's own (2030) reminder alone.
            {"t": REMINDER_JOB, "keep": str(world.reminder_id)},
        )
        await conn.execute(text("ALTER TABLE jobs FORCE ROW LEVEL SECURITY"))

    async def calendar_today(_ctx: TenantContext, _day: date) -> str:
        return calendar

    handlers = {
        REMINDER_JOB: reminder_handler(
            world.app.state.engine, settings, lambda: world.app.state.channels, calendar_today
        )
    }
    while await run_once(world.app.state.engine, handlers):
        pass


async def _reminders(client: httpx.AsyncClient, actor: Actor) -> list[dict[str, Any]]:
    response = await client.get("/api/v1/reminders", headers=actor.headers)
    assert response.status_code == 200, response.text
    return response.json()


async def _create(client: httpx.AsyncClient, actor: Actor, **body: Any) -> httpx.Response:
    body.setdefault("remind_at", (datetime.now(UTC) + timedelta(minutes=30)).isoformat())
    return await client.post("/api/v1/reminders", json=body, headers=actor.headers)


async def _status(owner_engine: AsyncEngine, reminder_id: str) -> tuple[str, str | None, datetime]:
    async with owner_engine.begin() as conn:
        await conn.execute(text("ALTER TABLE reminders NO FORCE ROW LEVEL SECURITY"))
        row = (
            await conn.execute(
                text("SELECT status, last_delivery_status, remind_at FROM reminders WHERE id = :i"),
                {"i": reminder_id},
            )
        ).one()
        await conn.execute(text("ALTER TABLE reminders FORCE ROW LEVEL SECURITY"))
    return row.status, row.last_delivery_status, row.remind_at


async def test_a_reminder_is_delivered_once(
    world: World, whatsapp: FakeChannel, settings: Settings, owner_engine: AsyncEngine
) -> None:
    await _open_window(owner_engine)
    async with world.client() as client:
        created = await _create(client, world.alice, text="Pick up Dan from football")
        assert created.status_code == 201, created.text
        reminder = created.json()
        assert (reminder["for_name"], reminder["repeat"], reminder["mine"]) == ("you", "none", True)
        await _run_due(world, settings, owner_engine)
        await _run_due(world, settings, owner_engine)  # nothing left to send
        remaining = [r["text"] for r in await _reminders(client, world.alice)]
    assert whatsapp.sent == [(ALICE_WHATSAPP, "Reminder\nPick up Dan from football")]
    assert (await _status(owner_engine, reminder["id"]))[:2] == ("sent", "sent")
    assert "Pick up Dan from football" not in remaining


async def test_repeating_reminders_reschedule(
    world: World, whatsapp: FakeChannel, settings: Settings, owner_engine: AsyncEngine
) -> None:
    await _open_window(owner_engine)
    async with world.client() as client:
        reminder = (await _create(client, world.alice, text="Bins out", repeat="weekly")).json()
        first = datetime.fromisoformat(reminder["remind_at"])
        await _run_due(world, settings, owner_engine)
    status, delivered, next_time = await _status(owner_engine, reminder["id"])
    assert (status, delivered) == ("scheduled", "sent")
    assert next_time - first == timedelta(days=7)
    assert whatsapp.sent == [(ALICE_WHATSAPP, "Reminder\nBins out")]


async def test_cancelled_reminders_are_not_sent(
    world: World, whatsapp: FakeChannel, settings: Settings, owner_engine: AsyncEngine
) -> None:
    await _open_window(owner_engine)
    async with world.client() as client:
        reminder = (await _create(client, world.alice, text="Call the dentist")).json()
        # Nobody else can cancel it, in this family or another.
        for actor in (world.bob, world.frank):
            other = await client.delete(
                f"/api/v1/reminders/{reminder['id']}", headers=actor.headers
            )
            assert other.status_code == 404
        mine = await client.delete(
            f"/api/v1/reminders/{reminder['id']}", headers=world.alice.headers
        )
        await _run_due(world, settings, owner_engine)
    assert mine.status_code == 204
    assert whatsapp.sent == []


async def test_parents_can_remind_children_but_not_the_reverse(
    world: World, whatsapp: FakeChannel, settings: Settings, owner_engine: AsyncEngine
) -> None:
    async with world.client() as client:
        for_dan = await _create(
            client,
            world.alice,
            text="Pack your kit",
            for_membership_id=str(world.dan.membership_id),
        )
        assert for_dan.status_code == 201, for_dan.text
        dans_view = await _reminders(client, world.dan)
        child = await _create(
            client,
            world.dan,
            text="Buy me sweets",
            for_membership_id=str(world.alice.membership_id),
        )
        bobs_view = await _reminders(client, world.bob)
        await _run_due(world, settings, owner_engine)
    assert [(r["text"], r["mine"], r["set_by_name"]) for r in dans_view] == [
        ("Pack your kit", True, "Alice")
    ]
    assert child.status_code == 403
    assert "Pack your kit" not in str(bobs_view)  # only the two people involved see it
    # Dan has no free channel yet; the attempt is still recorded.
    assert (await _status(owner_engine, for_dan.json()["id"]))[1] == "no_free_channel"


async def test_reminders_found_far_too_late_are_skipped(
    world: World, whatsapp: FakeChannel, settings: Settings, owner_engine: AsyncEngine
) -> None:
    await _open_window(owner_engine)
    async with world.client() as client:
        reminder = (await _create(client, world.alice, text="Yesterday's thing")).json()
    async with owner_engine.begin() as conn:
        await conn.execute(text("ALTER TABLE reminders NO FORCE ROW LEVEL SECURITY"))
        late = datetime.now(UTC) - timedelta(hours=8)
        await conn.execute(
            text("UPDATE reminders SET remind_at = :t WHERE id = :i"),
            {"t": late, "i": reminder["id"]},
        )
        await conn.execute(text("ALTER TABLE reminders FORCE ROW LEVEL SECURITY"))
        await conn.execute(text("ALTER TABLE jobs NO FORCE ROW LEVEL SECURITY"))
        await conn.execute(
            text(
                "UPDATE jobs SET payload = jsonb_set(payload, '{remind_at}',"
                " to_jsonb(CAST(:t AS text))) WHERE payload->>'reminder_id' = :i"
            ),
            {"t": late.isoformat(), "i": reminder["id"]},
        )
        await conn.execute(text("ALTER TABLE jobs FORCE ROW LEVEL SECURITY"))
    await _run_due(world, settings, owner_engine)
    assert whatsapp.sent == []
    assert (await _status(owner_engine, reminder["id"]))[0] == "missed"


async def test_morning_briefing(
    world: World, whatsapp: FakeChannel, settings: Settings, owner_engine: AsyncEngine
) -> None:
    await _open_window(owner_engine)
    async with world.client() as client:
        assert (await client.get("/api/v1/briefing", headers=world.alice.headers)).json() == {
            "enabled": False,
            "at": "07:00:00",
        }
        put = await client.put(
            "/api/v1/briefing", json={"enabled": True, "at": "06:45"}, headers=world.alice.headers
        )
        assert put.status_code == 200, put.text
        shown = (await client.get("/api/v1/briefing", headers=world.alice.headers)).json()
        await _run_due(world, settings, owner_engine, calendar="Events for today:\n- 15:10 Rowing")
        # Turning it off again stops it.
        await client.put("/api/v1/briefing", json={"enabled": False}, headers=world.alice.headers)
        off = (await client.get("/api/v1/briefing", headers=world.alice.headers)).json()
    assert shown == {"enabled": True, "at": "06:45:00"}
    [(to, message)] = whatsapp.sent
    assert to == ALICE_WHATSAPP
    assert message.startswith("Good morning!")
    assert "- 15:10 Rowing" in message
    assert "No tasks due today." in message
    assert off["enabled"] is False


async def test_jarvis_sets_reminders_from_chat(
    world: World, fake_llm: FakeLLM, fake_ai: AIServices
) -> None:
    saved = fake_ai.tools
    fake_ai.tools = default_tools()
    at = (datetime.now(UTC) + timedelta(days=1)).replace(tzinfo=None, microsecond=0).isoformat()
    try:
        async with world.client() as client:
            fake_llm.tool_script = script(
                [
                    ToolCall(
                        "reminders_create", {"text": "Pack PE kit", "at": at, "for_person": "dan"}
                    )
                ]
            )
            await client.post(
                "/api/v1/chat",
                json={"content": "Remind Dan to pack his PE kit"},
                headers=world.alice.headers,
            )
            output = next(m.content for m in fake_llm.prompts[-1] if m.role == "tool")
            fake_llm.tool_script = script(
                [ToolCall("reminders_create", {"text": "x", "at": at, "for_person": "Nobody"})]
            )
            await client.post(
                "/api/v1/chat", json={"content": "Remind nobody"}, headers=world.alice.headers
            )
            unknown = next(m.content for m in fake_llm.prompts[-1] if m.role == "tool")
            dans = await _reminders(client, world.dan)
    finally:
        fake_ai.tools = saved
        fake_llm.tool_script = None
    assert "Reminder set for dan: “Pack PE kit”" in output
    assert "There's no one called “Nobody”" in unknown
    assert [r["text"] for r in dans] == ["Pack PE kit"]
