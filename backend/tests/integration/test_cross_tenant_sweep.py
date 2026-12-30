"""Automated cross-tenant sweep over every API route.

Frank (owner of Family B, holding every permission in his own tenant) calls every
`/api/v1` route using Family A's identifiers. Every call must fail as NOT_FOUND, every
list he can call must contain no Family A identifiers or names, and Family A's data must
be unchanged afterwards.

The sweep enumerates routes from the live app. A new route whose path parameter isn't
mapped below, or a new parameterless route not classified, fails this test, so new
endpoints cannot skip isolation testing.
"""

import json
import uuid
from typing import Any

import httpx

from tests.integration.world import Actor, World

# Routes that legitimately act only on the caller's own identity (no foreign IDs possible).
SELF_SCOPED = {
    ("POST", "/api/v1/auth/register"),
    ("POST", "/api/v1/auth/login"),
    ("POST", "/api/v1/auth/refresh"),
    ("POST", "/api/v1/auth/logout"),
    ("POST", "/api/v1/tenants"),
    ("PATCH", "/api/v1/tenants/current"),
    # Token/code-based: the token is the credential; covered by dedicated tests.
    ("POST", "/api/v1/invitations/preview"),
    ("POST", "/api/v1/invitations/accept"),
    ("POST", "/api/v1/auth/pair"),
    # Creates a child inside the caller's own tenant; carries no identifiers.
    ("POST", "/api/v1/children"),
    ("POST", "/api/v1/task-lists/defaults"),
    # Create knowledge in the caller's own tenant; carry no foreign identifiers.
    ("POST", "/api/v1/memories"),
    ("POST", "/api/v1/facts"),
    ("POST", "/api/v1/integrations/ical"),
    ("POST", "/api/v1/integrations/caldav"),  # the caller's own account; no foreign ids
    ("POST", "/api/v1/integrations/imap"),
    ("GET", "/api/v1/integrations/google/start"),  # a sign-in URL for the caller
    ("GET", "/api/v1/integrations/microsoft/start"),  # returns a sign-in URL for the caller
    # Phone links, browser subscriptions and test messages belong to the caller's own user.
    ("POST", "/api/v1/channels/whatsapp/link"),
    ("POST", "/api/v1/push/subscriptions"),
    ("POST", "/api/v1/notifications/test"),
    # Add an MCP server to the caller's own tenant (URL or operator key; no foreign ids).
    ("POST", "/api/v1/mcp/servers"),
    ("POST", "/api/v1/mcp/servers/platform"),
    ("PUT", "/api/v1/ai/settings"),  # the caller's own tenant
    ("PUT", "/api/v1/ai/key"),  # the caller's own tenant
    ("DELETE", "/api/v1/ai/key"),  # the caller's own tenant
    ("PUT", "/api/v1/voice/settings"),  # the caller's own tenant
    ("POST", "/api/v1/voice/preview"),  # a fixed sample, no stored data
    ("PUT", "/api/v1/calendar/default"),  # key must be one of the family's own calendars
    # The account id must be one of the caller's family's own connections (checked against
    # them; another family's id is refused like an unknown one).
    ("PUT", "/api/v1/integrations/family"),
    ("PUT", "/api/v1/inbox/profile"),  # names and descriptions only, no ids
    ("PUT", "/api/v1/inbox/links"),  # website names only, no ids
    ("POST", "/api/v1/plan/week/share"),  # a week (a date), the caller's own family
    # The caller's own family's file share (a path, no ids; one family per folder).
    ("PUT", "/api/v1/files/share"),
    ("POST", "/api/v1/files/share/sync"),
    ("DELETE", "/api/v1/files/share"),
    # {provider} is "microsoft" or "google", not an id: the caller's own family's app.
    ("PUT", "/api/v1/integrations/apps/{provider}"),
    ("DELETE", "/api/v1/integrations/apps/{provider}"),
    # The caller's own family's WhatsApp number.
    ("PUT", "/api/v1/whatsapp/setup"),
    ("DELETE", "/api/v1/whatsapp/setup"),
    ("POST", "/api/v1/whatsapp/setup/relink"),
    # No session: each family's bridge signs its requests with that family's secret
    # (test_whatsapp.py checks another family's secret is refused).
    ("POST", "/api/v1/webhooks/whatsapp-bridge/{bridge_id}"),
    ("POST", "/api/v1/access-tokens"),  # for the caller's own membership
    ("PUT", "/api/v1/briefing"),  # the caller's own daily briefing
    ("PUT", "/api/v1/auth/me/appearance"),  # the caller's own light/dark choice
    ("PUT", "/api/v1/auth/me/timezone"),  # the caller's own time zone
    ("PUT", "/api/v1/tenants/current/timezone"),  # the caller's own family (and its members)
    # A screen signing in: the code and its secret are the credential (test_screens.py).
    ("POST", "/api/v1/screens/pairings"),
    ("POST", "/api/v1/screens/pairings/claim"),
}
# Parameterless reads swept for leaked identifiers.
LIST_ROUTES = {
    ("GET", "/api/v1/auth/me"),
    ("GET", "/api/v1/tenants"),
    ("GET", "/api/v1/tenants/current"),
    ("GET", "/api/v1/tenants/current/members"),
    ("GET", "/api/v1/roles"),
    ("GET", "/api/v1/permissions"),
    ("GET", "/api/v1/guardians"),
    ("GET", "/api/v1/vaults"),
    ("GET", "/api/v1/audit"),
    ("GET", "/api/v1/invitations"),
    ("GET", "/api/v1/tenants/current/me"),
    ("GET", "/api/v1/task-lists"),
    ("GET", "/api/v1/tasks"),
    ("GET", "/api/v1/approvals"),
    ("GET", "/api/v1/conversations"),
    ("GET", "/api/v1/memories"),
    ("GET", "/api/v1/facts"),
    ("GET", "/api/v1/integrations"),
    ("GET", "/api/v1/integrations/available"),
    ("GET", "/api/v1/confirmations"),
    ("GET", "/api/v1/calendar/events"),
    ("GET", "/api/v1/messaging/config"),
    ("GET", "/api/v1/channels"),
    ("GET", "/api/v1/reminders"),
    ("GET", "/api/v1/briefing"),
    ("GET", "/api/v1/mcp/servers"),
    ("GET", "/api/v1/mcp/platform"),
    ("GET", "/api/v1/voice/config"),
    ("GET", "/api/v1/ai/settings"),
    ("GET", "/api/v1/access-tokens"),
    ("GET", "/api/v1/voice/settings"),
    ("GET", "/api/v1/calendar/writable"),
    ("GET", "/api/v1/inbox/sources"),
    ("GET", "/api/v1/inbox/profile"),
    ("GET", "/api/v1/inbox/links"),
    ("GET", "/api/v1/plan/week"),
    ("GET", "/api/v1/files/share"),
    ("GET", "/api/v1/documents/cards"),
    ("GET", "/api/v1/plan/week.png"),
    ("GET", "/api/v1/integrations/family"),
    ("GET", "/api/v1/inbox/items"),
    ("GET", "/api/v1/integrations/apps"),
    ("GET", "/api/v1/whatsapp/setup"),
    ("GET", "/api/v1/screens"),
    ("GET", "/api/v1/board"),
}
# Parameterless writes whose body carries foreign identifiers.
BODY_ROUTES = {
    ("POST", "/api/v1/auth/switch-tenant"),
    ("POST", "/api/v1/guardians"),
    ("POST", "/api/v1/roles"),
    ("POST", "/api/v1/invitations"),
    ("POST", "/api/v1/tasks"),
    ("POST", "/api/v1/task-lists"),
    ("POST", "/api/v1/chat"),
    ("POST", "/api/v1/reminders"),
    ("POST", "/api/v1/speech"),
    ("POST", "/api/v1/chat/voice"),  # conversation_id form field: see test_voice.py
    ("POST", "/api/v1/screens"),  # a code another family's screen shows: test_screens.py
}


