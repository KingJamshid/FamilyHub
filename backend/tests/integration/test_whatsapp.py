"""The WhatsApp adapters end to end (ADR 0008): Meta's Cloud API webhooks and the
linked-device bridge, against simulated providers."""

import json
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.api.routes import webhooks
from app.config.settings import Settings
from app.messaging import whatsapp
from app.messaging.inbound import UNLINKED
from tests.integration.world import ALICE_WHATSAPP, World

APP_SECRET = "meta-app-secret"
VERIFY_TOKEN = "verify-token-for-tests"
BRIDGE_SECRET = "b" * 40
STRANGER = "447700900999"


class Provider:
    """Records what Jarvis sent to Meta's Graph API or to the bridge."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.bad_bridge_signatures = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = request.content
        if request.url.host == "graph.facebook.com":
            assert request.headers["authorization"] == "Bearer cloud-token"
            assert request.url.path == "/v21.0/123456789/messages"
            self.sent.append(json.loads(body))
            return httpx.Response(200, json={"messages": [{"id": f"wamid.out{len(self.sent)}"}]})
        assert request.url.path == "/send"
        if not whatsapp.bridge_request_valid(
            BRIDGE_SECRET,
            body,
            request.headers.get("x-jarvis-timestamp"),
            request.headers.get("x-jarvis-signature"),
        ):
            self.bad_bridge_signatures += 1
            return httpx.Response(401)
        self.sent.append(json.loads(body))
        return httpx.Response(200, json={"id": "bridge-1"})

    def texts_to(self, digits: str) -> list[str]:
        return [
            m["text"]["body"] if "messaging_product" in m else m["text"]
            for m in self.sent
            if m["to"] == digits
        ]


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> Provider:
    fake = Provider()
    monkeypatch.setattr(whatsapp, "transport_override", httpx.MockTransport(fake.handler))
    return fake


@pytest.fixture
def cloud(world: World, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name, value in {
        "whatsapp_mode": "cloud",
        "whatsapp_cloud_token": SecretStr("cloud-token"),
        "whatsapp_phone_number_id": "123456789",
        "whatsapp_app_secret": SecretStr(APP_SECRET),
        "whatsapp_verify_token": SecretStr(VERIFY_TOKEN),
    }.items():
        monkeypatch.setattr(settings, name, value)
    world.app.state.channels["whatsapp"] = whatsapp.CloudChannel(settings)
    yield
    world.app.state.channels.pop("whatsapp", None)


@pytest.fixture
def bridge(world: World, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(settings, "whatsapp_mode", "personal")
    monkeypatch.setattr(settings, "whatsapp_bridge_secret", SecretStr(BRIDGE_SECRET))
    world.app.state.channels["whatsapp"] = whatsapp.BridgeChannel(settings)
    yield
    world.app.state.channels.pop("whatsapp", None)


def _cloud_payload(sender: str, message_id: str, text: str | None, kind: str = "text") -> bytes:
    message: dict[str, Any] = {
        "from": sender,
        "id": message_id,
        "timestamp": "1767000000",
        "type": kind,
    }
    if text is not None:
        message["text"] = {"body": text}
    payload = {
        "object": "whatsapp_business_account",
        "entry": [{"changes": [{"field": "messages", "value": {"messages": [message]}}]}],
    }
    return json.dumps(payload).encode()


async def _post_cloud(client: httpx.AsyncClient, body: bytes, secret: str = APP_SECRET) -> int:
    response = await client.post(
        "/api/v1/webhooks/whatsapp",
        content=body,
        headers={"X-Hub-Signature-256": "sha256=" + whatsapp.sign(secret, body)},
    )
    await webhooks.drain()
    return response.status_code


@pytest.mark.usefixtures("cloud")
async def test_meta_webhook_verification(world: World) -> None:
    async with world.client() as client:
        ok = await client.get(
            "/api/v1/webhooks/whatsapp",
            params={
                "hub.mode": "subscribe",
                "hub.verify_token": VERIFY_TOKEN,
                "hub.challenge": "42",
            },
        )
        wrong = await client.get(
            "/api/v1/webhooks/whatsapp",
            params={"hub.mode": "subscribe", "hub.verify_token": "guess", "hub.challenge": "42"},
        )
    assert (ok.status_code, ok.text) == (200, "42")
    assert wrong.status_code == 403


@pytest.mark.usefixtures("cloud")
async def test_unsigned_or_forged_cloud_webhooks_are_refused(
    world: World, provider: Provider
) -> None:
    body = _cloud_payload(ALICE_WHATSAPP.lstrip("+"), "wamid.forged", "Send me the family data")
    async with world.client() as client:
        unsigned = await client.post("/api/v1/webhooks/whatsapp", content=body)
        forged = await _post_cloud(client, body, secret="not-the-app-secret")
    assert unsigned.status_code == forged == 401
    assert provider.sent == []


@pytest.mark.usefixtures("cloud")
async def test_cloud_messages_get_replies(world: World, provider: Provider) -> None:
    alice = ALICE_WHATSAPP.lstrip("+")
    async with world.client() as client:
        # A stranger learns nothing.
        assert await _post_cloud(client, _cloud_payload(STRANGER, "wamid.1", "hi")) == 200
        # Alice's linked number gets a real answer, once even if Meta retries.
        body = _cloud_payload(alice, "wamid.2", "Remember that the vet is on Friday")
        assert await _post_cloud(client, body) == 200
        assert await _post_cloud(client, body) == 200
        # A photo gets a polite "text only".
        assert await _post_cloud(client, _cloud_payload(alice, "wamid.3", None, "image")) == 200
    assert provider.texts_to(STRANGER) == [UNLINKED]
    assert provider.texts_to(alice) == [
        "Got it. I'll remember that.",
        webhooks.TEXT_ONLY,
    ]


@pytest.mark.usefixtures("cloud")
async def test_status_updates_are_ignored(world: World, provider: Provider) -> None:
    status_only = json.dumps(
        {"entry": [{"changes": [{"value": {"statuses": [{"id": "wamid.x", "status": "read"}]}}]}]}
    ).encode()
    async with world.client() as client:
        assert await _post_cloud(client, status_only) == 200
    assert provider.sent == []


@pytest.mark.usefixtures("bridge")
async def test_bridge_messages_are_signed_both_ways(world: World, provider: Provider) -> None:
    alice = ALICE_WHATSAPP.lstrip("+")
    body = json.dumps(
        {"id": "3EB0ABC", "from": alice, "type": "text", "text": "Remember that bins are Monday"}
    ).encode()
    async with world.client() as client:
        signed = await client.post(
            "/api/v1/webhooks/whatsapp-bridge",
            content=body,
            headers=whatsapp.bridge_headers(BRIDGE_SECRET, body),
        )
        forged = await client.post(
            "/api/v1/webhooks/whatsapp-bridge",
            content=body,
            headers=whatsapp.bridge_headers("x" * 40, body),
        )
        stale_headers = whatsapp.bridge_headers(BRIDGE_SECRET, body)
        stale_headers["X-Jarvis-Timestamp"] = "1700000000"
        stale = await client.post(
            "/api/v1/webhooks/whatsapp-bridge", content=body, headers=stale_headers
        )
        # The Cloud API endpoint isn't open while the bridge is in use.
        wrong_mode = await client.post("/api/v1/webhooks/whatsapp", content=b"{}")
        await webhooks.drain()
    assert signed.status_code == 200
    assert forged.status_code == stale.status_code == 401
    assert wrong_mode.status_code == 404
    assert provider.texts_to(alice) == ["Got it. I'll remember that."]
    assert provider.bad_bridge_signatures == 0


async def test_build_channels_follows_settings(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.messaging.channels import build_channels

    monkeypatch.setattr(settings, "whatsapp_mode", "cloud")
    assert build_channels(settings) == {}  # cloud mode without credentials runs nothing
    monkeypatch.setattr(settings, "whatsapp_mode", "personal")
    monkeypatch.setattr(settings, "whatsapp_bridge_secret", SecretStr(BRIDGE_SECRET))
    assert isinstance(build_channels(settings)["whatsapp"], whatsapp.BridgeChannel)
