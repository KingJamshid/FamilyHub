"""Google sign-in and Google Calendar, against a simulated Google that checks PKCE and
records calendar changes."""

import base64
import hashlib
import json
from collections.abc import Iterator, Sequence
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.integrations import google
from app.models.base import ChatMessage, ToolCall, ToolSpec
from app.models.fake import FakeLLM
from app.models.services import AIServices, default_tools
from tests.integration.world import Actor, World, remove_family_calendar

PRIMARY = "alice@gmail.com"
FAMILY = "family123@group.calendar.google.com"


class FakeGoogle:
    def __init__(self) -> None:
        self.challenges: list[str] = []
        self.created: list[tuple[str, dict[str, Any]]] = []
        self.deleted: list[tuple[str, str]] = []
        self.access_token = "g-at-1"

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        if url.host == "oauth2.googleapis.com":
            form = parse_qs(request.content.decode())
            if form["grant_type"][0] == "authorization_code":
                verifier = form["code_verifier"][0]
                challenge = (
                    base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
                    .rstrip(b"=")
                    .decode()
                )
                if form["code"][0] != "good-code" or challenge not in self.challenges:
                    return httpx.Response(400, json={"error": "invalid_grant"})
                return httpx.Response(
                    200,
                    json={"access_token": "g-at-1", "refresh_token": "g-rt-1", "expires_in": 3600},
                )
            return httpx.Response(400, json={"error": "invalid_grant"})
        if request.headers.get("authorization") != f"Bearer {self.access_token}":
            return httpx.Response(401)
        if url.host == "openidconnect.googleapis.com":
            return httpx.Response(200, json={"email": PRIMARY})
        path = unquote(url.path.removeprefix("/calendar/v3"))
        if path == "/users/me/calendarList":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {"id": FAMILY, "summary": "Family"},
                        {"id": PRIMARY, "summary": PRIMARY, "primary": True},
                    ]
                },
            )
        if path == f"/calendars/{PRIMARY}/events" and request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "evt1",
                            "summary": "Swim gala",
                            "location": "Leisure centre",
                            "start": {"dateTime": "2026-12-30T10:00:00+00:00"},
                            "end": {"dateTime": "2026-12-30T12:00:00+00:00"},
                        }
                    ]
                },
            )
        if path == f"/calendars/{FAMILY}/events" and request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "items": [
                        {
                            "id": "evt2",
                            "summary": "Grandma visits",
                            "start": {"date": "2026-12-31"},
                            "end": {"date": "2027-01-01"},
                        }
                    ]
                },
            )
        if path.endswith("/events") and request.method == "POST":
            calendar_id = path.split("/")[2]
            self.created.append((calendar_id, json.loads(request.content)))
            return httpx.Response(200, json={"id": "new1"})
        if request.method == "DELETE":
            parts = path.split("/")
            self.deleted.append((parts[2], parts[4]))
            return httpx.Response(204)
        return httpx.Response(404)


@pytest.fixture
def fake_google(
    monkeypatch: pytest.MonkeyPatch, fake_ai: AIServices, fake_llm: FakeLLM
) -> Iterator[FakeGoogle]:
    fake = FakeGoogle()
    monkeypatch.setattr(google, "transport_override", httpx.MockTransport(fake.handler))
    saved = fake_ai.tools
    fake_ai.tools = default_tools()
    yield fake
    fake_ai.tools = saved
    fake_llm.tool_script = None


def _query(response: httpx.Response) -> dict[str, list[str]]:
    url: str = response.json()["authorize_url"]
    return parse_qs(urlparse(url).query)


async def _connect(
    client: httpx.AsyncClient, world: World, actor: Actor, fake: FakeGoogle
) -> httpx.Response:
    await remove_family_calendar(client, world)
    start = await client.get("/api/v1/integrations/google/start", headers=actor.headers)
    assert start.status_code == 200, start.text
    query = _query(start)
    fake.challenges.append(query["code_challenge"][0])
    return await client.get(
        "/api/v1/integrations/google/callback",
        params={"code": "good-code", "state": query["state"][0]},
    )


def _calls(*rounds: list[ToolCall]) -> Any:
    queue = list(rounds)

    def script(_m: Sequence[ChatMessage], _t: Sequence[ToolSpec]) -> list[ToolCall] | None:
        return queue.pop(0) if queue else None

    return script


async def _chat(client: httpx.AsyncClient, actor: Actor, content: str) -> dict[str, Any]:
    response = await client.post("/api/v1/chat", json={"content": content}, headers=actor.headers)
    assert response.status_code == 200, response.text
    return response.json()


def _tool_output(llm: FakeLLM) -> str:
    return "\n".join(m.content for m in llm.prompts[-1] if m.role == "tool")


