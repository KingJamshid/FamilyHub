"""Voice: push-to-talk in the web app, spoken replies, and WhatsApp voice notes.

Fakes stand in for faster-whisper and Piper; the last test uses the real libraries when
they're installed (`uv sync --extra voice`) and a Piper voice is present.
"""

import base64
import importlib.util
import json
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.api.routes import webhooks
from app.config.settings import Settings
from app.messaging import inbound, whatsapp
from app.models.services import AIServices
from app.voice import PiperSynthesizer, VoiceOption, VoiceServices, WhisperTranscriber
from tests.integration.world import ALICE_WHATSAPP, World

WAV = b"RIFF\x24\x00\x00\x00WAVEfmt fake"


class FakeTranscriber:
    def __init__(self, text: str = "Remember that the dentist is on Tuesday") -> None:
        self.heard: list[bytes] = []
        self.hints: list[list[str]] = []
        self.text = text

    async def transcribe(self, audio: bytes, hints: Sequence[str] = ()) -> str:
        self.heard.append(audio)
        self.hints.append(list(hints))
        return self.text


class FakeSynthesizer:
    def __init__(self) -> None:
        self.spoken: list[str] = []
        self.how: list[tuple[str | None, float]] = []  # (voice, speed) per call

    def voices(self) -> list[VoiceOption]:
        return [VoiceOption("en_GB-alba-medium", "Alba"), VoiceOption("en_GB-cori-high", "Cori")]

    async def speak(self, text: str, *, voice: str | None = None, speed: float = 1.0) -> bytes:
        self.spoken.append(text)
        self.how.append((voice, speed))
        return WAV


@pytest.fixture
def voice(fake_ai: AIServices) -> Iterator[tuple[FakeTranscriber, FakeSynthesizer]]:
    saved = fake_ai.voice
    ears, mouth = FakeTranscriber(), FakeSynthesizer()
    fake_ai.voice = VoiceServices(ears, mouth)
    yield ears, mouth
    fake_ai.voice = saved


async def test_push_to_talk_and_spoken_replies(
    world: World, voice: tuple[FakeTranscriber, FakeSynthesizer]
) -> None:
    ears, mouth = voice
    async with world.client() as client:
        config = (await client.get("/api/v1/voice/config", headers=world.alice.headers)).json()
        reply = await client.post(
            "/api/v1/chat/voice",
            files={"audio": ("note.webm", b"opus-bytes", "audio/webm")},
            headers=world.alice.headers,
        )
        assert reply.status_code == 200, reply.text
        body = reply.json()
        spoken = await client.post(
            "/api/v1/speech",
            json={"message_id": body["message"]["id"]},
            headers=world.alice.headers,
        )
        # Someone else's reply can't be read aloud for you.
        theirs = await client.post(
            "/api/v1/speech", json={"message_id": body["message"]["id"]}, headers=world.bob.headers
        )
    assert config == {"listen": True, "speak": True}
    assert ears.heard == [b"opus-bytes"]
    assert body["transcript"] == "Remember that the dentist is on Tuesday"
    assert body["message"]["content"] == "Got it. I'll remember that."
    assert (spoken.status_code, spoken.headers["content-type"], spoken.content) == (
        200,
        "audio/wav",
        WAV,
    )
    assert mouth.spoken == ["Got it. I'll remember that."]
    assert theirs.status_code == 404


async def test_voice_cannot_continue_another_familys_conversation(
    world: World, voice: tuple[FakeTranscriber, FakeSynthesizer]
) -> None:
    async with world.client() as client:
        response = await client.post(
            "/api/v1/chat/voice",
            files={"audio": ("note.webm", b"opus", "audio/webm")},
            data={"conversation_id": str(world.conversation_id)},  # Family A's conversation
            headers=world.frank.headers,
        )
    assert response.status_code == 404


async def test_voice_off_is_explained(world: World, fake_ai: AIServices) -> None:
    saved = fake_ai.voice
    fake_ai.voice = VoiceServices()
    try:
        async with world.client() as client:
            config = (await client.get("/api/v1/voice/config", headers=world.alice.headers)).json()
            refused = await client.post(
                "/api/v1/chat/voice",
                files={"audio": ("a.webm", b"x", "audio/webm")},
                headers=world.alice.headers,
            )
    finally:
        fake_ai.voice = saved
    assert config == {"listen": False, "speak": False}
    assert refused.status_code == 503
    assert refused.json()["error"]["code"] == "VOICE_UNAVAILABLE"


