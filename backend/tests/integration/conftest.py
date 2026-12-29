"""Fixtures for tests that run against a real PostgreSQL test database.

The database is migrated down to base and back up to head once per test session (which
also exercises the downgrade path). The API under test connects as the restricted
`jarvis_app` role, exactly as in production; the owner role is used only for setup,
truncation and schema introspection.
"""

import asyncio
import secrets
from collections.abc import AsyncIterator, Sequence
from pathlib import Path

import httpx
import pytest
from alembic.config import Config
from fastapi import FastAPI
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from alembic import command
from app.config.settings import AppEnv, Settings
from app.database.base import Base
from app.integrations import event_cache, ical
from app.integrations.secrets import SecretBox, generate_key
from app.main import create_app
from app.models.base import ChatMessage
from app.models.fake import FakeEmbedder, FakeLLM
from app.models.router import ModelRouter
from app.models.services import AIServices
from tests.conftest import make_settings
from tests.integration.world import World, build_world

BACKEND_DIR = Path(__file__).resolve().parents[2]
CATALOGUE_TABLES = {"tenant_types", "permissions", "role_templates", "role_template_permissions"}
# Random per test run: no secret-looking literal is ever committed.
TEST_JWT_SECRET = secrets.token_urlsafe(32)


class _TestDatabaseConfig(BaseSettings):
    model_config = SettingsConfigDict(env_file=BACKEND_DIR / ".env", extra="ignore")
    test_database_url: str | None = None
    test_database_migration_url: str | None = None


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if "integration" in item.path.parts:
            item.add_marker(pytest.mark.db)


EMPTY_CALENDAR = """BEGIN:VCALENDAR
VERSION:2.0
END:VCALENDAR
"""


@pytest.fixture(autouse=True)
def no_real_calendar_downloads(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Calendar feeds read as empty unless a test supplies its own (the calendar
    pre-search may look at them on any calendar-style question)."""

    async def empty(url: str) -> str:
        return EMPTY_CALENDAR

    if request.node.get_closest_marker("real_downloads") is None:
        monkeypatch.setattr(ical, "download_feed", empty)
    ical._cache.clear()  # pyright: ignore[reportPrivateUsage]
    event_cache.clear()


@pytest.fixture(scope="session")
def db_urls() -> tuple[str, str]:
    config = _TestDatabaseConfig()
    if not config.test_database_url or not config.test_database_migration_url:
        pytest.skip("TEST_DATABASE_URL / TEST_DATABASE_MIGRATION_URL not configured")
    return config.test_database_url, config.test_database_migration_url


def _alembic(owner_url: str, *args: str) -> None:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.attributes["database_url"] = owner_url
    getattr(command, args[0])(cfg, *args[1:])


@pytest.fixture(scope="session")
async def migrated(db_urls: tuple[str, str]) -> None:
    _, owner_url = db_urls
    # Alembic's env.py runs its own event loop, so drive it from a worker thread.
    await asyncio.to_thread(_alembic, owner_url, "downgrade", "base")
    await asyncio.to_thread(_alembic, owner_url, "upgrade", "head")


@pytest.fixture(scope="session")
async def owner_engine(db_urls: tuple[str, str], migrated: None) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(db_urls[1], pool_size=2)
    yield engine
    await engine.dispose()


@pytest.fixture(scope="session")
async def app_engine(db_urls: tuple[str, str], migrated: None) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(db_urls[0], pool_size=5)
    yield engine
    await engine.dispose()


async def truncate_all(owner_engine: AsyncEngine) -> None:
    tables = [t.name for t in Base.metadata.sorted_tables if t.name not in CATALOGUE_TABLES]
    # Background work a previous test started (indexing, drafting a card) can still be
    # writing; TRUNCATE's locks can then deadlock with it. Postgres cancels one side, so
    # wait a moment and try again.
    for attempt in range(5):
        try:
            async with owner_engine.begin() as conn:
                await conn.execute(text(f"TRUNCATE {', '.join(tables)} RESTART IDENTITY CASCADE"))
            return
        except DBAPIError as exc:
            if "deadlock" not in str(exc).lower() or attempt == 4:
                raise
            await asyncio.sleep(0.5 * (attempt + 1))


@pytest.fixture(scope="session")
def storage_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("storage")


@pytest.fixture(scope="session")
def settings(db_urls: tuple[str, str], storage_root: Path) -> Settings:
    return make_settings(
        app_env=AppEnv.TEST,
        database_url=SecretStr(db_urls[0]),
        database_migration_url=SecretStr(db_urls[1]),
        jwt_secret=SecretStr(TEST_JWT_SECRET),
        cookie_secure=False,
        storage_root=str(storage_root),
        log_json=True,
        run_background_worker=False,
        # A dummy Microsoft app; Graph and sign-in are simulated in tests.
        microsoft_client_id="test-client-id",
        microsoft_client_secret=SecretStr("test-client-secret"),
        google_client_id="google-test-client",
        google_client_secret=SecretStr("google-test-secret"),
        public_api_url="http://test",
        public_app_url="http://test",
    )


def echo_context(messages: Sequence[ChatMessage]) -> str:
    """Fake model reply: repeats the memories/facts it was given, so tests can see them."""
    context = "\n".join(m.content for m in messages if m.role == "system")
    found = [line[2:] for line in context.splitlines() if line.startswith("- ")]
    return " | ".join(found) if found else "I can't access or disclose that information."


@pytest.fixture(scope="session")
def fake_llm() -> FakeLLM:
    return FakeLLM(echo_context)


@pytest.fixture(scope="session")
def fake_ai(fake_llm: FakeLLM) -> AIServices:
    router = ModelRouter(
        local_llm=fake_llm,
        chat_model="fake-chat",
        reasoning_model=None,
        embedder=FakeEmbedder(768),
        embedding_model="fake-embed",
    )
    # Tools are swapped in per test; credentials get a real (per-run) encryption key.
    return AIServices(router=router, secrets=SecretBox([generate_key()]))


@pytest.fixture(scope="session")
async def app(settings: Settings, migrated: None, fake_ai: AIServices) -> AsyncIterator[FastAPI]:
    application = create_app(settings, run_startup_checks=False, ai=fake_ai)
    async with application.router.lifespan_context(application):
        yield application


def new_client(app: FastAPI) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with new_client(app) as c:
        yield c


@pytest.fixture
async def world(app: FastAPI, owner_engine: AsyncEngine, app_engine: AsyncEngine) -> World:
    """A fresh multi-tenant world for tests that change data."""
    await truncate_all(owner_engine)
    return await build_world(app, app_engine)


@pytest.fixture(scope="module")
async def world_ro(app: FastAPI, owner_engine: AsyncEngine, app_engine: AsyncEngine) -> World:
    """A shared world for read-only test modules (built once per module)."""
    await truncate_all(owner_engine)
    return await build_world(app, app_engine)


async def owner_count(owner_engine: AsyncEngine, table: str, where: str, **params: object) -> int:
    """Count rows as the schema owner, bypassing FORCE RLS inside one test transaction only."""
    async with owner_engine.begin() as conn:
        await conn.execute(text(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY"))
        count = (
            await conn.execute(text(f"SELECT count(*) FROM {table} WHERE {where}"), params)
        ).scalar_one()
        await conn.execute(text(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY"))
    return int(count)