async def test_sign_in_with_pkce_and_tokens_encrypted(
    world: World, fake_google: FakeGoogle, owner_engine: AsyncEngine
) -> None:
    async with world.client() as client:
        start = await client.get("/api/v1/integrations/google/start", headers=world.alice.headers)
        query = _query(start)
        child = await client.get("/api/v1/integrations/google/start", headers=world.dan.headers)
        done = await _connect(client, world, world.alice, fake_google)
        listed = (await client.get("/api/v1/integrations", headers=world.alice.headers)).json()
    assert (query["access_type"], query["code_challenge_method"]) == (["offline"], ["S256"])
    assert "https://www.googleapis.com/auth/calendar.events" in query["scope"][0]
    assert child.status_code == 403
    assert done.headers["location"].endswith("/integrations?google=connected")
    assert "Google (alice@gmail.com)" in [c["display_name"] for c in listed]
    async with owner_engine.begin() as conn:
        await conn.execute(text("ALTER TABLE integration_connections NO FORCE ROW LEVEL SECURITY"))
        ciphertext = (
            await conn.execute(
                text("SELECT secret_ciphertext FROM integration_connections WHERE kind = 'google'")
            )
        ).scalar_one()
        await conn.execute(text("ALTER TABLE integration_connections FORCE ROW LEVEL SECURITY"))
    assert b"g-rt-1" not in bytes(ciphertext)


async def test_states_cannot_be_forged_or_swapped_between_providers(
    world: World, fake_google: FakeGoogle
) -> None:
    async with world.client() as client:
        ms_state = _query(
            await client.get("/api/v1/integrations/microsoft/start", headers=world.alice.headers)
        )["state"][0]
        swapped = await client.get(
            "/api/v1/integrations/google/callback", params={"code": "good-code", "state": ms_state}
        )
        forged = await client.get(
            "/api/v1/integrations/google/callback", params={"code": "good-code", "state": "nope"}
        )
    assert swapped.headers["location"].endswith("google=cancelled")
    assert forged.headers["location"].endswith("google=cancelled")


async def test_google_calendar_list_create_and_delete(
    world: World, fake_google: FakeGoogle, fake_llm: FakeLLM
) -> None:
    async with world.client() as client:
        await _connect(client, world, world.alice, fake_google)
        fake_llm.tool_script = _calls(
            [ToolCall("calendar_list", {"start_date": "2026-12-28", "days": 7})]
        )
        await _chat(client, world.alice, "What's on?")
        listing = _tool_output(fake_llm)

        fake_llm.tool_script = _calls(
            [
                ToolCall(
                    "calendar_create",
                    {"title": "Party", "start": "2027-01-02T15:00", "calendar": "Family"},
                )
            ]
        )
        asked = await _chat(client, world.alice, "Add the party to the family calendar")
        [to_add] = (
            await client.get(
                "/api/v1/confirmations",
                params={"conversation_id": asked["conversation_id"]},
                headers=world.alice.headers,
            )
        ).json()
        added = await client.post(
            f"/api/v1/confirmations/{to_add['id']}",
            json={"confirm": True},
            headers=world.alice.headers,
        )
        assert added.json()["status"] == "success", added.text

        # A calendar that isn't hers is refused before Google is asked.
        fake_llm.tool_script = _calls(
            [
                ToolCall(
                    "calendar_delete",
                    {"event_id": "google:someone-else@gmail.com:evt9", "title": "x"},
                )
            ]
        )
        forged = await _chat(client, world.alice, "delete")
        [pending] = (
            await client.get(
                "/api/v1/confirmations",
                params={"conversation_id": forged["conversation_id"]},
                headers=world.alice.headers,
            )
        ).json()
        refused = await client.post(
            f"/api/v1/confirmations/{pending['id']}",
            json={"confirm": True},
            headers=world.alice.headers,
        )

        fake_llm.tool_script = _calls(
            [
                ToolCall(
                    "calendar_delete", {"event_id": f"google:{PRIMARY}:evt1", "title": "Swim gala"}
                )
            ]
        )
        asked = await _chat(client, world.alice, "delete the gala")
        [pending] = (
            await client.get(
                "/api/v1/confirmations",
                params={"conversation_id": asked["conversation_id"]},
                headers=world.alice.headers,
            )
        ).json()
        await client.post(
            f"/api/v1/confirmations/{pending['id']}",
            json={"confirm": True},
            headers=world.alice.headers,
        )
    gala = f"Wed 30 Dec 2026 10:00-12:00: Swim gala @ Leisure centre [{PRIMARY}]"
    assert f"{gala} (id: google:{PRIMARY}:evt1)" in listing
    assert "Thu 31 Dec 2026 (all day): Grandma visits [Family]" in listing
    [(calendar_id, body)] = fake_google.created
    assert calendar_id == FAMILY
    assert body["summary"] == "Party"
    assert body["start"]["timeZone"]
    assert "isn't in one of your calendars" in refused.json()["message"]
    assert fake_google.deleted == [(PRIMARY, "evt1")]