def _api_routes(world: World) -> list[tuple[str, str]]:
    # The OpenAPI schema lists every mounted route regardless of router nesting.
    paths: dict[str, dict[str, Any]] = world.app.openapi()["paths"]
    routes = [
        (method.upper(), path)
        for path, operations in paths.items()
        if path.startswith("/api/v1")
        for method in operations
    ]
    # Guard against the sweep silently testing nothing.
    assert len(routes) >= 20, routes
    return sorted(routes)


def _foreign_ids(world: World) -> dict[str, uuid.UUID]:
    """One Family A identifier for each path-parameter name used by the API."""
    assert world.dan.membership_id is not None
    assert world.pending_invitation_id is not None
    assert world.dan_device_session_id is not None
    assert world.approval_id is not None
    assert world.conversation_id is not None
    assert world.fact_id is not None
    assert world.confirmation_id is not None
    assert world.connection_id is not None
    assert world.channel_identity_id is not None
    assert world.push_subscription_id is not None
    assert world.reminder_id is not None
    assert world.mcp_server_id is not None
    assert world.mcp_tool_id is not None
    assert world.access_token_id is not None
    assert world.inbox_item_id is not None
    assert world.card_id is not None
    assert world.screen_id is not None
    return {
        # A child, so /children/{membership_id}/... routes are exercised meaningfully.
        "membership_id": world.dan.membership_id,
        "role_id": world.a.roles["adult_member"],
        "relationship_id": world.guardian_links[0],
        "vault_id": world.a.tenant_vault_id,
        "object_id": world.a.tenant_object_id,
        "invitation_id": world.pending_invitation_id,
        "session_id": world.dan_device_session_id,
        "list_id": world.lists["family"],
        "task_id": world.tasks["Tidy bedroom"],
        "approval_id": world.approval_id,
        "conversation_id": world.conversation_id,
        "memory_id": world.memories["family"],
        "fact_id": world.fact_id,
        "confirmation_id": world.confirmation_id,
        "connection_id": world.connection_id,
        "identity_id": world.channel_identity_id,
        "subscription_id": world.push_subscription_id,
        "reminder_id": world.reminder_id,
        "server_id": world.mcp_server_id,
        "tool_id": world.mcp_tool_id,
        "token_id": world.access_token_id,
        "item_id": world.inbox_item_id,
        "card_id": world.card_id,
        "screen_id": world.screen_id,
    }


