"""Application configuration loaded from environment variables / `.env`.

All values come from configuration; nothing tenant-, model- or secret-specific is
hard-coded. Secrets are typed as `SecretStr` so they are never rendered in logs or reprs.
"""

from enum import StrEnum
from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_DEV_PLACEHOLDER = "change-me"


class AppEnv(StrEnum):
    DEVELOPMENT = "development"
    TEST = "test"
    PRODUCTION = "production"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: AppEnv = AppEnv.DEVELOPMENT
    app_name: str = "Jarvis"
    log_level: str = "INFO"
    log_json: bool = True

    # Normal API/worker traffic. Must be a NOSUPERUSER NOBYPASSRLS role.
    database_url: SecretStr = SecretStr(
        "postgresql+asyncpg://jarvis_app:change-me@localhost:5432/jarvis"
    )
    # Schema owner, used only by Alembic migrations and controlled admin tooling.
    database_migration_url: SecretStr = SecretStr(
        "postgresql+asyncpg://jarvis_owner:change-me@localhost:5432/jarvis"
    )
    database_pool_size: int = 10
    database_connect_timeout_seconds: float = 5.0

    jwt_secret: SecretStr = SecretStr(_DEV_PLACEHOLDER)
    access_token_ttl_seconds: int = 900
    refresh_token_ttl_seconds: int = 60 * 60 * 24 * 14
    # Browsers accept Secure cookies on http://localhost, so this stays on in development.
    cookie_secure: bool = True

    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:5173"])
    # Base URL of the web app, used to build invitation and pairing links.
    public_app_url: str = "http://localhost:5173"

    ollama_base_url: str = "http://localhost:11434"
    # Local models are configuration, never hard-coded. Empty means "not configured".
    default_chat_model: str | None = None
    default_reasoning_model: str | None = None
    default_embedding_model: str | None = None
    # Fixed by the database column (vector(768)); changing it needs a re-embedding migration.
    embedding_dimensions: int = 768
    ollama_timeout_seconds: float = 180.0
    # Background worker for document ingestion and other jobs (in-process for now).
    run_background_worker: bool = True

    # Cloud AI (Phase 5): the operator's master switch. Each family or business then adds
    # its own Anthropic key in Settings and decides what it is used for (ADR 0009).
    allow_cloud_models: bool = False

    storage_root: str = "./var/storage"

    # --- Integrations (Phase 4) ---
    # Fernet keys for credentials at rest, newest first, comma-separated (rotation).
    integration_encryption_keys: SecretStr = SecretStr("")
    # Google Programmable Search Engine (Custom Search JSON API). Empty = web search off.
    google_search_api_key: SecretStr = SecretStr("")
    google_search_engine_id: str = ""
    # Microsoft identity platform app (Outlook.com / Microsoft 365). Empty = not offered.
    microsoft_client_id: str = ""
    microsoft_client_secret: SecretStr = SecretStr("")
    # "consumers" for personal Outlook.com accounts, "common" for personal + work/school.
    microsoft_authority_tenant: str = "common"
    # Google OAuth client (Google Calendar). Empty = not offered.
    google_client_id: str = ""
    google_client_secret: SecretStr = SecretStr("")
    # Where Microsoft sends the user back after consent (the API's callback URL).
    public_api_url: str = "http://localhost:5173"

    # --- Voice (Phase 5; needs `uv sync --extra voice`) ---
    # faster-whisper model for speech-to-text, e.g. "base.en" or "small.en". Empty = off.
    voice_stt_model: str = "base.en"
    # Piper voice (.onnx) for spoken replies, e.g. ./var/voices/en_GB-alba-medium.onnx.
    voice_tts_model: str = ""
    voice_models_dir: str = "./var/whisper"
    # Other Piper voices families can choose from (Settings > Voice); see PREREQUISITES.
    voice_voices_dir: str = "./var/voices"
    voice_max_seconds: int = 120

    # MCP servers the operator allows (local programs or URLs); families can switch them
    # on. JSON list, see Documents/PREREQUISITES.md. Empty = none.
    mcp_servers_file: str = ""

    # --- Messaging and delivery (Phase 4b, ADR 0008) ---
    # Hard block (BUILD_SPEC §70.4): while false, nothing chargeable is ever sent.
    allow_paid_messages: bool = False
    # "off", "cloud" (official WhatsApp Cloud API) or "personal" (linked-device bridge).
    whatsapp_mode: Literal["off", "cloud", "personal"] = "off"
    # Jarvis's own WhatsApp number in international format, e.g. +447700900123.
    whatsapp_number: str = ""
    # Cloud API (WHATSAPP_MODE=cloud): from the Meta developer app's WhatsApp settings.
    whatsapp_cloud_token: SecretStr = SecretStr("")
    whatsapp_phone_number_id: str = ""
    # Signs Meta's webhook calls (App settings > Basic > App secret).
    whatsapp_app_secret: SecretStr = SecretStr("")
    # Any long random string; entered in Meta's webhook settings to prove the URL is ours.
    whatsapp_verify_token: SecretStr = SecretStr("")
    whatsapp_graph_version: str = "v21.0"
    # Linked-device bridge (WHATSAPP_MODE=personal): scripts/whatsapp-bridge, local only.
    whatsapp_bridge_url: str = "http://127.0.0.1:3010"
    whatsapp_bridge_secret: SecretStr = SecretStr("")
    # Web Push (VAPID). Generate with scripts/setup.ps1. Empty = push notifications off.
    vapid_private_key: SecretStr = SecretStr("")
    vapid_public_key: str = ""
    vapid_subject: str = "mailto:jarvis@localhost"
    # Email delivery (any SMTP account Jarvis may send from). Empty host = email off.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: SecretStr = SecretStr("")
    smtp_from: str = ""

    @field_validator(
        "default_chat_model", "default_reasoning_model", "default_embedding_model", mode="before"
    )
    @classmethod
    def _blank_is_unset(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @property
    def is_production(self) -> bool:
        return self.app_env is AppEnv.PRODUCTION

    @model_validator(mode="after")
    def _reject_placeholder_secrets_in_production(self) -> Self:
        if not self.is_production:
            return self
        if self.jwt_secret.get_secret_value() in ("", _DEV_PLACEHOLDER):
            raise ValueError("JWT_SECRET must be set to a strong value in production")
        if len(self.jwt_secret.get_secret_value()) < 32:
            raise ValueError("JWT_SECRET must be at least 32 characters in production")
        for name in ("database_url", "database_migration_url"):
            value: SecretStr = getattr(self, name)
            if f":{_DEV_PLACEHOLDER}@" in value.get_secret_value():
                raise ValueError(f"{name.upper()} still uses the placeholder password")
        if not self.integration_encryption_keys.get_secret_value():
            raise ValueError("INTEGRATION_ENCRYPTION_KEYS must be set in production")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
