"""Messaging channels: linking, inbound handling and free delivery (BUILD_SPEC §70, ADR 0008).

A fake WhatsApp channel stands in for the real adapters; it behaves like the Cloud API
(replies free for 24 hours after the person's last message).
"""

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config.settings import Settings
from app.conversations.service import TEXT_CONFIRM_NOTE
from app.messaging import email, push
from app.messaging.fake import FakeChannel
from app.messaging.identities import ClaimOutcome, mask
from app.messaging.inbound import CLAIM_REPLIES, UNLINKED, InboundResult, handle_inbound
from app.models.base import ToolCall
from app.models.fake import FakeLLM
from app.models.services import AIServices
from app.tools.registry import ToolRegistry
from tests.integration.test_tools import SEND, SENT, script
from tests.integration.world import ALICE_WHATSAPP, Actor, World

BOB_PHONE = "+447700900222"
STRANGER = "+447700900999"

_counter = iter(range(1_000_000))


@pytest.fixture
def whatsapp(world: World) -> Iterator[FakeChannel]:
    channel = FakeChannel()
    world.app.state.channels["whatsapp"] = channel
    yield channel
    world.app.state.channels.pop("whatsapp", None)


async def _receive(
    world: World, channel: FakeChannel, sender: str, message: str, message_id: str | None = None
) -> InboundResult:
    return await handle_inbound(
        world.app.state.engine,
        world.app.state.ai,
        world.app.state.settings,
        channel,
        # WhatsApp sends numbers without the "+".
        address=sender.lstrip("+"),
        text=message,
        provider_message_id=message_id or f"wamid.{next(_counter)}",
    )


async def _start_link(client: httpx.AsyncClient, actor: Actor) -> str:
    response = await client.post("/api/v1/channels/whatsapp/link", headers=actor.headers)
    assert response.status_code == 201, response.text
    return response.json()["code"]


async def _channels(client: httpx.AsyncClient, actor: Actor) -> list[dict[str, Any]]:
    return (await client.get("/api/v1/channels", headers=actor.headers)).json()


async def _link(
    world: World, client: httpx.AsyncClient, channel: FakeChannel, actor: Actor, phone: str
) -> str:
    code = await _start_link(client, actor)
    claimed = await _receive(world, channel, phone, f"link {code.lower()}")
    assert claimed.reply == CLAIM_REPLIES[ClaimOutcome.CLAIMED]
    [identity] = [c for c in await _channels(client, actor) if c["status"] == "awaiting_approval"]
    approved = await client.post(
        f"/api/v1/channels/{identity['id']}/approve", headers=actor.headers
    )
    assert approved.json()["status"] == "active", approved.text
    return identity["id"]


async def test_linking_needs_the_phone_and_the_app(
    world: World, whatsapp: FakeChannel, fake_llm: FakeLLM
) -> None:
    async with world.client() as client:
        code = await _start_link(client, world.bob)
        await _receive(world, whatsapp, BOB_PHONE, f"LINK {code}")
        [pending] = await _channels(client, world.bob)
        assert pending["status"] == "awaiting_approval"
        assert pending["address"] == mask(BOB_PHONE) == "+44 •••• 0222"

        # Until approved in the app, the number is a stranger.
        prompts = len(fake_llm.prompts)
        early = await _receive(world, whatsapp, BOB_PHONE, "What's on today?")
        assert early.reply == UNLINKED
        assert len(fake_llm.prompts) == prompts

        await client.post(f"/api/v1/channels/{pending['id']}/approve", headers=world.bob.headers)
        reply = await _receive(world, whatsapp, BOB_PHONE, "Hello Jarvis")
        assert reply.events[-1] == "done"
        assert whatsapp.last_to(BOB_PHONE) == reply.reply
        conversations = (
            await client.get("/api/v1/conversations", headers=world.bob.headers)
        ).json()
    assert [c["channel"] for c in conversations if c["title"] == "Hello Jarvis"] == ["whatsapp"]