def _body_for(method: str, path: str, world: World) -> dict[str, Any]:
    if path.endswith("/members/{membership_id}") and method == "PATCH":
        return {"json": {"role_id": str(world.b.roles["adult_member"])}}
    if path.endswith("/permissions") and method == "PUT":
        return {"json": {"permissions": []}}
    if path.endswith("/tools/{tool_id}"):
        return {"json": {"enabled": True, "read_only": True}}
    if path.startswith("/api/v1/confirmations/"):
        return {"json": {"confirm": True}}
    if path.startswith("/api/v1/conversations/") and method == "PATCH":
        return {"json": {"title": "hijacked"}}
    if path.startswith("/api/v1/memories/") and method == "PATCH":
        return {"json": {"content": "hijacked memory"}}
    if path.startswith("/api/v1/facts/") and method == "PATCH":
        return {"json": {"value": "hijacked"}}
    if path == "/api/v1/tasks/{task_id}" and method == "PATCH":
        return {"json": {"title": "hijacked"}}
    if path.endswith("/status"):
        return {"json": {"status": "completed"}}
    if path.endswith(("/review", "/decision")):
        return {"json": {"approve": True}}
    if path.endswith("/notes"):
        return {"json": {"note": "intruder"}}
    if path.endswith("/pin") and method == "PUT":
        return {"json": {"pin": "123456"}}
    if path.endswith("/objects") and method == "POST":
        return {"files": {"file": ("x.txt", b"intruder", "text/plain")}}
    if path == "/api/v1/documents/cards/{card_id}" and method == "PUT":
        return {"json": {"title": "hijacked", "confirm": True}}
    if path == "/api/v1/inbox/items/{item_id}/accept":
        return {"json": {"as": "task"}}
    if path == "/api/v1/inbox/sources/{connection_id}" and method == "PUT":
        return {"json": {"enabled": True}}
    return {}


def classified_count(world: World) -> int:
    return len(_api_routes(world))


async def test_every_route_is_classified(world: World) -> None:
    unclassified: list[tuple[str, str]] = []
    known_params = set(_foreign_ids(world))
    for method, path in _api_routes(world):
        params = {p.strip("{}") for p in path.split("/") if p.startswith("{")}
        if params and (method, path) not in SELF_SCOPED:
            if not params <= known_params:
                unclassified.append((method, path))
        elif (method, path) not in SELF_SCOPED | LIST_ROUTES | BODY_ROUTES:
            unclassified.append((method, path))
    assert unclassified == [], "classify new routes in the cross-tenant sweep"
    assert classified_count(world) >= 20


async def test_foreign_ids_in_paths_are_not_found(world: World) -> None:
    ids = _foreign_ids(world)
    frank = world.frank
    checked = 0
    async with world.client() as client:
        for method, path in _api_routes(world):
            if "{" not in path or (method, path) in SELF_SCOPED:
                continue
            url = path
            for name, value in ids.items():
                url = url.replace("{" + name + "}", str(value))
            response = await client.request(
                method, url, headers=frank.headers, **_body_for(method, path, world)
            )
            assert response.status_code == 404, (method, path, response.status_code, response.text)
            checked += 1
    assert checked >= 9


