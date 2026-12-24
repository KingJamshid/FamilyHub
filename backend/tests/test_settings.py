import pytest
from pydantic import SecretStr, ValidationError

from app.config.settings import AppEnv
from tests.conftest import make_settings

STRONG_SECRET = "x" * 48
REAL_DB = "postgresql+asyncpg://jarvis_app:real-password@db:5432/jarvis"


def test_cloud_models_disabled_by_default() -> None:
    assert make_settings().allow_cloud_models is False


def test_production_rejects_placeholder_jwt_secret() -> None:
    with pytest.raises(ValidationError, match="JWT_SECRET"):
        make_settings(
            app_env=AppEnv.PRODUCTION,
            database_url=SecretStr(REAL_DB),
            database_migration_url=SecretStr(REAL_DB),
        )


def test_production_rejects_placeholder_database_password() -> None:
    with pytest.raises(ValidationError, match="placeholder password"):
        make_settings(app_env=AppEnv.PRODUCTION, jwt_secret=SecretStr(STRONG_SECRET))


def test_production_accepts_real_configuration() -> None:
    settings = make_settings(
        app_env=AppEnv.PRODUCTION,
        jwt_secret=SecretStr(STRONG_SECRET),
        database_url=SecretStr(REAL_DB),
        database_migration_url=SecretStr(REAL_DB),
    )
    assert settings.is_production


def test_secrets_are_not_rendered_in_repr() -> None:
    settings = make_settings(jwt_secret=SecretStr("super-secret-value"))
    assert "super-secret-value" not in repr(settings)
