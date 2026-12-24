"""Streaming chat WebSocket: authentication, origin checks, event stream, re-validation."""

import asyncio
import time
import uuid
from collections.abc import AsyncIterator, Callable
from typing import Any, cast

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.config.settings import Settings
from app.main import create_app
from app.models.base import StreamChunk
from app.models.fake import FakeLLM
from app.models.services import AIServices
from tests.integration.conftest import owner_count
from tests.integration.world import World

ORIGIN = {"origin": "http://localhost:5173"}


def _client(settings: Settings, fake_ai: AIServices) -> TestClient:
    # A separate app instance: TestClient runs it on its own event loop in a thread.
    return TestClient(create_app(settings, run_startup_checks=False, ai=fake_ai))


def _collect(ws: Any) -> list[dict[str, Any]]:
    """Read events until the turn finishes (done) or is refused (error)."""
    events: list[dict[str, Any]] = []
    while not events or events[-1]["type"] not in ("done", "error"):
        events.append(ws.receive_json())
    return events


async def test_streams_a_reply(world: World, settings: Settings, fake_ai: AIServices) -> None:
    def run() -> list[dict[str, Any]]:
        with (
            _client(settings, fake_ai) as client,
            client.websocket_connect("/api/v1/chat/ws", headers=ORIGIN) as ws,
        ):
            ws.send_json({"type": "auth", "token": world.bob.token})
            assert ws.receive_json() == {"type": "ready"}
            ws.send_json({"type": "user_message", "content": "When is our holiday?"})
            return _collect(ws)

    events = await asyncio.to_thread(run)
    kinds = [e["type"] for e in events]
    assert kinds[0] == "conversation"
    assert "context" in kinds
    assert "token" in kinds
    assert kinds[-1] == "done"
    reply = "".join(e["content"] for e in events if e["type"] == "token")
    assert "18-25 July" in reply
    context = next(e for e in events if e["type"] == "context")
    assert context["model"] == "fake/fake-chat"


async def test_requires_authentication(settings: Settings, fake_ai: AIServices) -> None:
    def run() -> dict[str, Any]:
        with (
            _client(settings, fake_ai) as client,
            client.websocket_connect("/api/v1/chat/ws", headers=ORIGIN) as ws,
        ):
            ws.send_json({"type": "auth", "token": "not-a-real-token"})
            return ws.receive_json()

    event = await asyncio.to_thread(run)
    assert event["code"] == "UNAUTHENTICATED"


async def test_rejects_other_websites(
    world: World, settings: Settings, fake_ai: AIServices
) -> None:
    def run() -> None:
        with (
            _client(settings, fake_ai) as client,
            client.websocket_connect(
                "/api/v1/chat/ws", headers={"origin": "https://evil.example"}
            ) as ws,
        ):
            ws.send_json({"type": "auth", "token": world.bob.token})
            ws.receive_json()

    with pytest.raises(WebSocketDisconnect):
        await asyncio.to_thread(run)


async def test_membership_is_rechecked_for_every_message(
    world: World, settings: Settings, fake_ai: AIServices
) -> None:
    def run() -> tuple[list[dict[str, Any]], dict[str, Any]]:
        with (
            _client(settings, fake_ai) as client,
            client.websocket_connect("/api/v1/chat/ws", headers=ORIGIN) as ws,
        ):
            ws.send_json({"type": "auth", "token": world.bob.token})
            ws.receive_json()
            ws.send_json({"type": "user_message", "content": "Hello"})
            first = _collect(ws)
            # TestClient's request methods are untyped in this Starlette version.
            delete = cast(Callable[..., httpx.Response], client.delete)  # pyright: ignore[reportUnknownMemberType]
            removed = delete(
                f"/api/v1/tenants/current/members/{world.bob.membership_id}",
                headers=world.alice.headers,
            )
            assert removed.status_code == 204
            ws.send_json({"type": "user_message", "content": "Hello again"})
            return first, ws.receive_json()

    first, after = await asyncio.to_thread(run)
    assert first[-1]["type"] == "done"
    assert after["code"] == "UNAUTHENTICATED"


async def test_cannot_continue_someone_elses_conversation(
    world: World, settings: Settings, fake_ai: AIServices
) -> None:
    def run() -> list[dict[str, Any]]:
        with (
            _client(settings, fake_ai) as client,
            client.websocket_connect("/api/v1/chat/ws", headers=ORIGIN) as ws,
        ):
            ws.send_json({"type": "auth", "token": world.bob.token})
            ws.receive_json()
            ws.send_json(
                {
                    "type": "user_message",
                    "content": "Hi",
                    "conversation_id": str(world.conversation_id),
                }
            )
            return [ws.receive_json()]

    [event] = await asyncio.to_thread(run)
    assert event == {
        "type": "error",
        "code": "NOT_FOUND",
        "message": "The requested resource was not found.",
    }


async def test_reply_is_saved_even_if_the_browser_leaves_mid_stream(
    world: World,
    settings: Settings,
    fake_ai: AIServices,
    fake_llm: FakeLLM,
    owner_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def slow_stream(*_args: object, **_kwargs: object) -> AsyncIterator[StreamChunk]:
        for word in ("one", "two", "three", "four", "five"):
            await asyncio.sleep(0.3)
            yield StreamChunk(text=word + " ")
        yield StreamChunk(done=True)

    monkeypatch.setattr(fake_llm, "stream", slow_stream)

    def run() -> str:
        with _client(settings, fake_ai) as client:
            with client.websocket_connect("/api/v1/chat/ws", headers=ORIGIN) as ws:
                ws.send_json({"type": "auth", "token": world.bob.token})
                ws.receive_json()
                ws.send_json({"type": "user_message", "content": "Tell me a long story"})
                conversation = ws.receive_json()
                while ws.receive_json()["type"] != "token":
                    pass
            # Socket closed mid-reply; give the server a moment to wind the turn down.
            time.sleep(2.5)
            return str(conversation["conversation_id"])

    conversation_id = await asyncio.to_thread(run)
    streaming = await owner_count(
        owner_engine,
        "conversation_messages",
        "conversation_id = :c AND status = 'streaming'",
        c=uuid.UUID(conversation_id),
    )
    assert streaming == 0
