"""Screens in the house: added with a code, a hidden member of their own ("Kitchen") with
a parent's rights, and signed out (and removed) when taken away. Plus the board.
"""

import httpx

from tests.integration.world import Actor, World


async def _add_screen(client: httpx.AsyncClient, grown_up: Actor, name: str) -> tuple[str, str]:
    """(screen id, the access token the screen collected) for a new screen."""
    started = (await client.post("/api/v1/screens/pairings")).json()
    waiting = await client.post(
        "/api/v1/screens/pairings/claim", json={"secret": started["secret"]}
    )
    assert waiting.json()["status"] == "waiting"
    added = await client.post(
        "/api/v1/screens", json={"code": started["code"], "name": name}, headers=grown_up.headers
    )
    assert added.status_code == 201, added.text
    ready = await client.post("/api/v1/screens/pairings/claim", json={"secret": started["secret"]})
    body = ready.json()
    assert body["status"] == "ready" and body["name"] == name and body["access_token"]
    assert "refresh" in ready.headers.get("set-cookie", "").lower()
    # Collected once.
    again = await client.post("/api/v1/screens/pairings/claim", json={"secret": started["secret"]})
    assert again.status_code == 404
    return added.json()["id"], body["access_token"]


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def test_a_screen_is_its_own_hidden_member_with_a_parents_rights(world: World) -> None:
    tidy = world.tasks["Tidy bedroom"]  # Dan's list, set by Alice (needs a parent's check)
    async with world.client() as client:
        _, token = await _add_screen(client, world.alice, "Hall")
        me = (await client.get("/api/v1/auth/me", headers=_bearer(token))).json()
        assert me["user"]["display_name"] == "Hall"
        mine = (await client.get("/api/v1/tenants/current/me", headers=_bearer(token))).json()
        assert mine["is_screen"] is True and mine["role_key"] == "parent_guardian"
        assert str(world.dan.membership_id) in mine["guardian_of"]

        # Not one of the family's people.
        people = (
            await client.get("/api/v1/tenants/current/members", headers=world.alice.headers)
        ).json()
        assert "Hall" not in {p["display_name"] for p in people}

        # Everyone's tasks a parent sees (children's lists too, as for any guardian);
        # not the grown-ups' own lists.
        titles = {
            t["title"]
            for t in (
                await client.get(
                    "/api/v1/tasks", params={"include_closed": "true"}, headers=_bearer(token)
                )
            ).json()
        }
        assert {"Take the bins out", "Tidy bedroom", "Eve homework"} <= titles
        assert "Dan secret plan" in titles
        assert titles.isdisjoint({"Buy bob a present", "Bob private errand"})

        # Its chats are its own.
        chats = (await client.get("/api/v1/conversations", headers=_bearer(token))).json()
        assert str(world.conversation_id) not in {c["id"] for c in chats}

        # Like a parent: it checks a child's finished job.
        done = await client.post(
            f"/api/v1/tasks/{tidy}/status", json={"status": "completed"}, headers=world.dan.headers
        )
        assert done.json()["status"] == "needs_review"
        approved = await client.post(
            f"/api/v1/tasks/{tidy}/review", json={"approve": True}, headers=_bearer(token)
        )
        assert approved.status_code == 200 and approved.json()["status"] == "completed"

        board = await client.get("/api/v1/board", headers=_bearer(token))
        assert board.status_code == 200, board.text
        assert board.json()["family_name"] == "Smith Family"

        # A child added later is looked after by the screen too.
        child = await client.post(
            "/api/v1/children", json={"display_name": "Kit"}, headers=world.alice.headers
        )
        assert child.status_code == 201, child.text
        later = (await client.get("/api/v1/tenants/current/me", headers=_bearer(token))).json()
    assert child.json()["membership_id"] in later["guardian_of"]


async def test_only_grown_ups_add_screens_and_removing_one_signs_it_out(world: World) -> None:
    async with world.client() as client:
        started = (await client.post("/api/v1/screens/pairings")).json()
        child = await client.post(
            "/api/v1/screens",
            json={"code": started["code"], "name": "Bedroom"},
            headers=world.dan.headers,
        )
        assert child.status_code == 403
        wrong = await client.post(
            "/api/v1/screens", json={"code": "000000", "name": "x"}, headers=world.alice.headers
        )
        assert wrong.status_code == 404 and wrong.json()["error"]["code"] == "INVALID_CODE"

        screen_id, token = await _add_screen(client, world.bob, "Landing")
        listed = (await client.get("/api/v1/screens", headers=world.alice.headers)).json()
        assert {s["name"] for s in listed} >= {"Kitchen", "Landing"}
        # Another family can't see or remove it.
        assert (await client.get("/api/v1/screens", headers=world.frank.headers)).json() == []
        foreign = await client.delete(f"/api/v1/screens/{screen_id}", headers=world.frank.headers)
        assert foreign.status_code == 404

        assert (await client.get("/api/v1/auth/me", headers=_bearer(token))).status_code == 200
        removed = await client.delete(f"/api/v1/screens/{screen_id}", headers=world.alice.headers)
        assert removed.status_code == 204
        gone = await client.get("/api/v1/auth/me", headers=_bearer(token))
        # The grown-ups' own sign-ins are untouched.
        bob = await client.get("/api/v1/auth/me", headers=world.bob.headers)
        listed = (await client.get("/api/v1/screens", headers=world.alice.headers)).json()
    assert gone.status_code == 401
    assert bob.status_code == 200
    assert "Landing" not in {s["name"] for s in listed}