async def test_codes_are_single_use_and_guessing_is_throttled(
    world: World, whatsapp: FakeChannel
) -> None:
    async with world.client() as client:
        code = await _start_link(client, world.bob)
        for _ in range(5):
            wrong = await _receive(world, whatsapp, STRANGER, "LINK AAAA2222")
            assert wrong.reply == CLAIM_REPLIES[ClaimOutcome.INVALID]
        # The guesser is now locked out, even with the right code.
        locked = await _receive(world, whatsapp, STRANGER, f"LINK {code}")
        assert locked.reply == CLAIM_REPLIES[ClaimOutcome.THROTTLED]

        await _receive(world, whatsapp, BOB_PHONE, f"LINK {code}")
        reused = await _receive(world, whatsapp, "+447700900333", f"LINK {code}")
        assert reused.reply == CLAIM_REPLIES[ClaimOutcome.INVALID]
        # Asking again replaces the old request.
        await _start_link(client, world.bob)
        assert await _channels(client, world.bob) != []
        statuses = [c["status"] for c in await _channels(client, world.bob)]
    assert statuses == ["pending"]


async def test_expired_codes_and_approvals_fail(
    world: World, whatsapp: FakeChannel, owner_engine: AsyncEngine
) -> None:
    async with world.client() as client:
        code = await _start_link(client, world.bob)
        await _expire_links(owner_engine)
        late = await _receive(world, whatsapp, BOB_PHONE, f"LINK {code}")
        assert late.reply == CLAIM_REPLIES[ClaimOutcome.INVALID]

        code = await _start_link(client, world.bob)
        await _receive(world, whatsapp, BOB_PHONE, f"LINK {code}")
        [identity] = await _channels(client, world.bob)
        await _expire_links(owner_engine)
        approved = await client.post(
            f"/api/v1/channels/{identity['id']}/approve", headers=world.bob.headers
        )
    assert approved.status_code == 404


async def test_a_number_belongs_to_one_person(world: World, whatsapp: FakeChannel) -> None:
    async with world.client() as client:
        code = await _start_link(client, world.bob)
        taken = await _receive(world, whatsapp, ALICE_WHATSAPP, f"LINK {code}")
        # Nobody but alice can approve alice's identity.
        others = await client.post(
            f"/api/v1/channels/{world.channel_identity_id}/approve", headers=world.bob.headers
        )
    assert taken.reply == CLAIM_REPLIES[ClaimOutcome.ALREADY_LINKED]
    assert others.status_code == 404


async def test_children_cannot_link(world: World) -> None:
    async with world.client() as client:
        response = await client.post("/api/v1/channels/whatsapp/link", headers=world.dan.headers)
    assert response.status_code == 403


async def test_retries_are_handled_once(world: World, whatsapp: FakeChannel) -> None:
    first = await _receive(world, whatsapp, STRANGER, "hello", message_id="wamid.same")
    again = await _receive(world, whatsapp, STRANGER, "hello", message_id="wamid.same")
    assert first.handled and not again.handled
    assert len(whatsapp.sent) == 1


async def test_unlinking_or_revoking_cuts_the_number_off(
    world: World, whatsapp: FakeChannel, owner_engine: AsyncEngine
) -> None:
    linked = await _receive(world, whatsapp, ALICE_WHATSAPP, "hi")
    assert linked.reply != UNLINKED
    async with world.client() as client:
        bob_link = await _link(world, client, whatsapp, world.bob, BOB_PHONE)
        await client.delete(f"/api/v1/channels/{bob_link}", headers=world.bob.headers)
    assert (await _receive(world, whatsapp, BOB_PHONE, "hi")).reply == UNLINKED
    # Revoking alice's channel session (e.g. "sign out everywhere") also cuts it off.
    async with owner_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE auth_sessions SET revoked_at = now() WHERE id ="
                " (SELECT session_id FROM channel_identities WHERE address = :a)"
            ),
            {"a": ALICE_WHATSAPP},
        )
    assert (await _receive(world, whatsapp, ALICE_WHATSAPP, "hi")).reply == UNLINKED


