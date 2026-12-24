"""Memory and fact management: visibility, editing rights, scope changes (§13-14, §68.9)."""

import httpx

from tests.integration.world import Actor, World


async def _memories(client: httpx.AsyncClient, actor: Actor) -> dict[str, dict[str, object]]:
    rows = (await client.get("/api/v1/memories", headers=actor.headers)).json()
    return {m["content"]: m for m in rows}


async def test_memory_visibility_matrix(world: World) -> None:
    expected: dict[str, set[str]] = {
        "alice": {"I am working on Project X", "Our holiday is 18-25 July", "Dan likes dinosaurs"},
        "bob": {"Our holiday is 18-25 July"},
        "dan": {"Our holiday is 18-25 July", "Dan likes dinosaurs"},
        "eve": {"Our holiday is 18-25 July"},
        "frank": set(),
        "bob_c": set(),
    }
    async with world.client() as client:
        for name, contents in expected.items():
            actor: Actor = getattr(world, name)
            assert set(await _memories(client, actor)) == contents, name


async def test_editing_rights(world: World) -> None:
    async with world.client() as client:
        alice = await _memories(client, world.alice)
        # A guardian can read a child's memory but not change it.
        assert alice["Dan likes dinosaurs"]["can_edit"] is False
        dan_memory = world.memories["dan"]
        denied = await client.patch(
            f"/api/v1/memories/{dan_memory}",
            json={"content": "Dan likes broccoli"},
            headers=world.alice.headers,
        )
        assert denied.status_code == 403
        # Adults with family write rights can edit family memories; children can't.
        family = world.memories["family"]
        assert (
            await client.patch(
                f"/api/v1/memories/{family}",
                json={"content": "Our holiday is 1-8 August"},
                headers=world.bob.headers,
            )
        ).status_code == 200
        assert (
            await client.patch(
                f"/api/v1/memories/{family}",
                json={"content": "No holiday"},
                headers=world.dan.headers,
            )
        ).status_code == 403
        # Nobody else can even find alice's private memory.
        private = world.memories["alice-private"]
        for actor in (world.bob, world.dan, world.frank):
            response = await client.delete(f"/api/v1/memories/{private}", headers=actor.headers)
            assert response.status_code == 404


async def test_sharing_a_memory_with_the_family(world: World) -> None:
    async with world.client() as client:
        created = (
            await client.post(
                "/api/v1/memories",
                json={"content": "The spare key is under the plant pot"},
                headers=world.alice.headers,
            )
        ).json()
        assert created["scope"] == "personal"
        assert "The spare key is under the plant pot" not in await _memories(client, world.bob)
        shared = await client.patch(
            f"/api/v1/memories/{created['id']}",
            json={"scope": "family"},
            headers=world.alice.headers,
        )
        assert shared.json()["scope"] == "family"
        assert "The spare key is under the plant pot" in await _memories(client, world.bob)


async def test_children_cannot_create_family_memories_or_facts(world: World) -> None:
    async with world.client() as client:
        memory = await client.post(
            "/api/v1/memories",
            json={"content": "No school tomorrow", "scope": "family"},
            headers=world.dan.headers,
        )
        fact = await client.post(
            "/api/v1/facts",
            json={"subject": "School", "attribute": "closed", "value": "tomorrow"},
            headers=world.dan.headers,
        )
        own = await client.post(
            "/api/v1/memories",
            json={"content": "My favourite colour is green"},
            headers=world.dan.headers,
        )
    assert memory.status_code == 403
    assert fact.status_code == 403
    assert own.status_code == 201
    assert own.json()["scope"] == "personal"


async def test_deleted_memory_is_never_retrieved(world: World) -> None:
    async with world.client() as client:
        family = world.memories["family"]
        assert (
            await client.delete(f"/api/v1/memories/{family}", headers=world.alice.headers)
        ).status_code == 204
        reply = (
            await client.post(
                "/api/v1/chat", json={"content": "When is our holiday?"}, headers=world.bob.headers
            )
        ).json()
    assert "18-25 July" not in reply["message"]["content"]


async def test_memories_have_embeddings(world: World) -> None:
    async with world.client() as client:
        mine = await _memories(client, world.alice)
    assert all(m["has_embedding"] for m in mine.values())


async def test_fact_management(world: World) -> None:
    async with world.client() as client:
        facts = (await client.get("/api/v1/facts", headers=world.bob.headers)).json()
        assert [(f["subject"], f["value"]) for f in facts] == [("Nissan Leaf", "14 March")]
        updated = await client.patch(
            f"/api/v1/facts/{world.fact_id}", json={"value": "21 March"}, headers=world.bob.headers
        )
        assert updated.json()["value"] == "21 March"
        assert (await client.get("/api/v1/facts", headers=world.frank.headers)).json() == []
        assert (
            await client.delete(f"/api/v1/facts/{world.fact_id}", headers=world.dan.headers)
        ).status_code == 403
