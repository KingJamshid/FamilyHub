"""The family's file share (Settings > Connections): set up, status, sync now, remove."""

import uuid
from datetime import datetime

from fastapi import APIRouter, status
from pydantic import BaseModel, Field

from app.api.dependencies import CurrentTenant, DbSession
from app.api.schemas import RequestModel
from app.files import service as files

router = APIRouter(tags=["files"])


class ShareOut(BaseModel):
    path: str
    enabled: bool
    file_count: int
    skipped_count: int
    last_synced_at: datetime | None
    last_error: str | None
    vault_id: uuid.UUID


class ShareStatus(BaseModel):
    share: ShareOut | None
    can_manage: bool


class SetShare(RequestModel):
    path: str = Field(min_length=3, max_length=500)


def _status(view: files.ShareView | None, ctx: CurrentTenant) -> ShareStatus:
    share = None
    if view is not None:
        share = ShareOut(
            path=view.path,
            enabled=view.enabled,
            file_count=view.file_count,
            skipped_count=view.skipped_count,
            last_synced_at=view.last_synced_at,
            last_error=view.last_error,
            vault_id=view.vault_id,
        )
    return ShareStatus(share=share, can_manage=files.can_manage(ctx))


@router.get("/files/share")
async def get_share(session: DbSession, ctx: CurrentTenant) -> ShareStatus:
    return _status(await files.get_share(session, ctx), ctx)


@router.put("/files/share")
async def set_share(body: SetShare, session: DbSession, ctx: CurrentTenant) -> ShareStatus:
    """Connect the family's folder (owners and admins); syncing starts straight away."""
    return _status(await files.set_share(session, ctx, body.path), ctx)


@router.post("/files/share/sync", status_code=status.HTTP_202_ACCEPTED)
async def sync_share(session: DbSession, ctx: CurrentTenant) -> ShareStatus:
    await files.sync_now(session, ctx)
    return _status(await files.get_share(session, ctx), ctx)


@router.delete("/files/share", status_code=status.HTTP_204_NO_CONTENT)
async def remove_share(session: DbSession, ctx: CurrentTenant) -> None:
    await files.remove_share(session, ctx)
