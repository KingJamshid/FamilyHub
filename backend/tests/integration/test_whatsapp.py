"""Each family's own Jarvis WhatsApp number, end to end (ADR 0008).

A family's owner sets the number up on the Connections page; Jarvis runs a bridge for it
(simulated here: no Node.js process is started). Messages on a family's number can only
concern that family, every request is signed with that family's own secret, and a person
in two families gets each family's answers from that family's number.
"""

import json
import sys
import time
import uuid
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.api.routes import webhooks
from app.config.settings import Settings
from app.messaging import bridges, whatsapp
from app.messaging.bridges import BridgeChannel, BridgeProcess, Bridges, Channels, Launch
from app.messaging.inbound import NOT_THIS_FAMILY, UNLINKED
from app.models.base import ChatMessage
from app.models.fake import FakeLLM
from tests.integration.world import ALICE_WHATSAPP, Actor, World

FAMILY_NUMBER = "+447700900100"
BUSINESS_NUMBER = "+447700900200"
STRANGER = "447700900999"


class Phones:
    """Records what Jarvis sent through each family's bridge, checking the signature."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self.sent: list[tuple[int, dict[str, Any]]] = []  # (bridge port, message)
        self.bad_signatures = 0
        self.errors: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/send"
        port = request.url.port or 0
        registry: Channels = self.app.state.channels
        assert registry.bridges is not None
        found = [
            p.channel
            for p in registry.bridges._by_tenant.values()  # pyright: ignore[reportPrivateUsage]
            if p.port == port
        ]
        if not found:
            self.errors.append(f"no bridge on port {port}")
            return httpx.Response(404)
        channel = found[0]
        if not whatsapp.bridge_request_valid(
            channel.secret,
            request.content,
            request.headers.get("x-jarvis-timestamp"),
            request.headers.get("x-jarvis-signature"),
        ):
            self.bad_signatures += 1
            return httpx.Response(401)
        self.sent.append((port, json.loads(request.content)))
        return httpx.Response(200, json={"id": f"out-{len(self.sent)}"})

    def texts_to(self, digits: str, channel: BridgeChannel | None = None) -> list[str]:
        port = int(channel.url.rsplit(":", 1)[1]) if channel else None
        return [m["text"] for p, m in self.sent if m["to"] == digits and port in (None, p)]


@pytest.fixture(autouse=True)
def no_bridges_left_over(world: World) -> Iterator[None]:
    """The test app is shared: start each test with no families' bridges registered."""
    registry: Channels = world.app.state.channels
    assert registry.bridges is not None
    registry.bridges.stop_all()
    yield
    registry.bridges.stop_all()


@pytest.fixture
def phones(world: World, monkeypatch: pytest.MonkeyPatch) -> Phones:
    fake = Phones(world.app)
    monkeypatch.setattr(bridges, "transport_override", httpx.MockTransport(fake.handler))
    return fake


async def _set_up(client: httpx.AsyncClient, actor: Actor, number: str) -> httpx.Response:
    return await client.put(
        "/api/v1/whatsapp/setup", json={"number": number}, headers=actor.headers
    )


def _channel(world: World, tenant_id: uuid.UUID | None) -> BridgeChannel:
    registry: Channels = world.app.state.channels
    assert registry.bridges is not None and tenant_id is not None
    channel = registry.bridges.channel_for_tenant(tenant_id)
    assert channel is not None
    return channel


async def _message(
    client: httpx.AsyncClient,
    channel: BridgeChannel,
    sender: str,
    text: str,
    message_id: str | None = None,
    secret: str | None = None,
) -> int:
    body = json.dumps(
        {"id": message_id or uuid.uuid4().hex, "from": sender, "type": "text", "text": text}
    ).encode()
    response = await client.post(
        f"/api/v1/webhooks/whatsapp-bridge/{channel.bridge_id}",
        content=body,
        headers=whatsapp.bridge_headers(secret or channel.secret, body),
    )
    await webhooks.drain()
    return response.status_code