async def test_switch_changes_family_for_the_number_only(
    world: World, whatsapp: FakeChannel
) -> None:
    async with world.client() as client:
        await _link(world, client, whatsapp, world.bob, BOB_PHONE)
        listing = (await _receive(world, whatsapp, BOB_PHONE, "switch")).reply or ""
        lines = [line for line in listing.splitlines() if line[:1].isdigit()]
        business = next(line for line in lines if world.c.name in line)
        assert "(current)" in next(line for line in lines if world.a.name in line)
        switched = await _receive(world, whatsapp, BOB_PHONE, f"SWITCH {business[0]}")
        assert switched.reply == f"Switched to {world.c.name}."
        again = (await _receive(world, whatsapp, BOB_PHONE, "SWITCH")).reply or ""
        web = await client.get("/api/v1/tenants/current", headers=world.bob.headers)
    assert f"{world.c.name} (current)" in again
    assert web.json()["id"] == str(world.a.tenant_id)  # the browser session is unchanged
    assert (await _receive(world, whatsapp, BOB_PHONE, "SWITCH 9")).reply.startswith("There's no")  # type: ignore[union-attr]


async def test_yes_confirms_and_no_cancels_from_whatsapp(
    world: World, whatsapp: FakeChannel, fake_llm: FakeLLM, fake_ai: AIServices
) -> None:
    saved = fake_ai.tools
    fake_ai.tools = ToolRegistry([SEND])
    SENT.clear()
    try:
        fake_llm.tool_script = script(
            [ToolCall("test_send", {"to": "gran@example.com", "body": "Hi"})]
        )
        asked = await _receive(world, whatsapp, ALICE_WHATSAPP, "Tell Gran hi")
        assert (asked.reply or "").endswith(TEXT_CONFIRM_NOTE.strip())
        assert SENT == []
        done = await _receive(world, whatsapp, ALICE_WHATSAPP, "Yes")
        assert done.reply == "Done: Send “Hi” to gran@example.com"
        assert SENT == [{"to": "gran@example.com", "body": "Hi"}]

        fake_llm.tool_script = script(
            [ToolCall("test_send", {"to": "gran@example.com", "body": "Bye"})]
        )
        await _receive(world, whatsapp, ALICE_WHATSAPP, "Tell Gran bye")
        cancelled = await _receive(world, whatsapp, ALICE_WHATSAPP, "no")
        nothing = await _receive(world, whatsapp, ALICE_WHATSAPP, "yes")
    finally:
        fake_ai.tools = saved
        fake_llm.tool_script = None
    assert cancelled.reply == "Cancelled: Send “Bye” to gran@example.com"
    assert nothing.reply == "There's nothing waiting for a yes or no right now."
    assert len(SENT) == 1


# --- Proactive delivery ------------------------------------------------------------


@dataclass
class Senders:
    """Stand-ins for the push service and SMTP server."""

    push: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
    email: list[tuple[str, str, str]] = field(default_factory=list[tuple[str, str, str]])
    push_status: int = 201


@pytest.fixture
def senders(monkeypatch: pytest.MonkeyPatch) -> Senders:
    fake = Senders()

    async def fake_push(info: dict[str, Any], payload: str, _s: Settings) -> int:
        fake.push.append((info["endpoint"], payload))
        return fake.push_status

    async def fake_email(_s: Settings, to: str, subject: str, body: str) -> None:
        fake.email.append((to, subject, body))

    monkeypatch.setattr(push, "sender_override", fake_push)
    monkeypatch.setattr(email, "sender_override", fake_email)
    return fake


async def _test_delivery(client: httpx.AsyncClient, actor: Actor) -> dict[str, Any]:
    response = await client.post("/api/v1/notifications/test", headers=actor.headers)
    assert response.status_code == 200, response.text
    return response.json()


