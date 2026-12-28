"""The family's file share: a network folder Jarvis keeps a vault in step with.

An owner or admin enters the folder (e.g. \\\\synology\\Private Share\\Jarvis) in Settings >
Connections. Every few minutes Jarvis walks it, subfolders included, and mirrors it into
the family's "File share" vault:

* new and changed files are copied in and indexed (so chat can search them);
* files deleted from the share are deleted here too, with their index;
* only the types the vault can read (PDF, Word, Excel, text, Markdown, HTML), up to
  25 MB each and a few thousand files; hidden and temporary files are skipped.

The vault is read-only in Jarvis: the share is where files are added, changed and
removed. Everyone who can read family vaults can read it (children included).

Safety: the folder must be a network share (\\\\server\\share\\...): never a drive on this
PC, the PC itself, or a hidden admin share (C$). A folder can belong to only one family
on a Jarvis. Jarvis reads it as the Windows account the server runs as.
"""

import asyncio
import hashlib
import os
import socket
import uuid
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.api.errors import AppError, NotFoundError, PermissionDeniedError
from app.audit.service import record
from app.database.entities import DocumentChunk, FileShare, FileShareFile, StoredObject, Vault
from app.files import cards
from app.files.cards import CARD_JOB
from app.scheduler.jobs import enqueue
from app.tenancy.catalogue import P
from app.tenancy.context import TenantContext
from app.tenancy.transactions import tenant_transaction
from app.vault.ingestion import INGEST_JOB, effective_type, is_ingestible
from app.vault.storage import ObjectStorage, object_key

logger = structlog.get_logger(__name__)

FILES_JOB = "files.sync"
SYNC_MINUTES = 15
MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_FILES = 3000
VAULT_NAME = "File share"
_SKIP_PREFIXES = (".", "~$", "@", "#")  # hidden, Office lock files, Synology's @eaDir
_SKIP_NAMES = {"thumbs.db", "desktop.ini"}
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", ".", "?"}


class FileShareError(AppError):
    code = "FILE_SHARE_ERROR"
    message = "That folder couldn't be used."


@dataclass(frozen=True, slots=True)
class ShareView:
    path: str
    enabled: bool
    file_count: int
    skipped_count: int
    last_synced_at: datetime | None
    last_error: str | None
    vault_id: uuid.UUID


@dataclass(frozen=True, slots=True)
class SyncResult:
    added: int = 0
    updated: int = 0
    removed: int = 0
    skipped: int = 0
    total: int = 0


def can_manage(ctx: TenantContext) -> bool:
    return ctx.has(P.ADMIN_INTEGRATIONS) and not ctx.is_child


def _require_manager(ctx: TenantContext) -> None:
    if not can_manage(ctx):
        raise PermissionDeniedError("Only the owner or an admin can set up the file share.")


def clean_path(value: str) -> tuple[str, str]:
    """The folder as Windows wants it, and the key that makes it one family's. Raises
    FileShareError unless it's a folder on a network share."""
    text = value.strip().strip('"').replace("/", "\\").rstrip("\\")
    if not text.startswith("\\\\") or text.startswith("\\\\?") or text.startswith("\\\\."):
        raise FileShareError(
            "Enter a network folder like \\\\synology\\Private Share\\Jarvis (not a drive on"
            " this PC)."
        )
    parts = [p for p in text[2:].split("\\") if p]
    if len(parts) < 2:
        raise FileShareError("Include the share's name, e.g. \\\\synology\\Private Share.")
    host, share = parts[0], parts[1]
    if any(p in (".", "..") for p in parts):
        raise FileShareError("The folder can't contain . or .. parts.")
    local = {socket.gethostname().casefold(), *_LOCAL_HOSTS}
    if host.casefold() in local or host.startswith("127."):
        raise FileShareError("That's this PC, not a network share.")
    if share.endswith("$"):
        raise FileShareError("Hidden admin shares (like C$) can't be used.")
    path = "\\\\" + "\\".join(parts)
    if len(path) > 500:
        raise FileShareError("That folder path is too long.")
    return path, path.casefold()


async def _share(session: AsyncSession, ctx: TenantContext) -> FileShare | None:
    return (
        await session.execute(select(FileShare).where(FileShare.tenant_id == ctx.tenant_id))
    ).scalar_one_or_none()


def _view(share: FileShare) -> ShareView:
    return ShareView(
        share.path,
        share.enabled,
        share.file_count,
        share.skipped_count,
        share.last_synced_at,
        share.last_error,
        share.vault_id,
    )


async def get_share(session: AsyncSession, ctx: TenantContext) -> ShareView | None:
    share = await _share(session, ctx)
    return _view(share) if share else None


