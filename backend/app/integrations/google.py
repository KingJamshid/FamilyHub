"""Google sign-in and the Google Calendar API (BUILD_SPEC §22).

Same model as Microsoft: OAuth 2.0 authorization code with PKCE and a confidential client.
The `state` is sealed with SecretBox, carries the member, session, PKCE verifier, expiry
*and the provider*, so a state issued for another provider is refused. Tokens are stored
encrypted in the member's private connection and refreshed server-side. Event text is
external, untrusted content.
"""

import base64
import hashlib
import secrets
import time
import uuid
from dataclasses import dataclass
from typing import Any, cast
from urllib.parse import quote, urlencode

import httpx
from cryptography.fernet import InvalidToken
from sqlalchemy import select

from app.api.errors import AppError
from app.config.settings import Settings
from app.database.entities import IntegrationConnection
from app.integrations.oauth_apps import OAuthApp, app_for
from app.integrations.secrets import SecretBox, SecretMismatchError
from app.tenancy.context import TenantContext
from app.tenancy.transactions import tenant_transaction

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 - an endpoint, not a secret
USERINFO_URL = "https://openidconnect.googleapis.com/v1/userinfo"
CALENDAR_API = "https://www.googleapis.com/calendar/v3"
SCOPES = (
    "openid",
    "email",
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/calendar.readonly",
)
STATE_TTL_SECONDS = 600
CALLBACK_PATH = "/api/v1/integrations/google/callback"
PROVIDER = "google"

# Tests inject a mock transport here; production uses the real network.
transport_override: httpx.AsyncBaseTransport | None = None

_STATE_TENANT = uuid.UUID(int=0)
_STATE_CONNECTION = uuid.UUID(int=2)  # distinct from Microsoft's


class GoogleError(AppError):
    status_code = 502
    code = "GOOGLE_ERROR"
    message = "Google couldn't complete that request."


class NotConfiguredError(AppError):
    status_code = 503
    code = "GOOGLE_NOT_CONFIGURED"
    message = "Google sign-in isn't set up on this server yet."


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=15.0, transport=transport_override)


def redirect_uri(settings: Settings) -> str:
    return f"{settings.public_api_url.rstrip('/')}{CALLBACK_PATH}"


def authorization_url(
    settings: Settings, box: SecretBox, ctx: TenantContext, app: OAuthApp | None
) -> str:
    if app is None:
        raise NotConfiguredError
    verifier = secrets.token_urlsafe(64)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    )
    state = box.seal(
        _STATE_TENANT,
        _STATE_CONNECTION,
        {
            "provider": PROVIDER,
            "tenant": str(ctx.tenant_id),
            "membership": str(ctx.membership_id),
            "user": str(ctx.user_id),
            "session": str(ctx.session_id),
            "verifier": verifier,
            "exp": int(time.time()) + STATE_TTL_SECONDS,
        },
    ).decode()
    query = urlencode(
        {
            "client_id": app.client_id,
            "response_type": "code",
            "redirect_uri": redirect_uri(settings),
            "scope": " ".join(SCOPES),
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "access_type": "offline",  # a refresh token
            "prompt": "consent select_account",
        }
    )
    return f"{AUTH_URL}?{query}"


@dataclass(frozen=True, slots=True)
class SignInState:
    tenant_id: uuid.UUID
    membership_id: uuid.UUID
    user_id: uuid.UUID
    session_id: uuid.UUID
    verifier: str


def read_state(box: SecretBox, state: str) -> SignInState | None:
    try:
        data = box.open(_STATE_TENANT, _STATE_CONNECTION, state.encode())
    except (SecretMismatchError, InvalidToken, ValueError):
        return None
    if data.get("provider") != PROVIDER or int(data.get("exp", 0)) < time.time():
        return None
    return SignInState(
        uuid.UUID(data["tenant"]),
        uuid.UUID(data["membership"]),
        uuid.UUID(data["user"]),
        uuid.UUID(data["session"]),
        str(data["verifier"]),
    )


def _token_record(payload: dict[str, Any], previous_refresh: str | None = None) -> dict[str, Any]:
    if "access_token" not in payload:
        raise GoogleError
    return {
        "access_token": payload["access_token"],
        "refresh_token": payload.get("refresh_token") or previous_refresh,
        "expires_at": int(time.time()) + int(payload.get("expires_in", 3600)) - 60,
    }


async def exchange_code(
    settings: Settings, app: OAuthApp, code: str, verifier: str
) -> dict[str, Any]:
    async with _client() as client:
        response = await client.post(
            TOKEN_URL,
            data={
                "client_id": app.client_id,
                "client_secret": app.client_secret,
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri(settings),
                "code_verifier": verifier,
            },
        )
    if response.status_code >= 400:
        raise GoogleError
    record = _token_record(response.json())
    if not record["refresh_token"]:
        raise GoogleError("Google didn't allow offline access. Please try again.")
    return record


