"""Screens in the house: added with a code, signed in as the grown-up who approved them,
and signed out when removed. Plus the kitchen board itself.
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


async def test_a_screen_signs_in_as_the_grown_up_who_added_it(world: World) -> None:
    bins = world.tasks["Take the bins out"]  # the family list, for Bob
    async with world.client() as client:
        _, token = await _add_screen(client, world.alice, "Hall")
        me = (await client.get("/api/v1/auth/me", headers=_bearer(token))).json()
        assert me["user"]["display_name"] == "Alice"
        # The whole app works on it, as Alice: her tasks, the board.
        mine = await client.get("/api/v1/tasks", headers=_bearer(token))
        assert mine.status_code == 200
        board = await client.get("/api/v1/board", headers=_bearer(token))
        assert board.status_code == 200, board.text
        body = board.json()
        assert body["family_name"] == "Smith Family"
        assert len(body["week"]["days"]) == 7 and len(body["next_week"]["days"]) == 7
        jobs = {j["title"]: j for j in body["jobs"]}
        assert jobs["Take the bins out"]["can_tick"] is True
        # The board's jobs are the family list only, not anyone's own lists.
        assert set(jobs).isdisjoint({"Buy bob a present", "Bob private errand", "Dan secret plan"})
        done = await client.post(
            f"/api/v1/tasks/{bins}/status", json={"status": "completed"}, headers=_bearer(token)
        )
    assert done.status_code == 200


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

        # Alice removes the screen Bob added: its session (Bob's) ends.
        assert (await client.get("/api/v1/auth/me", headers=_bearer(token))).status_code == 200
        removed = await client.delete(f"/api/v1/screens/{screen_id}", headers=world.alice.headers)
        assert removed.status_code == 204
        gone = await client.get("/api/v1/auth/me", headers=_bearer(token))
        # Bob's own sign-in is untouched.
        bob = await client.get("/api/v1/auth/me", headers=world.bob.headers)
    assert gone.status_code == 401
    assert bob.status_code == 200
