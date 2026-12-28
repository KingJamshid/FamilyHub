from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource

from app.config.settings import AppEnv, Settings
from app.main import create_app

# Port 1 on loopback refuses connections immediately, giving a deterministic
# "database unavailable" without needing PostgreSQL for unit tests.
UNREACHABLE_DB = "postgresql+asyncpg://jarvis_app:x@127.0.0.1:1/jarvis"


class IsolatedSettings(Settings):
    """Settings built only from explicit arguments: no `.env` file, no environment variables.

    Keeps unit tests deterministic on developer machines and in CI, where real values are set.
    """

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (init_settings,)


def make_settings(**overrides: Any) -> Settings:
    # Tests never start real WhatsApp bridge (Node.js) processes.
    overrides.setdefault("run_whatsapp_bridges", False)
    overrides.setdefault("web_app_dist", "none")  # tests opt in (test_web.py)
    return IsolatedSettings(**overrides)


@pytest.fixture
def offline_settings() -> Settings:
    return make_settings(
        app_env=AppEnv.TEST,
        log_json=True,
        database_url=SecretStr(UNREACHABLE_DB),
        database_migration_url=SecretStr(UNREACHABLE_DB),
        database_connect_timeout_seconds=1.0,
        ollama_base_url="http://127.0.0.1:1",
    )


@pytest.fixture
async def offline_app(offline_settings: Settings) -> AsyncIterator[FastAPI]:
    app = create_app(offline_settings, run_startup_checks=False)
    async with app.router.lifespan_context(app):
        yield app


@pytest.fixture
async def offline_client(offline_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=offline_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