async def test_owners_set_up_their_familys_number(world: World) -> None:
    async with world.client() as client:
        before = (await client.get("/api/v1/whatsapp/setup", headers=world.alice.headers)).json()
        bob = await _set_up(client, world.bob, FAMILY_NUMBER)  # an adult, not an admin
        dan = await _set_up(client, world.dan, FAMILY_NUMBER)
        bad = await _set_up(client, world.alice, "07700 900100")  # not international
        ok = await _set_up(client, world.alice, "+44 7700 900100")
        # The same number can't be another family's too (they'd see each other's messages).
        taken = await _set_up(client, world.frank, FAMILY_NUMBER)
        for_bob = (await client.get("/api/v1/whatsapp/setup", headers=world.bob.headers)).json()
        config = (await client.get("/api/v1/messaging/config", headers=world.bob.headers)).json()
        for_frank = (await client.get("/api/v1/whatsapp/setup", headers=world.frank.headers)).json()
        audit = (await client.get("/api/v1/audit", headers=world.alice.headers)).json()
    assert before["state"] == "not_set_up" and before["can_change"] is True
    assert bob.status_code == dan.status_code == 403
    assert bad.status_code == 400 and "international format" in bad.json()["error"]["message"]
    assert ok.status_code == 200, ok.text
    assert ok.json()["number"] == FAMILY_NUMBER and ok.json()["enabled"] is True
    assert taken.status_code == 400 and "another family" in taken.json()["error"]["message"]
    assert for_bob["number"] == FAMILY_NUMBER and for_bob["can_change"] is False
    assert for_bob["qr"] is None  # linking a phone is for owners and admins
    assert config["whatsapp"]["number"] == FAMILY_NUMBER
    assert for_frank["state"] == "not_set_up"  # another family sees nothing of it
    assert any(e["event_type"] == "whatsapp.setup_changed" for e in audit)


async def test_messages_are_signed_both_ways_per_family(world: World, phones: Phones) -> None:
    alice = ALICE_WHATSAPP.lstrip("+")
    async with world.client() as client:
        await _set_up(client, world.alice, FAMILY_NUMBER)
        franks = await _set_up(client, world.frank, BUSINESS_NUMBER)
        assert franks.status_code == 200, franks.text
        smiths, joneses = _channel(world, world.a.tenant_id), _channel(world, world.frank.tenant_id)
        ok = await _message(client, smiths, alice, "Remember that bins are Monday", "m1")
        retried = await _message(client, smiths, alice, "Remember that bins are Monday", "m1")
        # Signed with another family's secret, or forged, or replayed later: refused.
        other_secret = await _message(client, smiths, alice, "hi", secret=joneses.secret)
        forged = await _message(client, smiths, alice, "hi", secret="x" * 40)
        body = json.dumps({"id": "m9", "from": alice, "type": "text", "text": "hi"}).encode()
        stale = whatsapp.bridge_headers(smiths.secret, body)
        stale["X-Jarvis-Timestamp"] = "1700000000"
        replayed = await client.post(
            f"/api/v1/webhooks/whatsapp-bridge/{smiths.bridge_id}", content=body, headers=stale
        )
        unknown = await client.post(
            f"/api/v1/webhooks/whatsapp-bridge/{uuid.uuid4()}", content=body, headers=stale
        )
        stranger = await _message(client, smiths, STRANGER, "hi")
        # Alice is only in the Smith family: the Jones's number won't talk to her.
        wrong_family = await _message(client, joneses, alice, "When is the vet?")
    assert ok == retried == stranger == wrong_family == 200
    assert other_secret == forged == replayed.status_code == 401
    assert unknown.status_code == 404
    assert phones.texts_to(alice, smiths) == ["Got it. I'll remember that."]  # once
    assert phones.texts_to(alice, joneses) == [NOT_THIS_FAMILY]
    assert phones.texts_to(STRANGER) == [UNLINKED]
    assert phones.bad_signatures == 0


async def test_someone_in_two_families_gets_each_familys_answers(
    world: World, phones: Phones
) -> None:
    bob_phone = "447700900222"
    async with world.client() as client:
        await _set_up(client, world.alice, FAMILY_NUMBER)
        await _set_up(client, world.bob_c, BUSINESS_NUMBER)  # Bob owns the business
        smiths, business = _channel(world, world.a.tenant_id), _channel(world, world.c.tenant_id)
        # Bob links his number once (from either family's number).
        code = (
            await client.post("/api/v1/channels/whatsapp/link", headers=world.bob.headers)
        ).json()["code"]
        await _message(client, smiths, bob_phone, f"LINK {code}")
        [pending] = [
            c
            for c in (await client.get("/api/v1/channels", headers=world.bob.headers)).json()
            if c["status"] == "awaiting_approval"
        ]
        await client.post(f"/api/v1/channels/{pending['id']}/approve", headers=world.bob.headers)
        await _message(client, smiths, bob_phone, "Remember that the vet is on Friday")
        await _message(client, business, bob_phone, "Remember that invoices go out on the 1st")
        family = (await client.get("/api/v1/memories", headers=world.bob.headers)).json()
        work = (await client.get("/api/v1/memories", headers=world.bob_c.headers)).json()
    family_text, work_text = json.dumps(family).lower(), json.dumps(work).lower()
    assert "vet is on friday" in family_text and "invoices" not in family_text
    assert "invoices go out" in work_text and "vet" not in work_text
    assert phones.texts_to(bob_phone, business) == ["Got it. I'll remember that."]


