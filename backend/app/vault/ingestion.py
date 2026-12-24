"""Document ingestion: extract text, chunk, embed, store (BUILD_SPEC §15).

Runs as a background job in the uploader's tenant context, so the chunks inherit the
document's vault visibility. Supports plain text, Markdown, CSV and PDF; richer formats
arrive with advanced ingestion in Phase 5.
"""

import asyncio
import io
import uuid
from typing import Any

import structlog
from pypdf import PdfReader
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.entities import DocumentChunk, StoredObject
from app.models.base import ModelUnavailableError
from app.models.router import ModelRouter
from app.tenancy.context import TenantContext
from app.vault.storage import ObjectStorage

logger = structlog.get_logger(__name__)

INGEST_JOB = "vault.ingest_document"
CHUNK_CHARS = 900
CHUNK_OVERLAP = 120
MAX_CHUNKS = 200
EMBED_BATCH = 16
TEXT_TYPES = ("text/plain", "text/markdown", "text/csv")
PDF_TYPE = "application/pdf"


def is_ingestible(content_type: str) -> bool:
    return content_type.split(";")[0].strip() in (*TEXT_TYPES, PDF_TYPE)


def _pdf_text(data: bytes) -> str:
    reader = PdfReader(io.BytesIO(data))
    return "\n".join(page.extract_text() or "" for page in reader.pages)


async def extract_text(data: bytes, content_type: str) -> str:
    kind = content_type.split(";")[0].strip()
    if kind == PDF_TYPE:
        return await asyncio.to_thread(_pdf_text, data)
    return data.decode("utf-8", errors="replace")


def chunk_text(text: str) -> list[str]:
    cleaned = " ".join(text.split())
    if not cleaned:
        return []
    chunks: list[str] = []
    start = 0
    while start < len(cleaned) and len(chunks) < MAX_CHUNKS:
        end = min(len(cleaned), start + CHUNK_CHARS)
        if end < len(cleaned):
            # Prefer to break at a sentence or word boundary.
            boundary = max(cleaned.rfind(". ", start, end), cleaned.rfind(" ", start, end))
            if boundary > start + CHUNK_CHARS // 2:
                end = boundary + 1
        chunks.append(cleaned[start:end].strip())
        if end >= len(cleaned):
            break
        start = max(end - CHUNK_OVERLAP, start + 1)
    return chunks


async def ingest_document(
    session: AsyncSession,
    ctx: TenantContext,
    storage: ObjectStorage,
    router: ModelRouter,
    object_id: uuid.UUID,
) -> int:
    """(Re)build the chunks for one document. Returns the number of chunks stored."""
    stored = (
        await session.execute(
            select(StoredObject).where(
                StoredObject.id == object_id, StoredObject.deleted_at.is_(None)
            )
        )
    ).scalar_one_or_none()
    if stored is None or not is_ingestible(stored.content_type):
        return 0
    choice = router.embedding()
    if choice is None:
        logger.info("ingestion_skipped_no_embedding_model", object_id=str(object_id))
        return 0
    text = await extract_text(await storage.get(stored.storage_key), stored.content_type)
    chunks = chunk_text(text)
    await session.execute(delete(DocumentChunk).where(DocumentChunk.stored_object_id == object_id))
    for offset in range(0, len(chunks), EMBED_BATCH):
        batch = chunks[offset : offset + EMBED_BATCH]
        try:
            vectors = await choice.provider.embed(batch, model=choice.model)
        except ModelUnavailableError:
            logger.warning("ingestion_embedding_failed", object_id=str(object_id))
            raise
        for index, (content, vector) in enumerate(zip(batch, vectors, strict=True)):
            session.add(
                DocumentChunk(
                    tenant_id=ctx.tenant_id,
                    stored_object_id=object_id,
                    chunk_index=offset + index,
                    content=content,
                    embedding=vector,
                    embedding_model=choice.model,
                )
            )
    await session.flush()
    return len(chunks)


def ingest_handler(storage: ObjectStorage, router: ModelRouter) -> Any:
    async def handler(session: AsyncSession, ctx: TenantContext, payload: dict[str, Any]) -> None:
        await ingest_document(session, ctx, storage, router, uuid.UUID(str(payload["object_id"])))

    return handler
