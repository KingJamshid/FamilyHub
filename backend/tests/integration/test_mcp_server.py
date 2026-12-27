"""Jarvis as an MCP server, with personal access tokens (BUILD_SPEC §72.4, Phase 5).

A token acts as exactly one person in one family: the same permissions and data as the
web app, and only tools that never need a confirmation. Revoked or wrong tokens get 401.
"""

from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from app.mcp_server import exposed
from app.models.services import AIServices, default_tools
from tests.integration.world import Actor, World

MCP_HEADERS = {"Accept": "application/json, text/event-stream"}


@pytest.fixture
def real_tools(fake_ai: AIServices) -> Iterator[None]:
    saved = fake_ai.tools
    fake_ai.tools = default_tools()
    yield
    fake_ai.tools = saved


async def _token(client: httpx.AsyncClient, actor: Actor, name: str = "Claude Desktop") -> str:
    response = await client.post(
        "/api/v1/access-tokens", json={"name": name}, headers=actor.headers
    )
    assert response.status_code == 201, response.text
    return response.json()["token"]


async def _rpc(
    client: httpx.AsyncClient, token: str, method: str, params: dict[str, Any] | None = None
) -> httpx.Response:
    return await client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
        headers={**MCP_HEADERS, "Authorization": f"Bearer {token}"},
    )


async def _tools(client: httpx.AsyncClient, token: str) -> list[str]:
    response = await _rpc(client, token, "tools/list")
    assert response.status_code == 200, response.text
    return [t["name"] for t in response.json()["result"]["tools"]]


async def test_token_is_shown_once_and_lists_only_safe_tools(
    world: World, real_tools: None
) -> None:
    async with world.client() as client:
        token = await _token(client, world.alice)
        listed = (await client.get("/api/v1/access-tokens", headers=world.alice.headers)).json()
        bobs = (await client.get("/api/v1/access-tokens", headers=world.bob.headers)).json()
        names = await _tools(client, token)
    assert token.startswith("jv_")
    assert [t["name"] for t in listed] == ["Laptop", "Claude Desktop"]  # Laptop: the test world
    assert "token" not in listed[1] and token.endswith(listed[1]["hint"])
    assert bobs == []  # tokens are personal
    assert "reminders_list" in names and "web_fetch" in names
    assert not any(n.startswith("mcp_") for n in names)


async def test_calls_act_as_the_token_owner(world: World, real_tools: None) -> None:
    async with world.client() as client:
        token = await _token(client, world.bob)
        mine = await _rpc(client, token, "tools/call", {"name": "reminders_list", "arguments": {}})
        refused = await _rpc(
            client,
            token,
            "tools/call",
            {"name": "email_send", "arguments": {"to": ["x@example.com"], "subject": "s"}},
        )
        executions = (await client.get("/api/v1/audit", headers=world.alice.headers)).json()
    result = mine.json()["result"]
    assert result["isError"] is False
    # Alice's own reminder in the test world isn't Bob's to see.
    assert world.reminder_id is not None and str(world.reminder_id) not in str(result)
    assert refused.json()["result"]["isError"] is True
    assert "isn't available" in refused.json()["result"]["content"][0]["text"]
    assert any(e["event_type"] == "access_token.created" for e in executions)


async def test_bad_missing_and_revoked_tokens_are_refused(world: World, real_tools: None) -> None:
    async with world.client() as client:
        token = await _token(client, world.alice)
        session_token = await _rpc(client, world.alice.token, "tools/list")  # not a PAT
        nothing = await client.post("/mcp", json={}, headers=MCP_HEADERS)
        wrong = await _rpc(client, token[:-4] + "AAAA", "tools/list")
        forged = await _rpc(
            client, f"jv_{world.bob.user_id.hex}_" + token.split("_", 2)[2], "tools/list"
        )
        *_, row = (await client.get("/api/v1/access-tokens", headers=world.alice.headers)).json()
        other = await client.delete(f"/api/v1/access-tokens/{row['id']}", headers=world.bob.headers)
        before = await _rpc(client, token, "tools/list")
        revoked = await client.delete(
            f"/api/v1/access-tokens/{row['id']}", headers=world.alice.headers
        )
        after = await _rpc(client, token, "tools/list")
    assert session_token.status_code == nothing.status_code == 401
    assert wrong.status_code == forged.status_code == 401  # a changed secret, or another owner
    assert other.status_code == 404  # can't revoke (or see) someone else's token
    assert before.status_code == 200
    assert revoked.status_code == 204
    assert after.status_code == 401


async def test_children_cannot_create_tokens(world: World) -> None:
    async with world.client() as client:
        response = await client.post(
            "/api/v1/access-tokens", json={"name": "x"}, headers=world.dan.headers
        )
    assert response.status_code == 403


def test_only_tools_without_confirmation_are_exposed() -> None:
    tools = default_tools().all()
    offered = {t.name for t in tools if exposed(t)}
    assert {"reminders.list", "calendar.list", "email.search", "web.fetch"} <= offered
    # Sending email, changing or deleting events: the person must press Confirm in Jarvis.
    assert {"email.send", "calendar.update", "calendar.delete"}.isdisjoint(offered)
    assert all(not t.requires_confirmation for t in tools if t.name in offered)