async def test_foreign_ids_in_bodies_are_not_found(world: World) -> None:
    frank = world.frank
    async with world.client() as client:
        switch = await client.post(
            "/api/v1/auth/switch-tenant",
            json={"membership_id": str(world.alice.membership_id)},
            headers=frank.headers,
        )
        guardian = await client.post(
            "/api/v1/guardians",
            json={
                "guardian_membership_id": str(world.alice.membership_id),
                "child_membership_id": str(world.dan.membership_id),
            },
            headers=frank.headers,
        )
        invitation = await client.post(
            "/api/v1/invitations",
            json={"email": "x@example.com", "role_id": str(world.a.roles["adult_member"])},
            headers=frank.headers,
        )
        task = await client.post(
            "/api/v1/tasks",
            json={"list_id": str(world.lists["family"]), "title": "intruder"},
            headers=frank.headers,
        )
        assign = await client.post(
            "/api/v1/tasks",
            json={"title": "intruder", "assignee_membership_id": str(world.dan.membership_id)},
            headers=frank.headers,
        )
        chat = await client.post(
            "/api/v1/chat",
            json={"conversation_id": str(world.conversation_id), "content": "Hi"},
            headers=frank.headers,
        )
        remind = await client.post(
            "/api/v1/reminders",
            json={
                "text": "intruder",
                "remind_at": "2030-01-01T09:00:00Z",
                "for_membership_id": str(world.dan.membership_id),
            },
            headers=frank.headers,
        )
        speech = await client.post(
            "/api/v1/speech",
            json={"message_id": str(world.conversation_id)},  # any foreign id
            headers=frank.headers,
        )
        child_list = await client.post(
            "/api/v1/task-lists",
            json={
                "name": "x",
                "category": "personal",
                "for_child_membership_id": str(world.dan.membership_id),
            },
            headers=frank.headers,
        )
    assert switch.status_code == 404
    assert guardian.status_code == 404
    assert invitation.status_code == 404
    assert task.status_code == 404
    assert assign.status_code == 404
    assert chat.status_code == 404
    assert remind.status_code == 404
    assert speech.status_code == 404
    # frank isn't dan's guardian: refused before anything is looked up.
    assert child_list.status_code == 403


def _leaks(body: str, world: World) -> set[str]:
    needles = world.a_ids() | {
        world.a.name,
        world.alice.email,
        world.dan.email,
        world.eve.email,
        "alice-private",
        "a-shared",
        *world.tasks,
        "Project X",
        "18-25 July",
        "dinosaurs",
        "Nissan Leaf",
        "Smith school",
        "Water the plants",
        "Smith recipes",
        "find_recipe",
    }
    return {n for n in needles if n in body}


async def _assert_no_leaks(client: httpx.AsyncClient, actor: Actor, world: World) -> None:
    for method, path in sorted(LIST_ROUTES):
        response = await client.request(method, path, headers=actor.headers)
        assert response.status_code == 200, (path, response.text)
        assert _leaks(response.text, world) == set(), path


async def test_lists_never_contain_another_tenants_data(world: World) -> None:
    async with world.client() as client:
        await _assert_no_leaks(client, world.frank, world)
        # bob belongs to both A and C; while C is active, nothing from A may appear
        # (other than bob's own identity, which is legitimately his).
        for method, path in sorted(
            LIST_ROUTES - {("GET", "/api/v1/auth/me"), ("GET", "/api/v1/tenants")}
        ):
            response = await client.request(method, path, headers=world.bob_c.headers)
            assert response.status_code == 200, (path, response.text)
            leaked = _leaks(response.text, world) - {str(world.bob.membership_id)}
            assert leaked == set(), path


async def test_family_a_is_unchanged_after_the_sweep(world: World) -> None:
    await test_foreign_ids_in_paths_are_not_found(world)
    async with world.client() as client:
        members = (
            await client.get("/api/v1/tenants/current/members", headers=world.alice.headers)
        ).json()
        roles = (await client.get("/api/v1/roles", headers=world.alice.headers)).json()
        guardians = (await client.get("/api/v1/guardians", headers=world.alice.headers)).json()
        shared = await client.get(
            f"/api/v1/objects/{world.a.tenant_object_id}/content", headers=world.alice.headers
        )
    by_id = {m["membership_id"]: m for m in members}
    assert by_id[str(world.dan.membership_id)]["role_key"] == "child_member"
    assert by_id[str(world.dan.membership_id)]["status"] == "active"
    adult = next(r for r in roles if r["key"] == "adult_member")
    assert adult["permissions"], "adult role permissions must not have been wiped"
    assert len(guardians) == 2
    assert shared.status_code == 200 and shared.text == "a-shared"
    assert json.dumps(members).count("removed") == 0
