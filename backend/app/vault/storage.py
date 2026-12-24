"""Tenant-scoped object storage abstraction.

Keys are generated server-side as `tenants/{tenant_id}/objects/{object_id}` and are
never derived from client input. `LocalFileStorage` additionally validates every key
and confirms the resolved path stays inside the storage root. An S3-compatible backend
can implement the same protocol for production.
"""

import asyncio
import re
import uuid
from pathlib import Path
from typing import Protocol

_KEY_PATTERN = re.compile(
    r"^tenants/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    r"/objects/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)


class InvalidStorageKeyError(ValueError):
    pass


def object_key(tenant_id: uuid.UUID, object_id: uuid.UUID) -> str:
    return f"tenants/{tenant_id}/objects/{object_id}"


def key_belongs_to_tenant(key: str, tenant_id: uuid.UUID) -> bool:
    return bool(_KEY_PATTERN.match(key)) and key.startswith(f"tenants/{tenant_id}/")


class ObjectStorage(Protocol):
    async def put(self, key: str, data: bytes) -> None: ...
    async def get(self, key: str) -> bytes: ...
    async def delete(self, key: str) -> None: ...


class LocalFileStorage:
    def __init__(self, root: str | Path) -> None:
        self._root = Path(root).resolve()

    def _path(self, key: str) -> Path:
        if not _KEY_PATTERN.match(key):
            raise InvalidStorageKeyError("Invalid storage key")
        path = (self._root / key).resolve()
        if not path.is_relative_to(self._root):
            raise InvalidStorageKeyError("Storage key escapes the storage root")
        return path

    async def put(self, key: str, data: bytes) -> None:
        path = self._path(key)

        def _write() -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            temp = path.with_suffix(".partial")
            temp.write_bytes(data)
            temp.replace(path)

        await asyncio.to_thread(_write)

    async def get(self, key: str) -> bytes:
        return await asyncio.to_thread(self._path(key).read_bytes)

    async def delete(self, key: str) -> None:
        await asyncio.to_thread(self._path(key).unlink, True)
