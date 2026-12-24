"""Vault and file visibility across members and tenants (read-only world)."""

import uuid

import pytest

from tests.integration.world import Actor, World

ACTORS = ("alice", "bob", "dan", "eve", "frank", "bob_c")

# Which files each actor may read: their own, their tenant's shared vault, and, for an
# explicit guardian, their children's. Nothing else: no siblings, no other adults (even
# for the owner), and nothing from other tenants.
EXPECTED_READABLE: dict[str, set[str]] = {
    "alice": {"alice", "dan", "eve", "a-shared"},
    "bob": {"bob", "a-shared"},
    "dan": {"dan", "a-shared"},
    "eve": {"eve", "a-shared"},
    "frank": {"frank", "b-shared"},
    "bob_c": {"bob_c", "c-shared"},
}


def _actor(world: World, name: str) -> Actor:
    return getattr(world, name)


def _all_objects(world: World) -> dict[str, uuid.UUID]:
    return {
        **world.personal_objects,
        "a-shared": world.a.tenant_object_id,
        "b-shared": world.b.tenant_object_id,
        "c-shared": world.c.tenant_object_id,
    }


def _object_content(label: str) -> str:
    return label if label.endswith("-shared") else f"{label}-private"


@pytest.mark.parametrize("actor_name", ACTORS)
async def test_file_access_matrix(world_ro: World, actor_name: str) -> None:
    actor = _actor(world_ro, actor_name)
    async with world_ro.client() as client:
        for label, object_id in _all_objects(world_ro).items():
            response = await client.get(
                f"/api/v1/objects/{object_id}/content", headers=actor.headers
            )
            if label in EXPECTED_READABLE[actor_name]:
                assert response.status_code == 200, (actor_name, label)
                assert response.text == _object_content(label)
                assert response.headers["content-disposition"].startswith("attachment")
                assert response.headers["x-content-type-options"] == "nosniff"
            else:
                # Indistinguishable from a file that doesn't exist.
                assert response.status_code == 404, (actor_name, label)
                assert response.json()["error"]["code"] == "NOT_FOUND"


@pytest.mark.parametrize("actor_name", ACTORS)
async def test_vault_listing_matches_access(world_ro: World, actor_name: str) -> None:
    actor = _actor(world_ro, actor_name)
    vault_ids = {
        **world_ro.personal_vaults,
        "a-shared": world_ro.a.tenant_vault_id,
        "b-shared": world_ro.b.tenant_vault_id,
        "c-shared": world_ro.c.tenant_vault_id,
    }
    async with world_ro.client() as client:
        listed = {
            v["id"] for v in (await client.get("/api/v1/vaults", headers=actor.headers)).json()
        }
        expected = {str(vault_ids[label]) for label in EXPECTED_READABLE[actor_name]}
        assert listed == expected
        for label, vault_id in vault_ids.items():
            single = await client.get(f"/api/v1/vaults/{vault_id}", headers=actor.headers)
            objects = await client.get(f"/api/v1/vaults/{vault_id}/objects", headers=actor.headers)
            readable = label in EXPECTED_READABLE[actor_name]
            assert single.status_code == (200 if readable else 404), (actor_name, label)
            assert objects.status_code == (200 if readable else 404), (actor_name, label)


async def test_write_access_flags(world_ro: World) -> None:
    async with world_ro.client() as client:
        dan_vaults = (await client.get("/api/v1/vaults", headers=world_ro.dan.headers)).json()
        alice_vaults = (await client.get("/api/v1/vaults", headers=world_ro.alice.headers)).json()
    dan_flags = {v["vault_type"]: v["can_write"] for v in dan_vaults}
    # A child can read the family vault but not write to it; their own vault is writable.
    assert dan_flags == {"personal": True, "tenant": False}
    # A guardian can read a child's vault but does not get write access to it.
    childs = next(v for v in alice_vaults if v["id"] == str(world_ro.personal_vaults["dan"]))
    assert childs["can_write"] is False and childs["is_mine"] is False