async def test_nothing_chargeable_is_sent(
    world: World, whatsapp: FakeChannel, senders: Senders
) -> None:
    # Alice's WhatsApp is linked but she hasn't messaged in 24h; push and email aren't set up.
    async with world.client() as client:
        result = await _test_delivery(client, world.alice)
    assert result == {
        "status": "no_free_channel",
        "channel": None,
        "attempts": [
            "whatsapp: would be charged (paid messages are off)",
            "push: not set up",
            "email: not set up",
        ],
    }
    assert whatsapp.sent == [] and senders.push == []


async def test_whatsapp_is_used_inside_the_free_window(world: World, whatsapp: FakeChannel) -> None:
    await _receive(world, whatsapp, ALICE_WHATSAPP, "Hi")
    async with world.client() as client:
        result = await _test_delivery(client, world.alice)
    assert (result["status"], result["channel"]) == ("sent", "whatsapp")
    assert whatsapp.last_to(ALICE_WHATSAPP).startswith("Jarvis test")


async def test_paid_messages_only_when_explicitly_allowed(
    world: World, whatsapp: FakeChannel, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "allow_paid_messages", True)
    async with world.client() as client:
        result = await _test_delivery(client, world.alice)
    assert (result["status"], result["channel"]) == ("sent", "whatsapp")


async def test_falls_back_to_push_then_email(
    world: World,
    whatsapp: FakeChannel,
    senders: Senders,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    owner_engine: AsyncEngine,
) -> None:
    monkeypatch.setattr(settings, "vapid_private_key", SecretStr("test-private-key"))
    monkeypatch.setattr(settings, "vapid_public_key", "test-public-key")
    monkeypatch.setattr(settings, "smtp_host", "smtp.example.com")
    monkeypatch.setattr(settings, "smtp_from", "jarvis@example.com")
    async with world.client() as client:
        by_push = await _test_delivery(client, world.alice)
        assert (by_push["channel"], by_push["attempts"]) == (
            "push",
            ["whatsapp: would be charged (paid messages are off)"],
        )
        [(endpoint, _payload)] = senders.push
        assert endpoint == "https://push.example.com/alice-laptop"

        # The browser unsubscribed (410 Gone): the subscription is dropped, email is used.
        senders.push_status = 410
        by_email = await _test_delivery(client, world.alice)
        assert by_email["channel"] == "email"
        assert senders.email[0][:2] == (world.alice.email, "Jarvis test")
        remaining = await owner_count_push(owner_engine)
    assert remaining == 0


async def test_push_endpoints_must_be_public_https(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    keys = {"p256dh": "B" * 87, "auth": "A" * 22}
    async with world.client() as client:
        for endpoint in (
            "https://127.0.0.1/push",
            "http://push.example.com/x",
            "https://10.0.0.5/x",
        ):
            refused = await client.post(
                "/api/v1/push/subscriptions",
                json={"endpoint": endpoint, "keys": keys},
                headers=world.bob.headers,
            )
            assert refused.status_code == 422, endpoint

        async def allow(_url: str) -> None:
            return None

        monkeypatch.setattr(push, "check_url", allow)
        added = await client.post(
            "/api/v1/push/subscriptions",
            json={"endpoint": "https://fcm.googleapis.com/fcm/send/abc", "keys": keys},
            headers=world.bob.headers,
        )
        assert added.status_code == 201
        removed = await client.delete(
            f"/api/v1/push/subscriptions/{added.json()['id']}", headers=world.bob.headers
        )
        # Alice's subscription isn't bob's to remove.
        hers = await client.delete(
            f"/api/v1/push/subscriptions/{world.push_subscription_id}", headers=world.bob.headers
        )
    assert removed.status_code == 204
    assert hers.status_code == 404


# --- helpers ------------------------------------------------------------------------


async def _expire_links(owner_engine: AsyncEngine) -> None:
    async with owner_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE channel_identities SET link_expires_at = :t"
                " WHERE link_expires_at IS NOT NULL"
            ),
            {"t": datetime.now(UTC) - timedelta(minutes=1)},
        )


async def owner_count_push(owner_engine: AsyncEngine) -> int:
    async with owner_engine.connect() as conn:
        return (await conn.execute(text("SELECT count(*) FROM push_subscriptions"))).scalar_one()
