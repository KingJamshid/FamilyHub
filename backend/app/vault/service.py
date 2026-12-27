"""Vaults and stored objects.

Access is decided by `app.tenancy.policies` in SQL; RLS enforces it again underneath.
A vault the caller cannot read is reported as NOT_FOUND (never "forbidden"), so the
response does not confirm it exists. PERMISSION_DENIED is used only when the caller can
already see the vault but may not write to it.
"""

import hashlib
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError, NotFoundError, PermissionDeniedError
from app.audit.service import record
from app.database.entities import DocumentChunk, StoredObject, TenantMembership, User, Vault
from app.scheduler.jobs import enqueue
from app.tenancy.context import TenantContext
from app.tenancy.policies import vault_read_clause, vault_write_clause
from app.vault.ingestion import INGEST_JOB, is_ingestible
from app.vault.storage import ObjectStorage, key_belongs_to_tenant, object_key

MAX_UPLOAD_BYTES = 25 * 1024 * 1024


class PayloadTooLargeError(AppError):
    status_code = 413
    code = "PAYLOAD_TOO_LARGE"
    message = "The file is too large."


@dataclass(frozen=True, slots=True)
class VaultView:
    vault: Vault
    can_write: bool
    is_mine: bool
    owner_name: str | None = None


async def list_vaults(session: AsyncSession, ctx: TenantContext) -> list[VaultView]:
    readable = (
        await session.execute(
            select(Vault, User.display_name)
            .outerjoin(TenantMembership, TenantMembership.id == Vault.owner_membership_id)
            .outerjoin(User, User.id == TenantMembership.user_id)
            .where(vault_read_clause(ctx))
            .order_by(Vault.vault_type, Vault.name)
        )
    ).all()
    writable = set(
        (await session.execute(select(Vault.id).where(vault_write_clause(ctx)))).scalars()
    )
    return [
        VaultView(v, v.id in writable, v.owner_membership_id == ctx.membership_id, owner)
        for v, owner in readable
    ]


async def get_vault(session: AsyncSession, ctx: TenantContext, vault_id: uuid.UUID) -> VaultView:
    vault = (
        await session.execute(select(Vault).where(Vault.id == vault_id, vault_read_clause(ctx)))
    ).scalar_one_or_none()
    if vault is None:
        raise NotFoundError
    can_write = (
        await session.execute(select(Vault.id).where(Vault.id == vault_id, vault_write_clause(ctx)))
    ).scalar_one_or_none() is not None
    return VaultView(vault, can_write, vault.owner_membership_id == ctx.membership_id)


async def list_objects(
    session: AsyncSession, ctx: TenantContext, vault_id: uuid.UUID
) -> list[StoredObject]:
    await get_vault(session, ctx, vault_id)
    return list(
        (
            await session.execute(
                select(StoredObject)
                .where(StoredObject.vault_id == vault_id, StoredObject.deleted_at.is_(None))
                .order_by(StoredObject.created_at.desc())
            )
        )
        .scalars()
        .all()
    )


async def upload_object(
    session: AsyncSession,
    storage: ObjectStorage,
    ctx: TenantContext,
    *,
    vault_id: uuid.UUID,
    filename: str,
    content_type: str,
    data: bytes,
) -> StoredObject:
    view = await get_vault(session, ctx, vault_id)
    if not view.can_write:
        raise PermissionDeniedError
    if len(data) > MAX_UPLOAD_BYTES:
        raise PayloadTooLargeError

    object_id = uuid.uuid4()
    key = object_key(ctx.tenant_id, object_id)
    stored = StoredObject(
        id=object_id,
        tenant_id=ctx.tenant_id,
        vault_id=vault_id,
        storage_key=key,
        filename=filename[:255] or "file",
        content_type=content_type[:127] or "application/octet-stream",
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        created_by_user_id=ctx.user_id,
    )
    await storage.put(key, data)
    try:
        session.add(stored)
        await session.flush()
        if is_ingestible(stored.content_type, stored.filename):
            # Indexed in the background, in the uploader's tenant context.
            await enqueue(session, ctx, INGEST_JOB, {"object_id": str(object_id)})
        await record(
            session,
            ctx,
            "vault.object.uploaded",
            resource_type="stored_object",
            resource_id=object_id,
            metadata={"vault_id": str(vault_id), "size_bytes": len(data)},
        )
    except Exception:
        await storage.delete(key)
        raise
    return stored


async def _get_visible_object(
    session: AsyncSession, ctx: TenantContext, object_id: uuid.UUID
) -> tuple[StoredObject, Vault]:
    row = (
        await session.execute(
            select(StoredObject, Vault)
            .join(Vault, Vault.id == StoredObject.vault_id)
            .where(
                StoredObject.id == object_id,
                StoredObject.deleted_at.is_(None),
                vault_read_clause(ctx),
            )
        )
    ).one_or_none()
    if row is None:
        raise NotFoundError
    stored, vault = row
    # Defence in depth: the key must sit under the caller's tenant prefix.
    if not key_belongs_to_tenant(stored.storage_key, ctx.tenant_id):
        raise NotFoundError
    return stored, vault


async def read_object(
    session: AsyncSession, storage: ObjectStorage, ctx: TenantContext, object_id: uuid.UUID
) -> tuple[StoredObject, bytes]:
    stored, _vault = await _get_visible_object(session, ctx, object_id)
    data = await storage.get(stored.storage_key)
    await record(
        session,
        ctx,
        "vault.object.read",
        resource_type="stored_object",
        resource_id=object_id,
    )
    return stored, data


async def delete_object(
    session: AsyncSession, storage: ObjectStorage, ctx: TenantContext, object_id: uuid.UUID
) -> None:
    stored, vault = await _get_visible_object(session, ctx, object_id)
    view = await get_vault(session, ctx, vault.id)
    if not view.can_write:
        raise PermissionDeniedError
    # Derived data goes with the document, so no answer can come from a deleted file.
    # Delete the chunks first: once the document is marked deleted, RLS hides them.
    await session.execute(delete(DocumentChunk).where(DocumentChunk.stored_object_id == object_id))
    stored.deleted_at = datetime.now(UTC)
    await session.flush()
    await storage.delete(stored.storage_key)
    await record(
        session,
        ctx,
        "vault.object.deleted",
        resource_type="stored_object",
        resource_id=object_id,
    )
