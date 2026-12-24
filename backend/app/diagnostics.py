"""Startup and readiness diagnostics.

Checks are reported as `[OK]` / `[FAIL]` / `[SKIP]` lines at startup (spec section 59)
and the critical subset backs the `/ready` endpoint.
"""

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

import httpx
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.config.settings import Settings

ALEMBIC_INI = Path(__file__).resolve().parent.parent / "alembic.ini"


class CheckStatus(StrEnum):
    OK = "OK"
    FAIL = "FAIL"
    SKIP = "SKIP"


@dataclass(frozen=True, slots=True)
class CheckResult:
    name: str
    status: CheckStatus
    detail: str = ""
    critical: bool = True


async def check_database(engine: AsyncEngine) -> CheckResult:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:
        return CheckResult("PostgreSQL", CheckStatus.FAIL, type(exc).__name__)
    return CheckResult("PostgreSQL", CheckStatus.OK)


async def check_database_role(engine: AsyncEngine) -> CheckResult:
    """The API role must never be able to bypass row-level security."""
    try:
        async with engine.connect() as conn:
            row = (
                await conn.execute(
                    text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user")
                )
            ).one()
    except Exception as exc:
        return CheckResult("Database role", CheckStatus.FAIL, type(exc).__name__)
    if row.rolsuper or row.rolbypassrls:
        return CheckResult("Database role", CheckStatus.FAIL, "API role is SUPERUSER or BYPASSRLS")
    return CheckResult("Database role", CheckStatus.OK, "no SUPERUSER, no BYPASSRLS")


def expected_migration_heads() -> set[str]:
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(ALEMBIC_INI.parent / "alembic"))
    return set(ScriptDirectory.from_config(config).get_heads())


async def check_migrations(engine: AsyncEngine) -> CheckResult:
    try:
        heads = expected_migration_heads()
    except Exception as exc:
        return CheckResult("Database migrations", CheckStatus.FAIL, type(exc).__name__)
    if not heads:
        return CheckResult("Database migrations", CheckStatus.SKIP, "no migrations defined yet")
    try:
        async with engine.connect() as conn:
            applied = set(
                (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalars()
            )
    except Exception as exc:
        return CheckResult("Database migrations", CheckStatus.FAIL, type(exc).__name__)
    if applied != heads:
        return CheckResult("Database migrations", CheckStatus.FAIL, "database is not at head")
    return CheckResult("Database migrations", CheckStatus.OK)


async def check_ollama(settings: Settings) -> CheckResult:
    # Non-critical: Jarvis runs without AI (chat explains that no model is available).
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            response = await client.get(f"{settings.ollama_base_url}/api/tags")
            response.raise_for_status()
    except httpx.HTTPError:
        return CheckResult("Ollama", CheckStatus.SKIP, "not reachable", critical=False)
    installed: set[str] = set()
    for model in response.json().get("models", []):
        name = str(model.get("name", ""))
        installed |= {name, name.removesuffix(":latest")}
    wanted = {
        "chat": settings.default_chat_model,
        "embedding": settings.default_embedding_model,
    }
    missing = [f"{k} model {v}" for k, v in wanted.items() if v and v not in installed]
    unset = [k for k, v in wanted.items() if not v]
    if missing:
        return CheckResult(
            "Ollama", CheckStatus.FAIL, "not pulled: " + ", ".join(missing), critical=False
        )
    if unset:
        return CheckResult(
            "Ollama",
            CheckStatus.SKIP,
            "no " + " or ".join(unset) + " model configured",
            critical=False,
        )
    return CheckResult(
        "Ollama",
        CheckStatus.OK,
        f"{settings.default_chat_model}, {settings.default_embedding_model}",
        critical=False,
    )


def check_encryption_key(settings: Settings) -> CheckResult:
    from app.integrations.secrets import SecretBox

    try:
        available = SecretBox.from_settings(settings).available
    except ValueError:
        return CheckResult(
            "Encryption key", CheckStatus.FAIL, "INTEGRATION_ENCRYPTION_KEYS is invalid"
        )
    if not available:
        return CheckResult(
            "Encryption key", CheckStatus.SKIP, "not set: connections disabled", critical=False
        )
    return CheckResult("Encryption key", CheckStatus.OK)


async def readiness_checks(engine: AsyncEngine) -> list[CheckResult]:
    return [await check_database(engine), await check_migrations(engine)]


async def startup_checks(settings: Settings, engine: AsyncEngine) -> list[CheckResult]:
    results = [CheckResult("Configuration", CheckStatus.OK, settings.app_env.value)]
    database = await check_database(engine)
    results.append(database)
    if database.status is CheckStatus.OK:
        results.append(await check_database_role(engine))
        results.append(await check_migrations(engine))
    results.append(await check_ollama(settings))
    results.append(check_encryption_key(settings))
    return results


def format_results(results: list[CheckResult]) -> str:
    lines = ["Jarvis startup checks", ""]
    for result in results:
        suffix = f" ({result.detail})" if result.detail else ""
        lines.append(f"[{result.status.value}] {result.name}{suffix}")
    return "\n".join(lines)
