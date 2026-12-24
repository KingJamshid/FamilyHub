"""Encryption of integration credentials at rest (BUILD_SPEC §30, §21).

OAuth refresh tokens, API keys and capability URLs (e.g. private iCal links) are stored
only as ciphertext. Keys come from configuration (`INTEGRATION_ENCRYPTION_KEYS`, newest
first, comma-separated, for rotation); production would source them from a secrets
manager via the same interface.

Each payload is bound to its tenant and connection: the plaintext includes both IDs and
decryption verifies them, so ciphertext copied to another tenant's row is useless.
Secrets are never returned to the browser.
"""

import json
import uuid
from typing import Any

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from app.api.errors import AppError
from app.config.settings import Settings


class EncryptionUnavailableError(AppError):
    status_code = 503
    code = "ENCRYPTION_NOT_CONFIGURED"
    message = "Connections need INTEGRATION_ENCRYPTION_KEYS to be configured on the server."


class SecretMismatchError(Exception):
    """Ciphertext doesn't belong to this tenant/connection, or can't be decrypted."""


def generate_key() -> str:
    return Fernet.generate_key().decode()


class SecretBox:
    def __init__(self, keys: list[str]) -> None:
        self._fernet = MultiFernet([Fernet(k.encode()) for k in keys]) if keys else None

    @classmethod
    def from_settings(cls, settings: Settings) -> "SecretBox":
        raw = settings.integration_encryption_keys.get_secret_value()
        return cls([k.strip() for k in raw.split(",") if k.strip()])

    @property
    def available(self) -> bool:
        return self._fernet is not None

    def _require(self) -> MultiFernet:
        if self._fernet is None:
            raise EncryptionUnavailableError
        return self._fernet

    def seal(self, tenant_id: uuid.UUID, connection_id: uuid.UUID, secret: dict[str, Any]) -> bytes:
        envelope = {"t": str(tenant_id), "c": str(connection_id), "s": secret}
        return self._require().encrypt(json.dumps(envelope).encode())

    def open(self, tenant_id: uuid.UUID, connection_id: uuid.UUID, token: bytes) -> dict[str, Any]:
        try:
            envelope = json.loads(self._require().decrypt(token))
        except (InvalidToken, ValueError) as exc:
            raise SecretMismatchError from exc
        if envelope.get("t") != str(tenant_id) or envelope.get("c") != str(connection_id):
            raise SecretMismatchError
        secret: dict[str, Any] = envelope["s"]
        return secret
