"""Access tokens (short-lived JWT) and refresh tokens (opaque, single-use).

The access token identifies only the user and session. It deliberately carries no tenant:
the active tenant lives on the server-side session and is re-validated per request.
"""

import hashlib
import hmac
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import jwt

from app.api.errors import AuthenticationError
from app.config.settings import Settings

ISSUER = "jarvis"
AUDIENCE = "jarvis-api"
ALGORITHM = "HS256"
TOKEN_TYPE = "access"  # noqa: S105 - JWT "typ" claim value, not a secret


@dataclass(frozen=True, slots=True)
class AccessClaims:
    user_id: uuid.UUID
    session_id: uuid.UUID


def create_access_token(settings: Settings, *, user_id: uuid.UUID, session_id: uuid.UUID) -> str:
    now = datetime.now(UTC)
    payload = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": str(user_id),
        "sid": str(session_id),
        "typ": TOKEN_TYPE,
        "iat": now,
        "exp": now + timedelta(seconds=settings.access_token_ttl_seconds),
        "jti": secrets.token_hex(8),
    }
    # PyJWT's key type references optional cryptography types pyright can't resolve.
    return jwt.encode(  # pyright: ignore[reportUnknownMemberType]
        payload, settings.jwt_secret.get_secret_value(), algorithm=ALGORITHM
    )


def decode_access_token(settings: Settings, token: str) -> AccessClaims:
    try:
        payload = jwt.decode(  # pyright: ignore[reportUnknownMemberType]
            token,
            settings.jwt_secret.get_secret_value(),
            algorithms=[ALGORITHM],  # never accept "none" or a client-chosen algorithm
            audience=AUDIENCE,
            issuer=ISSUER,
            options={"require": ["exp", "iat", "sub", "sid", "typ"]},
        )
        if payload.get("typ") != TOKEN_TYPE:
            raise AuthenticationError
        return AccessClaims(user_id=uuid.UUID(payload["sub"]), session_id=uuid.UUID(payload["sid"]))
    except (jwt.PyJWTError, ValueError, KeyError) as exc:
        raise AuthenticationError from exc


def new_refresh_token() -> str:
    return secrets.token_urlsafe(32)


def hash_refresh_token(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def keyed_hash(settings: Settings, value: str) -> bytes:
    """HMAC-SHA256 with the server secret: short codes can't be brute-forced from a DB copy."""
    key = settings.jwt_secret.get_secret_value().encode()
    return hmac.new(key, value.encode(), hashlib.sha256).digest()


def hash_identifier(settings: Settings, identifier: str) -> bytes:
    """Keyed hash of a login identifier, used for throttling without storing it."""
    key = settings.jwt_secret.get_secret_value().encode()
    return hmac.new(key, identifier.strip().lower().encode(), hashlib.sha256).digest()