async def account_email(access_token: str) -> str:
    async with _client() as client:
        response = await client.get(
            USERINFO_URL, headers={"Authorization": f"Bearer {access_token}"}
        )
    if response.status_code >= 400:
        raise GoogleError
    return str(response.json().get("email") or "Google account")


def obj(value: Any) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def objects(value: Any) -> list[dict[str, Any]]:
    return [obj(v) for v in cast(list[Any], value)] if isinstance(value, list) else []


def calendar_path(calendar_id: str, *rest: str) -> str:
    """URL path with every id escaped (ids can contain '@' and '#')."""
    return "/".join(["/calendars", quote(calendar_id, safe=""), *(quote(r, safe="") for r in rest)])


class GoogleClient:
    """Calendar API calls for one member's connection, refreshing tokens when needed."""

    def __init__(
        self,
        settings: Settings,
        box: SecretBox,
        ctx: TenantContext,
        engine: Any,
        connection_id: uuid.UUID,
    ) -> None:
        self._settings, self._box, self._ctx = settings, box, ctx
        self._engine, self._connection_id = engine, connection_id

    async def _access_token(self) -> str:
        async with tenant_transaction(self._engine, self._ctx) as session:
            connection = (
                await session.execute(
                    select(IntegrationConnection)
                    .where(
                        IntegrationConnection.id == self._connection_id,
                        IntegrationConnection.tenant_id == self._ctx.tenant_id,
                        IntegrationConnection.visibility == "family_shared",
                        IntegrationConnection.kind == "google",
                        IntegrationConnection.status.in_(("active", "error")),
                    )
                    .with_for_update()  # one refresh at a time
                )
            ).scalar_one_or_none()
            if connection is None or connection.secret_ciphertext is None:
                raise GoogleError("The Google account isn't connected.")
            try:
                tokens = self._box.open(
                    self._ctx.tenant_id, connection.id, connection.secret_ciphertext
                )
            except SecretMismatchError as exc:
                raise GoogleError("The Google connection needs to be set up again.") from exc
            if int(tokens.get("expires_at", 0)) > time.time():
                return str(tokens["access_token"])
            app = await app_for(session, self._ctx, self._settings, self._box, "google")
            if app is None:
                raise GoogleError("Google sign-in isn't set up for this family any more.")
            async with _client() as client:
                response = await client.post(
                    TOKEN_URL,
                    data={
                        "client_id": app.client_id,
                        "client_secret": app.client_secret,
                        "grant_type": "refresh_token",
                        "refresh_token": tokens.get("refresh_token", ""),
                    },
                )
            if response.status_code < 400:
                fresh = _token_record(response.json(), tokens.get("refresh_token"))
                connection.secret_ciphertext = self._box.seal(
                    self._ctx.tenant_id, connection.id, fresh
                )
                connection.status, connection.last_error = "active", None
                return str(fresh["access_token"])
            # Commit the error status (raising inside would roll it back), then fail.
            connection.status = "error"
            connection.last_error = "Google sign-in expired. Reconnect your Google account."
        raise GoogleError("Google sign-in expired. Reconnect your Google account.")

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
    ) -> Any:
        token = await self._access_token()
        async with _client() as client:
            response = await client.request(
                method,
                f"{CALENDAR_API}{path}",
                params=params,
                json=body,
                headers={"Authorization": f"Bearer {token}"},
            )
        if response.status_code == 404:
            raise GoogleError("That event wasn't found in Google Calendar.")
        if response.status_code >= 400:
            raise GoogleError(f"Google Calendar returned {response.status_code}.")
        return response.json() if response.content else None


async def calendars(access_token: str) -> list[dict[str, str]]:
    """The member's calendars at sign-in: [{id, name, primary}] (writable ones only)."""
    async with _client() as client:
        response = await client.get(
            f"{CALENDAR_API}/users/me/calendarList",
            params={"minAccessRole": "writer"},
            headers={"Authorization": f"Bearer {access_token}"},
        )
    if response.status_code >= 400:
        raise GoogleError
    found = [
        {
            "id": str(c.get("id", "")),
            "name": str(c.get("summaryOverride") or c.get("summary") or "Google"),
            "primary": "yes" if c.get("primary") else "",
        }
        for c in objects(obj(response.json()).get("items"))
        if c.get("id")
    ]
    found.sort(key=lambda c: c["primary"] != "yes")
    return found