# --- Running the bridge ------------------------------------------------------------------

FAKE_BRIDGE = """
import json, sys, time
def say(state, **extra):
    print("JARVIS-STATUS " + json.dumps({"state": state, **extra}), flush=True)
print("starting (an ordinary log line)", flush=True)
say("waiting_for_scan", qr="2@fake-qr-code")
time.sleep(0.6)
say("connected", number="447700900100")
time.sleep(30)
"""


def _fake_launch(script: str) -> Any:
    def launch(process: BridgeProcess) -> Launch:
        return Launch([sys.executable, "-c", script], str(process.bridge_dir), {})

    return launch


def _wait_for(check: Any, seconds: float = 10.0) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.05)
    raise AssertionError("timed out")


@pytest.fixture
def running(
    world: World, settings: Settings, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Iterator[Bridges]:
    registry: Channels = world.app.state.channels
    assert registry.bridges is not None
    monkeypatch.setattr(settings, "run_whatsapp_bridges", True)
    monkeypatch.setattr(settings, "whatsapp_bridge_dir", str(tmp_path))
    monkeypatch.setattr(registry.bridges, "_launch", _fake_launch(FAKE_BRIDGE))
    yield registry.bridges
    registry.bridges.stop_all()


async def test_jarvis_runs_the_bridge_and_shows_the_qr_code(world: World, running: Bridges) -> None:
    async with world.client() as client:
        await _set_up(client, world.alice, FAMILY_NUMBER)
        process = running.process(world.a.tenant_id)
        assert process is not None
        _wait_for(lambda: process.state == "waiting_for_scan")
        scanning = (await client.get("/api/v1/whatsapp/setup", headers=world.alice.headers)).json()
        for_bob = (await client.get("/api/v1/whatsapp/setup", headers=world.bob.headers)).json()
        _wait_for(lambda: process.state == "connected")
        linked = (await client.get("/api/v1/whatsapp/setup", headers=world.alice.headers)).json()
        config = (await client.get("/api/v1/messaging/config", headers=world.bob.headers)).json()
        off = await client.put(
            "/api/v1/whatsapp/setup",
            json={"number": FAMILY_NUMBER, "enabled": False},
            headers=world.alice.headers,
        )
        removed = await client.delete("/api/v1/whatsapp/setup", headers=world.alice.headers)
        after = (await client.get("/api/v1/whatsapp/setup", headers=world.alice.headers)).json()
    assert scanning["state"] == "waiting_for_scan" and scanning["qr"] == "2@fake-qr-code"
    assert for_bob["qr"] is None
    assert linked["state"] == "connected" and linked["qr"] is None
    assert config["whatsapp"]["running"] is True
    assert off.json()["state"] == "stopped"
    assert removed.status_code == 204 and after["state"] == "not_set_up"
    assert not (process.auth_dir).exists()  # the linked-device session is deleted


def test_a_bridge_that_stops_is_restarted(
    settings: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bridges, "RESTART_DELAYS", (0.2,))
    crashing = (
        'import sys\nprint(\'JARVIS-STATUS {"state": "connected"}\', flush=True)\nsys.exit(1)\n'
    )
    starts: list[float] = []

    def launch(process: BridgeProcess) -> Launch:
        starts.append(time.monotonic())
        return Launch([sys.executable, "-c", crashing], str(tmp_path), {})

    channel = BridgeChannel(uuid.uuid4(), uuid.uuid4(), FAMILY_NUMBER, 3999, "s" * 40)
    process = BridgeProcess(
        channel, bridge_dir=tmp_path, api_url="http://127.0.0.1:1", launch=launch
    )
    process.start()
    _wait_for(lambda: len(starts) >= 2)
    process.stop()
    assert process.state == "stopped"


# --- Forwards to Jarvis, and the family group (ADR 0010) --------------------------------

TRIP_FORM = {
    "kind": "form",
    "title": "Sign the swimming gala consent form",
    "due_date": "2027-01-08",
    "concerns": "Ayda",
    "confidence": 0.9,
}


@pytest.fixture
def extracting(fake_llm: FakeLLM, monkeypatch: pytest.MonkeyPatch) -> FakeLLM:
    """The model finds a form in any message that mentions a gala; chat as usual."""
    chat = fake_llm.reply

    def reply(messages: Sequence[ChatMessage]) -> str:
        last = messages[-1].content
        if last.startswith("<message>"):
            return json.dumps({"items": [TRIP_FORM] if "gala" in last.lower() else []})
        return chat(messages)

    monkeypatch.setattr(fake_llm, "reply", reply)
    return fake_llm


async def _bridge_post(
    client: httpx.AsyncClient, channel: BridgeChannel, payload: dict[str, Any]
) -> int:
    body = json.dumps({"id": uuid.uuid4().hex, "type": "text", **payload}).encode()
    response = await client.post(
        f"/api/v1/webhooks/whatsapp-bridge/{channel.bridge_id}",
        content=body,
        headers=whatsapp.bridge_headers(channel.secret, body),
    )
    await webhooks.drain()
    return response.status_code


async def _suggestions(client: httpx.AsyncClient, actor: Actor) -> list[dict[str, Any]]:
    return (await client.get("/api/v1/inbox/items", headers=actor.headers)).json()


async def test_forwarding_a_message_to_jarvis_adds_suggestions(
    world: World, phones: Phones, extracting: FakeLLM
) -> None:
    alice = ALICE_WHATSAPP.lstrip("+")
    async with world.client() as client:
        await _set_up(client, world.alice, FAMILY_NUMBER)
        smiths = _channel(world, world.a.tenant_id)
        await _bridge_post(
            client,
            smiths,
            {
                "from": alice,
                "text": "Swimming gala on Friday, consent forms back by the 8th",
                "forwarded": True,
            },
        )
        await _bridge_post(
            client, smiths, {"from": alice, "text": "Lovely weather today", "forwarded": True}
        )
        found = await _suggestions(client, world.bob)  # the other parent sees it too
    replies = phones.texts_to(alice, smiths)
    assert replies[0] == (
        "Added to the Inbox for the parents to review:\n• Sign the swimming gala consent form"
    )
    assert replies[1].startswith("I didn't find anything to do")
    form = next(i for i in found if i["title"] == TRIP_FORM["title"])
    assert form["source"] == "whatsapp" and form["sender"] == "Forwarded by Alice"
    assert form["link"] is None and "gala on Friday" not in json.dumps(found)  # text not kept


async def test_jarvis_reads_the_family_group_quietly(
    world: World, phones: Phones, extracting: FakeLLM
) -> None:
    alice = ALICE_WHATSAPP.lstrip("+")
    group = "120363000000000001@g.us"
    in_group = {"group": group, "group_name": "Smith family"}
    async with world.client() as client:
        await _set_up(client, world.alice, FAMILY_NUMBER)
        smiths = _channel(world, world.a.tenant_id)
        calls_before = len(extracting.prompts)
        # Someone in the group who isn't linked to the family: never read at all.
        await _bridge_post(
            client,
            smiths,
            {"from": STRANGER, "text": "The gala is on Friday, sign the form", **in_group},
        )
        not_read = len(extracting.prompts) == calls_before
        # Small talk is skipped; something to do becomes a suggestion; no replies.
        await _bridge_post(client, smiths, {"from": alice, "text": "ok thanks!", **in_group})
        await _bridge_post(
            client,
            smiths,
            {"from": alice, "text": "Reminder the swimming gala form is due Friday", **in_group},
        )
        found = await _suggestions(client, world.alice)
        quiet = list(phones.sent)
        # Addressed: Jarvis answers in the group, with only what the whole family may see.
        await _bridge_post(
            client,
            smiths,
            {"from": alice, "text": "Jarvis, what about our holiday and Project X?", **in_group},
        )
    assert not_read
    assert quiet == []  # nothing said in the group until Jarvis was addressed
    form = next(i for i in found if i["title"] == TRIP_FORM["title"])
    assert form["sender"] == "Alice in Smith family"
    [(_, answer)] = phones.sent
    assert answer["group"] == group and "to" not in answer
    assert "18-25 July" in answer["text"]  # a family memory
    assert "Project X" not in answer["text"]  # Alice's private memory stays out of the group
