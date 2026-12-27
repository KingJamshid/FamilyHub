"""Phase 5 document handling: Word, Excel and HTML files, keyword (full-text) search that
works without an embedding model, hybrid ranking, and protection against zip bombs."""

import io
import uuid
import zipfile

import docx
import httpx
import openpyxl
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

from app.models.fake import FakeLLM
from app.scheduler.worker import run_once
from app.vault.ingestion import (
    DOCX_TYPE,
    INGEST_JOB,
    XLSX_TYPE,
    UnreadableDocumentError,
    effective_type,
    extract_text,
    ingest_handler,
)
from tests.integration.conftest import owner_count
from tests.integration.world import Actor, World


async def _ingest(app: FastAPI, engine: AsyncEngine) -> None:
    handlers = {INGEST_JOB: ingest_handler(app.state.storage, app.state.ai.router)}
    while await run_once(engine, handlers):
        pass


async def _upload(
    client: httpx.AsyncClient,
    actor: Actor,
    vault_id: uuid.UUID,
    name: str,
    data: bytes,
    kind: str,
) -> str:
    response = await client.post(
        f"/api/v1/vaults/{vault_id}/objects",
        files={"file": (name, data, kind)},
        headers=actor.headers,
    )
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


async def _context_for(client: httpx.AsyncClient, actor: Actor, llm: FakeLLM, question: str) -> str:
    response = await client.post("/api/v1/chat", json={"content": question}, headers=actor.headers)
    assert response.status_code == 200, response.text
    return llm.last_context_text


def _word(text: str) -> bytes:
    document = docx.Document()
    document.add_paragraph(text)
    table = document.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "Policy number"
    table.rows[0].cells[1].text = "HX-99812"
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _excel() -> bytes:
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    assert sheet is not None
    sheet.title = "Budget"
    sheet.append(["Item", "Cost"])
    sheet.append(["Trampoline", 349])
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


async def test_word_excel_and_html_become_searchable(
    world: World, app: FastAPI, app_engine: AsyncEngine, fake_llm: FakeLLM
) -> None:
    family = world.a.tenant_vault_id
    async with world.client() as client:
        await _upload(
            client,
            world.alice,
            family,
            "insurance.docx",
            _word("Home insurance renews in May."),
            DOCX_TYPE,
        )
        await _upload(client, world.alice, family, "budget.xlsx", _excel(), XLSX_TYPE)
        await _upload(
            client,
            world.alice,
            family,
            "club.html",
            b"<html><script>steal()</script><body><h1>Swimming club</h1>"
            b"Sessions on Thursdays</body></html>",
            "text/html",
        )
        # Windows often uploads .md as a generic type; the extension still works.
        await _upload(
            client,
            world.alice,
            family,
            "notes.md",
            b"# Notes\nThe plumber is Gareth.",
            "application/octet-stream",
        )
        await _ingest(app, app_engine)
        insurance = await _context_for(
            client, world.bob, fake_llm, "What is the insurance policy number?"
        )
        budget = await _context_for(client, world.bob, fake_llm, "How much was the trampoline?")
        club = await _context_for(client, world.bob, fake_llm, "When are swimming club sessions?")
        plumber = await _context_for(client, world.bob, fake_llm, "Who is the plumber?")
    assert "Policy number | HX-99812" in insurance
    assert "Trampoline | 349" in budget
    assert "Sessions on Thursdays" in club and "steal()" not in club
    assert "The plumber is Gareth" in plumber


async def test_keyword_search_works_without_an_embedding_model(
    world: World,
    app: FastAPI,
    app_engine: AsyncEngine,
    fake_llm: FakeLLM,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    router = app.state.ai.router
    monkeypatch.setattr(router, "_embedding_model", None)  # no embedding model configured
    async with world.client() as client:
        await _upload(
            client,
            world.alice,
            world.a.tenant_vault_id,
            "boiler.txt",
            b"The boiler service is booked with Northgate Heating.",
            "text/plain",
        )
        await _ingest(app, app_engine)
        found = await _context_for(client, world.bob, fake_llm, "Who services the boiler?")
        # Keyword search still honours vault permissions: frank is in another family.
        other = await _context_for(client, world.frank, fake_llm, "Who services the boiler?")
    assert "Northgate Heating" in found
    assert "Northgate" not in other


async def test_private_documents_stay_private_in_keyword_search(
    world: World, app: FastAPI, app_engine: AsyncEngine, fake_llm: FakeLLM
) -> None:
    async with world.client() as client:
        await _upload(
            client,
            world.alice,
            world.personal_vaults["alice"],
            "gift.txt",
            b"Anniversary gift: the pottery workshop voucher.",
            "text/plain",
        )
        await _ingest(app, app_engine)
        bob = await _context_for(client, world.bob, fake_llm, "pottery workshop voucher")
        alice = await _context_for(client, world.alice, fake_llm, "pottery workshop voucher")
    assert "pottery" not in bob
    assert "pottery workshop voucher" in alice


async def test_zip_bombs_and_broken_files_are_refused(
    world: World, app: FastAPI, app_engine: AsyncEngine, owner_engine: AsyncEngine
) -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", b"0" * (51 * 1024 * 1024))
    bomb = buffer.getvalue()
    assert len(bomb) < 1024 * 1024  # small on disk
    with pytest.raises(UnreadableDocumentError, match="50 MB"):
        await extract_text(bomb, DOCX_TYPE)
    with pytest.raises(UnreadableDocumentError):
        await extract_text(b"not a zip at all", XLSX_TYPE)
    async with world.client() as client:
        bomb_id = await _upload(
            client, world.alice, world.a.tenant_vault_id, "bomb.docx", bomb, DOCX_TYPE
        )
        await _ingest(app, app_engine)  # the job finishes; nothing is stored
    chunks = await owner_count(owner_engine, "document_chunks", "stored_object_id = :i", i=bomb_id)
    assert chunks == 0


def test_effective_type() -> None:
    assert effective_type("application/octet-stream", "Notes.MD") == "text/markdown"
    assert effective_type("text/plain; charset=utf-8", "x.docx") == "text/plain"
    assert effective_type("", "report.docx") == DOCX_TYPE
    assert effective_type("image/png", "photo.png") == "image/png"