async def _folder_vault(session: AsyncSession, ctx: TenantContext) -> Vault:
    vault = (
        await session.execute(
            select(Vault).where(
                Vault.tenant_id == ctx.tenant_id,
                Vault.vault_type == "folder",
                Vault.archived_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if vault is None:
        vault = Vault(
            tenant_id=ctx.tenant_id,
            name=VAULT_NAME,
            vault_type="folder",
            visibility="family_shared",
            created_by_user_id=ctx.user_id,
        )
        session.add(vault)
        await session.flush()
    return vault


async def set_share(session: AsyncSession, ctx: TenantContext, value: str) -> ShareView:
    """Connect (or change) the family's folder, then start syncing it."""
    _require_manager(ctx)
    path, key = clean_path(value)
    if not await asyncio.to_thread(os.path.isdir, path):
        raise FileShareError(
            "Jarvis can't open that folder. Check the path, and that this PC can reach the"
            " share (open it once in File Explorer, signing in if asked)."
        )
    vault = await _folder_vault(session, ctx)
    share = await _share(session, ctx)
    changed = share is None or share.path_key != key
    if share is None:
        share = FileShare(
            tenant_id=ctx.tenant_id,
            path=path,
            path_key=key,
            vault_id=vault.id,
            chain="",
            set_by_membership_id=ctx.membership_id,
        )
        session.add(share)
    share.path, share.path_key, share.enabled = path, key, True
    share.set_by_membership_id = ctx.membership_id
    share.chain = str(uuid.uuid4())
    share.last_error = None
    try:
        async with session.begin_nested():
            await session.flush()
    except IntegrityError as exc:
        raise FileShareError(
            "That folder is already connected to another family on this Jarvis."
        ) from exc
    if changed:
        # Files from another folder no longer belong: the next sync rebuilds the vault.
        await _forget_files(session, ctx, share)
    await enqueue(session, ctx, FILES_JOB, {"share_id": str(share.id), "chain": share.chain})
    await record(
        session,
        ctx,
        "files.share_set",
        resource_type="file_share",
        resource_id=share.id,
        metadata={"path": path},
    )
    return _view(share)


async def sync_now(session: AsyncSession, ctx: TenantContext) -> None:
    """Start a new chain of syncs now (any parent)."""
    if ctx.is_child:
        raise PermissionDeniedError
    share = await _share(session, ctx)
    if share is None:
        raise NotFoundError
    share.chain = str(uuid.uuid4())
    await enqueue(session, ctx, FILES_JOB, {"share_id": str(share.id), "chain": share.chain})


async def _remove_object(session: AsyncSession, ctx: TenantContext, object_id: uuid.UUID) -> None:
    await cards.forget(session, ctx, object_id)
    await session.execute(delete(DocumentChunk).where(DocumentChunk.stored_object_id == object_id))
    stored = (
        await session.execute(select(StoredObject).where(StoredObject.id == object_id))
    ).scalar_one_or_none()
    if stored is not None and stored.deleted_at is None:
        stored.deleted_at = datetime.now(UTC)


async def _forget_files(session: AsyncSession, ctx: TenantContext, share: FileShare) -> None:
    rows = (
        await session.execute(select(FileShareFile).where(FileShareFile.share_id == share.id))
    ).scalars()
    for row in list(rows):
        await _remove_object(session, ctx, row.stored_object_id)
        await session.delete(row)
    share.file_count = share.skipped_count = 0
    await session.flush()


async def remove_share(session: AsyncSession, ctx: TenantContext) -> None:
    """Disconnect the folder: its files leave Jarvis (they stay on the share)."""
    _require_manager(ctx)
    share = await _share(session, ctx)
    if share is None:
        raise NotFoundError
    await _forget_files(session, ctx, share)
    vault = (
        await session.execute(select(Vault).where(Vault.id == share.vault_id))
    ).scalar_one_or_none()
    if vault is not None:
        vault.archived_at = datetime.now(UTC)
    await session.delete(share)
    await record(
        session, ctx, "files.share_removed", resource_type="file_share", resource_id=share.id
    )
    await session.flush()


# --- Syncing ----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Found:
    rel_path: str
    full_path: str
    size: int
    mtime_ns: int


def _wanted(name: str) -> bool:
    lower = name.casefold()
    return not lower.startswith(_SKIP_PREFIXES) and lower not in _SKIP_NAMES


def _walk(root: str) -> tuple[list[_Found], int]:
    """The files worth mirroring, and how many others were skipped. Runs in a thread."""
    found: list[_Found] = []
    skipped = 0
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if _wanted(d))
        for name in sorted(files):
            if not _wanted(name):
                continue
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root).replace("\\", "/")
            try:
                stat = os.stat(full)
            except OSError:
                skipped += 1
                continue
            if (
                not is_ingestible("application/octet-stream", name)
                or stat.st_size > MAX_FILE_BYTES
                or len(rel) > 1000
                or len(found) >= MAX_FILES
            ):
                skipped += 1
                continue
            found.append(_Found(rel, full, stat.st_size, stat.st_mtime_ns))
    return found, skipped


def _read(path: str) -> bytes:
    with open(path, "rb") as handle:
        return handle.read(MAX_FILE_BYTES + 1)


async def sync(
    engine: AsyncEngine, storage: ObjectStorage, ctx: TenantContext, share_id: uuid.UUID
) -> SyncResult:
    """Bring the vault in step with the folder. If the share can't be reached, nothing
    is removed: the error is shown and the next sync tries again."""
    async with tenant_transaction(engine, ctx) as session:
        share = (
            await session.execute(select(FileShare).where(FileShare.id == share_id))
        ).scalar_one_or_none()
        if share is None or not share.enabled:
            return SyncResult()
        root, vault_id = share.path, share.vault_id
        known = {
            f.rel_path: (f.id, f.size_bytes, f.mtime_ns, f.sha256, f.stored_object_id)
            for f in (
                await session.execute(
                    select(FileShareFile).where(FileShareFile.share_id == share_id)
                )
            ).scalars()
        }
    try:
        if not await asyncio.to_thread(os.path.isdir, root):
            raise OSError("not a folder")
        found, skipped = await asyncio.to_thread(_walk, root)
    except OSError:
        async with tenant_transaction(engine, ctx) as session:
            share = (
                await session.execute(select(FileShare).where(FileShare.id == share_id))
            ).scalar_one()
            share.last_error = "Jarvis couldn't reach the folder (is the Synology on?)."
            share.last_synced_at = datetime.now(UTC)
        logger.warning("file_share_unreachable", share_id=str(share_id))
        return SyncResult(skipped=0)
    added = updated = removed = 0
    present = {f.rel_path for f in found}
    for item in found:
        before = known.get(item.rel_path)
        if before is not None and (before[1], before[2]) == (item.size, item.mtime_ns):
            continue  # unchanged
        try:
            data = await asyncio.to_thread(_read, item.full_path)
        except OSError:
            skipped += 1
            continue
        if len(data) > MAX_FILE_BYTES:
            skipped += 1
            continue
        digest = hashlib.sha256(data).hexdigest()
        name = item.rel_path.rsplit("/", 1)[-1]
        kind = effective_type("application/octet-stream", name)
        async with tenant_transaction(engine, ctx) as session:
            if before is not None:
                row = (
                    await session.execute(
                        select(FileShareFile).where(FileShareFile.id == before[0])
                    )
                ).scalar_one()
                row.size_bytes, row.mtime_ns = item.size, item.mtime_ns
                if before[3] == digest:
                    continue  # touched, not changed
                stored = (
                    await session.execute(select(StoredObject).where(StoredObject.id == before[4]))
                ).scalar_one()
                await storage.put(stored.storage_key, data)
                stored.size_bytes, stored.sha256, stored.content_type = len(data), digest, kind
                row.sha256 = digest
                await enqueue(session, ctx, INGEST_JOB, {"object_id": str(stored.id)})
                await enqueue(session, ctx, CARD_JOB, {"object_id": str(stored.id)})
                updated += 1
            else:
                object_id = uuid.uuid4()
                key = object_key(ctx.tenant_id, object_id)
                await storage.put(key, data)
                session.add(
                    StoredObject(
                        id=object_id,
                        tenant_id=ctx.tenant_id,
                        vault_id=vault_id,
                        storage_key=key,
                        filename=item.rel_path[:255],
                        content_type=kind,
                        size_bytes=len(data),
                        sha256=digest,
                        created_by_user_id=ctx.user_id,
                    )
                )
                await session.flush()
                session.add(
                    FileShareFile(
                        tenant_id=ctx.tenant_id,
                        share_id=share_id,
                        rel_path=item.rel_path,
                        size_bytes=item.size,
                        mtime_ns=item.mtime_ns,
                        sha256=digest,
                        stored_object_id=object_id,
                    )
                )
                await enqueue(session, ctx, INGEST_JOB, {"object_id": str(object_id)})
                await enqueue(session, ctx, CARD_JOB, {"object_id": str(object_id)})
                added += 1
    gone = [rel for rel in known if rel not in present]
    async with tenant_transaction(engine, ctx) as session:
        for rel in gone:
            row_id, _size, _mtime, _sha, object_id = known[rel]
            await _remove_object(session, ctx, object_id)
            await session.execute(delete(FileShareFile).where(FileShareFile.id == row_id))
            removed += 1
        share = (
            await session.execute(select(FileShare).where(FileShare.id == share_id))
        ).scalar_one()
        share.file_count = len(present)
        share.skipped_count = skipped
        share.last_synced_at = datetime.now(UTC)
        share.last_error = None
    result = SyncResult(added, updated, removed, skipped, len(present))
    logger.info("file_share_synced", **asdict(result))
    return result


def files_handler(engine: AsyncEngine, storage: ObjectStorage) -> Any:
    """The background job: sync, then queue the next sync (while it's the current chain)."""

    async def handle(session: AsyncSession, ctx: TenantContext, payload: dict[str, Any]) -> None:
        share_id = uuid.UUID(str(payload["share_id"]))
        share = (
            await session.execute(select(FileShare).where(FileShare.id == share_id))
        ).scalar_one_or_none()
        if share is None or not share.enabled or share.chain != payload.get("chain"):
            return  # removed, or replaced by a newer chain
        try:
            await sync(engine, storage, ctx, share_id)
        except Exception:
            logger.warning("file_share_sync_failed", exc_info=True)
        await enqueue(
            session,
            ctx,
            FILES_JOB,
            dict(payload),
            run_at=datetime.now(UTC) + timedelta(minutes=SYNC_MINUTES),
        )

    return handle