# --- WhatsApp voice notes -----------------------------------------------------------

APP_SECRET = "meta-app-secret"


@pytest.fixture
def cloud(
    world: World, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> Iterator[list[dict[str, Any]]]:
    for name, value in {
        "whatsapp_mode": "cloud",
        "whatsapp_cloud_token": SecretStr("cloud-token"),
        "whatsapp_phone_number_id": "123456789",
        "whatsapp_app_secret": SecretStr(APP_SECRET),
        "whatsapp_verify_token": SecretStr("verify"),
    }.items():
        monkeypatch.setattr(settings, name, value)
    sent: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer cloud-token"
        if request.url.path == "/v21.0/987654321":
            return httpx.Response(
                200, json={"url": "https://lookaside.fbsbx.com/whatsapp/media/abc"}
            )
        if request.url.host == "lookaside.fbsbx.com":
            return httpx.Response(200, content=b"ogg-opus-voice-note")
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"messages": [{"id": "wamid.out"}]})

    monkeypatch.setattr(whatsapp, "transport_override", httpx.MockTransport(handler))
    world.app.state.channels["whatsapp"] = whatsapp.CloudChannel(settings)
    yield sent
    world.app.state.channels.pop("whatsapp", None)


def _voice_note(sender: str, message_id: str, media_id: str = "987654321") -> bytes:
    message = {
        "from": sender,
        "id": message_id,
        "type": "audio",
        "audio": {"id": media_id, "voice": True},
    }
    return json.dumps({"entry": [{"changes": [{"value": {"messages": [message]}}]}]}).encode()


async def _post(client: httpx.AsyncClient, body: bytes) -> None:
    response = await client.post(
        "/api/v1/webhooks/whatsapp",
        content=body,
        headers={"X-Hub-Signature-256": "sha256=" + whatsapp.sign(APP_SECRET, body)},
    )
    assert response.status_code == 200
    await webhooks.drain()


async def test_whatsapp_voice_notes_are_transcribed_and_answered(
    world: World, cloud: list[dict[str, Any]], voice: tuple[FakeTranscriber, FakeSynthesizer]
) -> None:
    ears, _ = voice
    async with world.client() as client:
        await _post(client, _voice_note(ALICE_WHATSAPP.lstrip("+"), "wamid.v1"))
        # A media id that isn't a plain number is never looked up.
        await _post(
            client, _voice_note(ALICE_WHATSAPP.lstrip("+"), "wamid.v2", media_id="../../me")
        )
    assert ears.heard == [b"ogg-opus-voice-note"]
    assert "Alice" in ears.hints[0]  # the family's names help the model
    texts = [m["text"]["body"] for m in cloud]
    assert texts == ["Got it. I'll remember that.", inbound.UNHEARD]


async def test_voice_notes_when_voice_is_off(
    world: World, cloud: list[dict[str, Any]], fake_ai: AIServices
) -> None:
    saved = fake_ai.voice
    fake_ai.voice = VoiceServices()
    try:
        async with world.client() as client:
            await _post(client, _voice_note(ALICE_WHATSAPP.lstrip("+"), "wamid.v3"))
    finally:
        fake_ai.voice = saved
    assert [m["text"]["body"] for m in cloud] == [inbound.NO_VOICE]


async def test_bridge_voice_notes(
    world: World,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    voice: tuple[FakeTranscriber, FakeSynthesizer],
) -> None:
    ears, _ = voice
    secret = "b" * 40
    monkeypatch.setattr(settings, "whatsapp_mode", "personal")
    monkeypatch.setattr(settings, "whatsapp_bridge_secret", SecretStr(secret))
    sent: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"id": "b1"})

    monkeypatch.setattr(whatsapp, "transport_override", httpx.MockTransport(handler))
    world.app.state.channels["whatsapp"] = whatsapp.BridgeChannel(settings)
    body = json.dumps(
        {
            "id": "3EB0VOICE",
            "from": ALICE_WHATSAPP.lstrip("+"),
            "type": "audio",
            "text": "",
            "audio": base64.b64encode(b"bridge-voice").decode(),
        }
    ).encode()
    try:
        async with world.client() as client:
            response = await client.post(
                "/api/v1/webhooks/whatsapp-bridge",
                content=body,
                headers=whatsapp.bridge_headers(secret, body),
            )
            await webhooks.drain()
    finally:
        world.app.state.channels.pop("whatsapp", None)
    assert response.status_code == 200
    assert ears.heard == [b"bridge-voice"]
    assert [m["text"] for m in sent] == ["Got it. I'll remember that."]


