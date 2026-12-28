"""Document ingestion: extract text, chunk, embed, store (BUILD_SPEC §15).

Runs as a background job in the uploader's tenant context, so the chunks inherit the
document's vault visibility. Supports plain text, Markdown, CSV, JSON, HTML, PDF, Word
(.docx) and Excel (.xlsx). Office files are zip archives, so their expanded size and the
number of rows read are capped (a small file can't expand into gigabytes).
"""

import asyncio
import io
import pathlib
import uuid
import zipfile
from typing import Any

import docx
import openpyxl
import structlog
from bs4 import BeautifulSoup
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
MAX_CHUNKS = 600  # about 100 pages: long policy booklets are what families keep
EMBED_BATCH = 16
TEXT_TYPES = ("text/plain", "text/markdown", "text/csv", "application/json")
HTML_TYPE = "text/html"
PDF_TYPE = "application/pdf"
DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
SUPPORTED = (*TEXT_TYPES, HTML_TYPE, PDF_TYPE, DOCX_TYPE, XLSX_TYPE)
MAX_EXPANDED_BYTES = 50 * 1024 * 1024
MAX_SHEET_ROWS = 5000
MAX_TEXT_CHARS = CHUNK_CHARS * MAX_CHUNKS


class UnreadableDocumentError(Exception):
    pass


_BY_EXTENSION = {
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".csv": "text/csv",
    ".json": "application/json",
    ".html": HTML_TYPE,
    ".htm": HTML_TYPE,
    ".pdf": PDF_TYPE,
    ".docx": DOCX_TYPE,
    ".xlsx": XLSX_TYPE,
}


def effective_type(content_type: str, filename: str = "") -> str:
    """The upload's declared type, or one from its extension when the browser sent a
    generic one (Windows often uploads .md files as application/octet-stream)."""
    kind = content_type.split(";")[0].strip().lower()
    if kind in SUPPORTED:
        return kind
    return _BY_EXTENSION.get(pathlib.PurePath(filename.lower()).suffix, kind)


def is_ingestible(content_type: str, filename: str = "") -> bool:
    return effective_type(content_type, filename) in SUPPORTED


def _check_zip(data: bytes) -> None:
    """Refuse archives that would expand far beyond their size (zip bombs)."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if sum(info.file_size for info in archive.infolist()) > MAX_EXPANDED_BYTES:
                raise UnreadableDocumentError("The file expands to more than 50 MB.")
    except zipfile.BadZipFile as exc:
        raise UnreadableDocumentError("The file isn't a valid Office document.") from exc


def _docx_text(data: bytes) -> str:
    _check_zip(data)
    document = docx.Document(io.BytesIO(data))
    parts = [p.text for p in document.paragraphs if p.text.strip()]
    for table in document.tables:
        for row in table.rows:
            parts.append(" | ".join(cell.text.strip() for cell in row.cells))
    return "\n".join(parts)


def _xlsx_text(data: bytes) -> str:
    _check_zip(data)
    workbook = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    lines: list[str] = []
    try:
        for sheet in workbook.worksheets:
            lines.append(f"Sheet: {sheet.title}")
            for count, row in enumerate(sheet.iter_rows(values_only=True)):
                if count >= MAX_SHEET_ROWS:
                    break
                cells = [str(v) for v in row if v is not None]
                if cells:
                    lines.append(" | ".join(cells))
    finally:
        workbook.close()
    return "\n".join(lines)


def _html_text(data: bytes) -> str:
    soup = BeautifulSoup(data.decode("utf-8", errors="replace"), "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    return soup.get_text(" ")


def _pdf_text(data: bytes) -> str:
    reader = PdfReader(io.BytesIO(data))
    return "\n".join(page.extract_text() or "" for page in reader.pages)


async def extract_text(data: bytes, content_type: str) -> str:
    kind = content_type.split(";")[0].strip()
    readers = {
        PDF_TYPE: _pdf_text,
        DOCX_TYPE: _docx_text,
        XLSX_TYPE: _xlsx_text,
        HTML_TYPE: _html_text,
    }
    reader = readers.get(kind)
    if reader is None:
        return data.decode("utf-8", errors="replace")[:MAX_TEXT_CHARS]
    try:
        return (await asyncio.to_thread(reader, data))[:MAX_TEXT_CHARS]
    except UnreadableDocumentError:
        raise
    except Exception as exc:  # malformed files raise all sorts of errors
        raise UnreadableDocumentError("The file couldn't be read.") from exc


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
    if stored is None or not is_ingestible(stored.content_type, stored.filename):
        return 0
    try:
        text = await extract_text(
            await storage.get(stored.storage_key),
            effective_type(stored.content_type, stored.filename),
        )
    except UnreadableDocumentError as exc:
        logger.warning("ingestion_unreadable", object_id=str(object_id), reason=str(exc))
        return 0
    chunks = chunk_text(text)
    await session.execute(delete(DocumentChunk).where(DocumentChunk.stored_object_id == object_id))
    # Without an embedding model (or if it's down) passages are still stored: keyword
    # search finds them, and meaning-based search works once they're embedded.
    choice = router.embedding()
    for offset in range(0, len(chunks), EMBED_BATCH):
        batch = chunks[offset : offset + EMBED_BATCH]
        vectors: list[list[float] | None] = [None] * len(batch)
        if choice is not None:
            try:
                vectors = list(await choice.provider.embed(batch, model=choice.model))
            except ModelUnavailableError:
                logger.warning("ingestion_embedding_failed", object_id=str(object_id))
                choice = None  # keep going without embeddings
        for index, (content, vector) in enumerate(zip(batch, vectors, strict=True)):
            session.add(
                DocumentChunk(
                    tenant_id=ctx.tenant_id,
                    stored_object_id=object_id,
                    chunk_index=offset + index,
                    content=content,
                    embedding=vector,
                    embedding_model=choice.model if (choice and vector is not None) else None,
                )
            )
    await session.flush()
    return len(chunks)


def ingest_handler(storage: ObjectStorage, router: ModelRouter) -> Any:
    async def handler(session: AsyncSession, ctx: TenantContext, payload: dict[str, Any]) -> None:
        await ingest_document(session, ctx, storage, router, uuid.UUID(str(payload["object_id"])))

    return handler
