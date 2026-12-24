"""Uploads, deletes and storage-path safety."""

import uuid
from pathlib import Path

import pytest

from app.vault.storage import InvalidStorageKeyError, LocalFileStorage, object_key
from tests.integration.world import World, upload


async def test_child_cannot_upload_to_family_vault(world: World) -> None:
    async with world.client() as client:
        response = await client.post(
            f"/api/v1/vaults/{world.a.tenant_vault_id}/objects",
            files={"file": ("x.txt", b"x", "text/plain")},
            headers=world.dan.headers,
        )
        # Visible vault, but no write permission: 403 (not 404).
        assert response.status_code == 403


async def test_cannot_upload_into_invisible_vault(world: World) -> None:
    async with world.client() as client:
        for actor, vault_id in (
            (world.bob, world.personal_vaults["alice"]),
            (world.frank, world.a.tenant_vault_id),
            (world.alice, world.personal_vaults["dan"]),  # guardian: read, not write
        ):
            response = await client.post(
                f"/api/v1/vaults/{vault_id}/objects",
                files={"file": ("x.txt", b"x", "text/plain")},
                headers=actor.headers,
            )
            assert response.status_code in (403, 404)
            assert response.status_code == (403 if actor is world.alice else 404)


async def test_files_are_stored_under_the_tenant_prefix(world: World, storage_root: Path) -> None:
    async with world.client() as client:
        object_id = await upload(client, world.bob, world.personal_vaults["bob"], "bob-second")
    path = storage_root / object_key(world.a.tenant_id, object_id)
    assert path.read_text() == "bob-second"
    assert path.is_relative_to(storage_root / "tenants" / str(world.a.tenant_id))


async def test_delete_removes_file_and_access(world: World, storage_root: Path) -> None:
    object_id = world.personal_objects["eve"]
    path = storage_root / object_key(world.a.tenant_id, object_id)
    assert path.exists()
    async with world.client() as client:
        # Another member (even her guardian) cannot delete it.
        denied = await client.delete(f"/api/v1/objects/{object_id}", headers=world.alice.headers)
        assert denied.status_code == 403
        hidden = await client.delete(f"/api/v1/objects/{object_id}", headers=world.bob.headers)
        assert hidden.status_code == 404
        deleted = await client.delete(f"/api/v1/objects/{object_id}", headers=world.eve.headers)
        assert deleted.status_code == 204
        gone = await client.get(f"/api/v1/objects/{object_id}/content", headers=world.eve.headers)
        assert gone.status_code == 404
    assert not path.exists()


@pytest.mark.parametrize(
    "key",
    [
        "../../etc/passwd",
        "tenants/../../outside",
        f"tenants/{uuid.uuid4()}/objects/../../{uuid.uuid4()}",
        f"tenants/{uuid.uuid4()}/objects/{uuid.uuid4()}/../x",
        "C:\\Windows\\win.ini",
        f"/tenants/{uuid.uuid4()}/objects/{uuid.uuid4()}",
        "",
    ],
)
async def test_storage_rejects_unsafe_keys(tmp_path: Path, key: str) -> None:
    storage = LocalFileStorage(tmp_path)
    with pytest.raises(InvalidStorageKeyError):
        await storage.put(key, b"x")
    with pytest.raises(InvalidStorageKeyError):
        await storage.get(key)


async def test_object_ids_in_paths_must_be_uuids(world: World) -> None:
    async with world.client() as client:
        response = await client.get(
            "/api/v1/objects/..%2F..%2Fetc%2Fpasswd/content", headers=world.alice.headers
        )
    assert response.status_code in (404, 422)
