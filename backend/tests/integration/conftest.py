"""Fixtures for tests that run against a real PostgreSQL test database.

The database is migrated down to base and back up to head once per test session (which
also exercises the downgrade path). The API under test connects as the restricted
`jarvis_app` role, exactly as in production; the owner role is used only for setup,
truncation and schema introspection.
"""

import asyncio
import secrets
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from alembic.config import Config
from fastapi import FastAPI
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from alembic import command
from app.config.settings import AppEnv, Settings
from app.database.base import Base
from app.main import create_app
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
    async with owner_engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {', '.join(tables)} RESTART IDENTITY CASCADE"))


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
    )


@pytest.fixture(scope="session")
async def app(settings: Settings, migrated: None) -> AsyncIterator[FastAPI]:
    application = create_app(settings, run_startup_checks=False)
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
