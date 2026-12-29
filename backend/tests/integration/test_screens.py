"""Screens in the house: adding one with a code, what its key opens, and taking it away.

The world has Family A's kitchen screen (added by Alice): `world.screen_key`.
"""

import httpx

from tests.integration.world import Actor, World


def _screen(key: str) -> dict[str, str]:
    return {"X-Screen-Key": key}


async def _add_screen(client: httpx.AsyncClient, parent: Actor, name: str) -> tuple[str, str]:
    """(screen id, key) for a new screen in the parent's family."""
    started = (await client.post("/api/v1/screens/pairings")).json()
    waiting = await client.post(
        "/api/v1/screens/pairings/claim", json={"secret": started["secret"]}
    )
    assert waiting.json() == {"status": "waiting", "key": None, "name": None}
    added = await client.post(
        "/api/v1/screens", json={"code": started["code"], "name": name}, headers=parent.headers
    )
    assert added.status_code == 201, added.text
    ready = await client.post("/api/v1/screens/pairings/claim", json={"secret": started["secret"]})
    body = ready.json()
    assert body["status"] == "ready" and body["name"] == name
    # The key is collected once.
    again = await client.post("/api/v1/screens/pairings/claim", json={"secret": started["secret"]})
    assert again.status_code == 404
    return added.json()["id"], body["key"]


async def test_the_board_shows_the_family_and_ticks_off_family_jobs(world: World) -> None:
    assert world.screen_key is not None
    bins = world.tasks["Take the bins out"]  # the family list, for Bob
    async with world.client() as client:
        board = await client.get("/api/v1/screen/board", headers=_screen(world.screen_key))
        assert board.status_code == 200, board.text
        body = board.json()
        assert body["screen_name"] == "Kitchen" and body["family_name"] == "Smith Family"
        assert len(body["week"]["days"]) == 7 and len(body["next_week"]["days"]) == 7
        titles = {j["title"] for j in body["jobs"]}
        assert "Take the bins out" in titles
        # Nothing private: Alice's own list, Bob's, and the children's lists aren't shown.
        assert titles.isdisjoint(
            {"Buy bob a present", "Bob private errand", "Dan secret plan", "Tidy bedroom"}
        )

        done = await client.post(
            f"/api/v1/screen/jobs/{bins}/done", headers=_screen(world.screen_key)
        )
        assert done.status_code == 200, done.text
        assert done.json()["done"] is True
        # Only family jobs: a child's job (in a child's list) can't be ticked here.
        private = await client.post(
            f"/api/v1/screen/jobs/{world.tasks['Tidy bedroom']}/done",
            headers=_screen(world.screen_key),
        )
        assert private.status_code == 404
        history = await client.get(f"/api/v1/tasks/{bins}/history", headers=world.bob.headers)
    assert any("Kitchen screen" in (h["note"] or "") for h in history.json())


async def test_a_screen_key_opens_only_the_screen_and_only_its_family(world: World) -> None:
    assert world.screen_key is not None
    async with world.client() as client:
        # Not a sign-in for anything else.
        as_bearer = await client.get(
            "/api/v1/tasks", headers={"Authorization": f"Bearer {world.screen_key}"}
        )
        assert as_bearer.status_code == 401
        as_screen = await client.get("/api/v1/tasks", headers=_screen(world.screen_key))
        assert as_screen.status_code == 401
        # A made-up or altered key is refused.
        forged = world.screen_key[:-4] + "AAAA"
        refused = await client.get("/api/v1/screen/board", headers=_screen(forged))
        assert refused.status_code == 401

        # Family B's screen can't tick Family A's jobs.
        _, frank_key = await _add_screen(client, world.frank, "Hall")
        theirs = await client.post(
            f"/api/v1/screen/jobs/{world.tasks['Take the bins out']}/done",
            headers=_screen(frank_key),
        )
        assert theirs.status_code == 404
        board = (await client.get("/api/v1/screen/board", headers=_screen(frank_key))).json()
        assert board["family_name"] == "Jones Family" and board["jobs"] == []


async def test_only_parents_add_screens_and_removing_one_signs_it_out(world: World) -> None:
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

        screen_id, key = await _add_screen(client, world.bob, "Landing")
        listed = (await client.get("/api/v1/screens", headers=world.alice.headers)).json()
        assert {s["name"] for s in listed} == {"Kitchen", "Landing"}
        # Another family can't see or remove it.
        assert (await client.get("/api/v1/screens", headers=world.frank.headers)).json() == []
        foreign = await client.delete(f"/api/v1/screens/{screen_id}", headers=world.frank.headers)
        assert foreign.status_code == 404

        removed = await client.delete(f"/api/v1/screens/{screen_id}", headers=world.alice.headers)
        assert removed.status_code == 204
        gone = await client.get("/api/v1/screen/board", headers=_screen(key))
    assert gone.status_code == 401
