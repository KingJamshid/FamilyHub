"""The family's file share mirrored into a vault (app/files), with a local folder standing
in for the network share."""

import os
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

from app.files import service as files
from app.models.fake import FakeLLM
from app.scheduler.worker import run_once
from app.vault.ingestion import INGEST_JOB, ingest_handler
from tests.integration.world import World

MOT = "# Mercedes\n\nMOT due 6 January 2027 at Halfords Woking. Booking ref HW-4471."
POLICY = "Spindrift insurance with Esure. Policy number P0005698062. Renews 14 January 2027."


@pytest.fixture
def share(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A folder that stands in for \\\\synology\\...: the path checks are tested separately."""
    (tmp_path / "Cars").mkdir()
    (tmp_path / "Household").mkdir()
    (tmp_path / "Cars" / "Mercedes.md").write_text(MOT, encoding="utf-8")
    (tmp_path / "Household" / "Spindrift insurance.txt").write_text(POLICY, encoding="utf-8")
    (tmp_path / "Household" / "~$lock.docx").write_bytes(b"lock")  # Office lock file
    (tmp_path / ".hidden.md").write_text("secret", encoding="utf-8")
    (tmp_path / "Household" / "photo.jpg").write_bytes(b"\xff\xd8 not readable")
    real = files.clean_path

    def local(value: str) -> tuple[str, str]:
        if value.startswith("\\\\"):
            return real(value)
        return value, value.casefold()

    monkeypatch.setattr(files, "clean_path", local)
    return tmp_path


async def _run_jobs(app: FastAPI, engine: AsyncEngine) -> None:
    handlers = {
        files.FILES_JOB: files.files_handler(engine, app.state.storage),
        INGEST_JOB: ingest_handler(app.state.storage, app.state.ai.router),
    }
    while await run_once(engine, handlers):
        pass


async def _status(client: httpx.AsyncClient, headers: dict[str, str]) -> dict[str, object]:
    return (await client.get("/api/v1/files/share", headers=headers)).json()


async def _vault_files(client: httpx.AsyncClient, world: World, vault_id: str) -> list[str]:
    response = await client.get(f"/api/v1/vaults/{vault_id}/objects", headers=world.dan.headers)
    assert response.status_code == 200, response.text
    return sorted(o["filename"] for o in response.json())


async def test_the_share_is_mirrored_and_searchable(
    world: World, app: FastAPI, app_engine: AsyncEngine, fake_llm: FakeLLM, share: Path
) -> None:
    async with world.client() as client:
        adult = await client.put(
            "/api/v1/files/share", json={"path": str(share)}, headers=world.bob.headers
        )
        child = await client.put(
            "/api/v1/files/share", json={"path": str(share)}, headers=world.dan.headers
        )
        missing = await client.put(
            "/api/v1/files/share", json={"path": str(share / "nope")}, headers=world.alice.headers
        )
        set_up = await client.put(
            "/api/v1/files/share", json={"path": str(share)}, headers=world.alice.headers
        )
        # Another family can't take the same folder.
        taken = await client.put(
            "/api/v1/files/share", json={"path": str(share)}, headers=world.frank.headers
        )
        await _run_jobs(app, app_engine)
        first = await _status(client, world.bob.headers)
        vault_id = str(set_up.json()["share"]["vault_id"])
        listed = await _vault_files(client, world, vault_id)
        # Everyone in the family can search it (children included); it's read-only here.
        await client.post(
            "/api/v1/chat",
            json={"content": "What's the Spindrift insurance policy number?"},
            headers=world.dan.headers,
        )
        dans_context = fake_llm.last_context_text
        upload = await client.post(
            f"/api/v1/vaults/{vault_id}/objects",
            files={"file": ("x.txt", b"hello", "text/plain")},
            headers=world.alice.headers,
        )
        elsewhere = await client.get(
            f"/api/v1/vaults/{vault_id}/objects", headers=world.frank.headers
        )

        # Change one file, delete another, add a third: the next sync follows.
        (share / "Cars" / "Mercedes.md").write_text(MOT + "\nNew tyres fitted.", encoding="utf-8")
        mtime = (share / "Cars" / "Mercedes.md").stat().st_mtime_ns + 5_000_000_000
        os.utime(share / "Cars" / "Mercedes.md", ns=(mtime, mtime))
        (share / "Household" / "Spindrift insurance.txt").unlink()
        (share / "Household" / "Bins.md").write_text("Bins go out Monday night.", encoding="utf-8")
        again = await client.post("/api/v1/files/share/sync", headers=world.bob.headers)
        await _run_jobs(app, app_engine)
        second = await _status(client, world.alice.headers)
        after = await _vault_files(client, world, vault_id)
        await client.post(
            "/api/v1/chat",
            json={"content": "What's the Spindrift insurance policy number?"},
            headers=world.alice.headers,
        )
        gone_context = fake_llm.last_context_text
        removed = await client.delete("/api/v1/files/share", headers=world.alice.headers)
        none = await _status(client, world.alice.headers)

    assert adult.status_code == child.status_code == 403  # owners and admins only
    assert missing.status_code == 400 and "can't open that folder" in missing.text
    assert set_up.status_code == 200, set_up.text
    assert taken.status_code == 400 and "already connected to another family" in taken.text
    assert first["share"]["file_count"] == 2  # type: ignore[index]
    assert first["share"]["skipped_count"] == 1  # the photo (hidden and lock files aren't counted)  # type: ignore[index]
    assert listed == ["Cars/Mercedes.md", "Household/Spindrift insurance.txt"]
    assert "P0005698062" in dans_context
    assert upload.status_code == 403  # files are managed on the share
    assert elsewhere.status_code in (403, 404)
    assert again.status_code == 202
    assert after == ["Cars/Mercedes.md", "Household/Bins.md"]
    assert second["share"]["file_count"] == 2  # type: ignore[index]
    assert "P0005698062" not in gone_context  # deleted from the share: gone from Jarvis
    assert removed.status_code == 204 and none["share"] is None
