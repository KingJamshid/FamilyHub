import re
import uuid
from datetime import datetime

from fastapi import APIRouter, Query, Response, UploadFile, status

from app.api.dependencies import CurrentTenant, DbSession, StorageDep
from app.api.schemas import AuditEventOut, StoredObjectOut, VaultOut
from app.audit import queries as audit_queries
from app.vault import service as vault_service
from app.vault.service import MAX_UPLOAD_BYTES, PayloadTooLargeError, VaultView

router = APIRouter(tags=["vaults"])


def _vault_out(view: VaultView) -> VaultOut:
    v = view.vault
    return VaultOut(
        id=v.id,
        name=v.name,
        vault_type=v.vault_type,
        visibility=v.visibility,
        is_mine=view.is_mine,
        can_write=view.can_write,
        owner_name=view.owner_name,
        created_at=v.created_at,
    )


@router.get("/vaults")
async def list_vaults(session: DbSession, ctx: CurrentTenant) -> list[VaultOut]:
    return [_vault_out(v) for v in await vault_service.list_vaults(session, ctx)]


@router.get("/vaults/{vault_id}")
async def get_vault(vault_id: uuid.UUID, session: DbSession, ctx: CurrentTenant) -> VaultOut:
    return _vault_out(await vault_service.get_vault(session, ctx, vault_id))


@router.get("/vaults/{vault_id}/objects")
async def list_objects(
    vault_id: uuid.UUID, session: DbSession, ctx: CurrentTenant
) -> list[StoredObjectOut]:
    rows = await vault_service.list_objects(session, ctx, vault_id)
    return [StoredObjectOut.model_validate(o) for o in rows]


@router.post("/vaults/{vault_id}/objects", status_code=status.HTTP_201_CREATED)
async def upload_object(
    vault_id: uuid.UUID,
    file: UploadFile,
    session: DbSession,
    storage: StorageDep,
    ctx: CurrentTenant,
) -> StoredObjectOut:
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise PayloadTooLargeError
    stored = await vault_service.upload_object(
        session,
        storage,
        ctx,
        vault_id=vault_id,
        filename=file.filename or "file",
        content_type=file.content_type or "application/octet-stream",
        data=data,
    )
    return StoredObjectOut.model_validate(stored)


def _safe_filename(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._ -]", "_", name)[:150] or "file"


@router.get("/objects/{object_id}/content")
async def download_object(
    object_id: uuid.UUID, session: DbSession, storage: StorageDep, ctx: CurrentTenant
) -> Response:
    stored, data = await vault_service.read_object(session, storage, ctx, object_id)
    return Response(
        content=data,
        media_type=stored.content_type,
        headers={
            # Always a download, never rendered inline, so uploaded HTML/SVG can't run.
            "Content-Disposition": f'attachment; filename="{_safe_filename(stored.filename)}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


@router.delete("/objects/{object_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_object(
    object_id: uuid.UUID, session: DbSession, storage: StorageDep, ctx: CurrentTenant
) -> None:
    await vault_service.delete_object(session, storage, ctx, object_id)


@router.get("/audit", tags=["audit"])
async def list_audit_events(
    session: DbSession,
    ctx: CurrentTenant,
    limit: int = Query(default=50, ge=1, le=200),
    before: datetime | None = None,
) -> list[AuditEventOut]:
    rows = await audit_queries.list_events(session, ctx, limit=limit, before=before)
    return [
        AuditEventOut(
            id=e.id,
            user_id=e.user_id,
            membership_id=e.membership_id,
            event_type=e.event_type,
            resource_type=e.resource_type,
            resource_id=e.resource_id,
            result=e.result,
            metadata=e.event_metadata,
            created_at=e.created_at,
        )
        for e in rows
    ]