VOICE_MODEL = Path(__file__).resolve().parents[2] / "var" / "voices" / "en_GB-alba-medium.onnx"


@pytest.mark.skipif(
    importlib.util.find_spec("faster_whisper") is None
    or importlib.util.find_spec("piper_tts") is None
    or not VOICE_MODEL.is_file(),
    reason="voice extra or Piper voice not installed",
)
async def test_real_speech_round_trip() -> None:
    av: Any = importlib.import_module("av")

    wav = await PiperSynthesizer(str(VOICE_MODEL)).speak("Pick up Dan from football at five.")
    # Re-encode as Ogg/Opus, the format WhatsApp voice notes use.
    import io

    source: Any = av.open(io.BytesIO(wav))
    out = io.BytesIO()
    target: Any = av.open(out, mode="w", format="ogg")
    stream = target.add_stream("libopus", rate=48000)
    for frame in source.decode(audio=0):
        frame.pts = None
        for packet in stream.encode(frame):
            target.mux(packet)
    for packet in stream.encode(None):
        target.mux(packet)
    target.close()
    # Without the family's names the small model hears "Dan" as "down".
    text = await WhisperTranscriber(
        "base.en", str(VOICE_MODEL.parents[1] / "whisper"), 60
    ).transcribe(out.getvalue(), ["Dan", "Lila"])
    assert "football" in text.lower() and "dan" in text.lower(), text


async def test_the_family_chooses_the_voice_and_speed(
    world: World, voice: tuple[FakeTranscriber, FakeSynthesizer]
) -> None:
    _, mouth = voice
    async with world.client() as client:
        before = (await client.get("/api/v1/voice/settings", headers=world.bob.headers)).json()
        choice = {"voice": "en_GB-cori-high", "speed": 1.25}
        bob = await client.put("/api/v1/voice/settings", json=choice, headers=world.bob.headers)
        dan = await client.put("/api/v1/voice/settings", json=choice, headers=world.dan.headers)
        unknown = await client.put(
            "/api/v1/voice/settings",
            json={"voice": "../../etc/passwd", "speed": 1.0},
            headers=world.alice.headers,
        )
        too_fast = await client.put(
            "/api/v1/voice/settings",
            json={"voice": "en_GB-cori-high", "speed": 3},
            headers=world.alice.headers,
        )
        saved = await client.put("/api/v1/voice/settings", json=choice, headers=world.alice.headers)
        preview = await client.post(
            "/api/v1/voice/preview", json=choice, headers=world.alice.headers
        )
        child_preview = await client.post(
            "/api/v1/voice/preview", json=choice, headers=world.dan.headers
        )
        # Bob's spoken reply now uses the family's choice.
        reply = await client.post(
            "/api/v1/chat", json={"content": "Hello"}, headers=world.bob.headers
        )
        await client.post(
            "/api/v1/speech",
            json={"message_id": reply.json()["message"]["id"]},
            headers=world.bob.headers,
        )
        frank = (await client.get("/api/v1/voice/settings", headers=world.frank.headers)).json()
        audit = (await client.get("/api/v1/audit", headers=world.alice.headers)).json()
    assert before["voice"] == "en_GB-alba-medium" and before["speed"] == 1.0
    assert before["can_change"] is False
    assert [v["id"] for v in before["voices"]] == ["en_GB-alba-medium", "en_GB-cori-high"]
    assert bob.status_code == dan.status_code == child_preview.status_code == 403
    assert unknown.status_code == 422
    assert too_fast.status_code == 422
    assert saved.status_code == 200 and saved.json()["voice"] == "en_GB-cori-high"
    assert preview.status_code == 200 and preview.headers["content-type"] == "audio/wav"
    assert mouth.how[-1] == ("en_GB-cori-high", 1.25)
    assert frank["voice"] == "en_GB-alba-medium"  # another family keeps its own setting
    assert any(e["event_type"] == "voice.settings_changed" for e in audit)
