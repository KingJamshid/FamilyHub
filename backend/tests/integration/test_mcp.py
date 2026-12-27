"""MCP servers and tools (ADR 0006), against a real MCP server over stdio
(tests/fixtures/mcp_notes_server.py) and, for remote servers, a fake client."""

import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config.settings import Settings
from app.integrations import mcp
from app.models.base import ToolCall
from app.models.fake import FakeLLM
from app.models.services import AIServices, default_tools
from tests.integration.test_tools import script
from tests.integration.world import Actor, World

SERVER = Path(__file__).resolve().parents[1] / "fixtures" / "mcp_notes_server.py"


@pytest.fixture
def platform(
    settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_ai: AIServices,
    fake_llm: FakeLLM,
) -> Iterator[None]:
    config = tmp_path / "mcp.json"
    config.write_text(
        json.dumps(
            [
                {
                    "key": "notes",
                    "name": "Family notes",
                    "command": sys.executable,
                    "args": [str(SERVER)],
                }
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(settings, "mcp_servers_file", str(config))
    saved = fake_ai.tools
    fake_ai.tools = default_tools()
    yield
    fake_ai.tools = saved
    fake_llm.tool_script = None


async def _add_notes(client: httpx.AsyncClient, actor: Actor) -> dict[str, Any]:
    response = await client.post(
        "/api/v1/mcp/servers/platform", json={"key": "notes"}, headers=actor.headers
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _switch(
    client: httpx.AsyncClient, actor: Actor, server: dict[str, Any], tool: str, *, read_only: bool
) -> None:
    tool_id = next(t["id"] for t in server["tools"] if t["name"] == tool)
    response = await client.put(
        f"/api/v1/mcp/servers/{server['id']}/tools/{tool_id}",
        json={"enabled": True, "read_only": read_only},
        headers=actor.headers,
    )
    assert response.status_code == 200, response.text


async def _chat(client: httpx.AsyncClient, actor: Actor, content: str) -> dict[str, Any]:
    response = await client.post("/api/v1/chat", json={"content": content}, headers=actor.headers)
    assert response.status_code == 200, response.text
    return response.json()


def _tool_output(llm: FakeLLM) -> str:
    return "\n".join(m.content for m in llm.prompts[-1] if m.role == "tool")


@pytest.mark.usefixtures("platform")
async def test_tools_start_switched_off(world: World, fake_llm: FakeLLM) -> None:
    async with world.client() as client:
        offered = (await client.get("/api/v1/mcp/platform", headers=world.alice.headers)).json()
        server = await _add_notes(client, world.alice)
        await _chat(client, world.alice, "hello")
    assert offered == [{"key": "notes", "name": "Family notes"}]
    assert server["status"] == "active", server
    assert {(t["name"], t["enabled"]) for t in server["tools"]} == {
        ("search_notes", False),
        ("delete_note", False),
    }
    assert not any(name.startswith("mcp_") for name in fake_llm.tools_offered[-1])


@pytest.mark.usefixtures("platform")
async def test_read_only_tools_run_and_others_need_confirmation(
    world: World, fake_llm: FakeLLM
) -> None:
    async with world.client() as client:
        server = await _add_notes(client, world.alice)
        await _switch(client, world.alice, server, "search_notes", read_only=True)
        await _switch(client, world.alice, server, "delete_note", read_only=False)

        fake_llm.tool_script = script([ToolCall("mcp_notes_search_notes", {"query": "wifi"})])
        await _chat(client, world.bob, "What's the wifi password?")  # bob: an adult, not an admin
        searched = _tool_output(fake_llm)

        fake_llm.tool_script = script([ToolCall("mcp_notes_search_notes", {"query": 42})])
        await _chat(client, world.bob, "Search for 42")
        invalid = _tool_output(fake_llm)

        fake_llm.tool_script = script([ToolCall("mcp_notes_delete_note", {"title": "bins"})])
        asked = await _chat(client, world.alice, "Delete the bins note")
        pending = (
            await client.get(
                "/api/v1/confirmations",
                params={"conversation_id": asked["conversation_id"]},
                headers=world.alice.headers,
            )
        ).json()
        done = await client.post(
            f"/api/v1/confirmations/{pending[0]['id']}",
            json={"confirm": True},
            headers=world.alice.headers,
        )
    assert '<untrusted_content source="tool: mcp.notes.search_notes">' in searched
    assert "guest wifi password is on the fridge" in searched
    assert "Invalid arguments" in invalid
    assert asked["message"]["content"].endswith("Please confirm or cancel below.")
    assert pending[0]["summary"].startswith('Use Family notes: delete_note {"title": "bins"}')
    assert done.json()["status"] == "success", done.text


@pytest.mark.usefixtures("platform")
async def test_children_and_other_families_get_nothing(world: World, fake_llm: FakeLLM) -> None:
    async with world.client() as client:
        server = await _add_notes(client, world.alice)
        await _switch(client, world.alice, server, "search_notes", read_only=True)
        await _chat(client, world.dan, "hi")
        dan_tools = fake_llm.tools_offered[-1]
        await _chat(client, world.frank, "hi")
        frank_tools = fake_llm.tools_offered[-1]
        dan_manage = await client.post(
            "/api/v1/mcp/servers/platform", json={"key": "notes"}, headers=world.dan.headers
        )
        bob_manage = await client.put(
            f"/api/v1/mcp/servers/{server['id']}/tools/{server['tools'][0]['id']}",
            json={"enabled": False},
            headers=world.bob.headers,
        )
        dan_list = (await client.get("/api/v1/mcp/servers", headers=world.dan.headers)).json()
        # A forged call from frank (another family) is refused, not run.
        fake_llm.tool_script = script([ToolCall("mcp_notes_search_notes", {"query": "wifi"})])
        await _chat(client, world.frank, "wifi?")
        forged = _tool_output(fake_llm)
    assert not any(t.startswith("mcp_") for t in dan_tools + frank_tools)
    assert dan_manage.status_code == bob_manage.status_code == 403
    assert dan_list == []
    assert "There is no tool called mcp_notes_search_notes" in forged


@pytest.mark.usefixtures("platform")
async def test_remote_servers_are_checked_and_tokens_encrypted(
    world: World, owner_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FakeRemote:
        def __init__(self) -> None:
            self.targets: list[mcp.Target] = []

        async def list_tools(self, target: mcp.Target) -> list[mcp.ToolInfo]:
            self.targets.append(target)
            return [mcp.ToolInfo("lookup", "Look something up", {"type": "object"}, True)]

        async def call_tool(
            self, target: mcp.Target, name: str, arguments: dict[str, Any]
        ) -> tuple[bool, str]:
            return True, "ok"

    fake = FakeRemote()
    monkeypatch.setattr(mcp, "client", fake)

    async def public(_url: str) -> None:
        return None

    async with world.client() as client:
        plain_http = await client.post(
            "/api/v1/mcp/servers",
            json={"name": "X", "url": "http://mcp.example.org/mcp"},
            headers=world.alice.headers,
        )
        private = await client.post(
            "/api/v1/mcp/servers",
            json={"name": "X", "url": "https://127.0.0.1/mcp"},
            headers=world.alice.headers,
        )
        monkeypatch.setattr(mcp, "check_url", public)
        added = await client.post(
            "/api/v1/mcp/servers",
            json={
                "name": "Club tools",
                "url": "https://mcp.example.org/mcp",
                "token": "tok-secret-123",
            },
            headers=world.alice.headers,
        )
        unknown = await client.post(
            "/api/v1/mcp/servers/platform", json={"key": "nope"}, headers=world.alice.headers
        )
    assert plain_http.status_code == private.status_code == 502
    assert added.status_code == 201, added.text
    assert "tok-secret" not in added.text
    assert [t["name"] for t in added.json()["tools"]] == ["lookup"]
    assert fake.targets[-1].headers == {"Authorization": "Bearer tok-secret-123"}
    assert unknown.status_code == 404
    async with owner_engine.begin() as conn:
        await conn.execute(text("ALTER TABLE mcp_servers NO FORCE ROW LEVEL SECURITY"))
        ciphertext = (
            await conn.execute(
                text("SELECT secret_ciphertext FROM mcp_servers WHERE display_name = 'Club tools'")
            )
        ).scalar_one()
        await conn.execute(text("ALTER TABLE mcp_servers FORCE ROW LEVEL SECURITY"))
    assert b"tok-secret" not in bytes(ciphertext)


def test_operator_config_is_validated(
    tmp_path: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = tmp_path / "mcp.json"
    config.write_text(
        json.dumps(
            [
                {"key": "ok", "name": "Fine", "url": "https://example.com/mcp"},
                {"key": "bad key", "name": "Spaces", "url": "https://example.com"},
                {"key": "both", "name": "Both", "url": "https://x", "command": "x"},
                {"key": "neither", "name": "Neither"},
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(settings, "mcp_servers_file", str(config))
    assert list(mcp.platform_servers(settings)) == ["ok"]
