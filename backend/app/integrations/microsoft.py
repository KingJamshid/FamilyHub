"""Microsoft identity platform + Graph: Outlook.com, Hotmail, Microsoft 365 (BUILD_SPEC §21-22).

Sign-in: OAuth 2.0 authorization code flow with PKCE, using a confidential client.
* The `state` parameter is encrypted (SecretBox) and carries the member, session, PKCE
  verifier and expiry, so the browser can neither read nor forge it, and no extra table
  is needed. The callback re-validates that session and membership.
* Tokens are stored only as ciphertext in the member's private connection and are never
  returned to the browser. Access tokens are refreshed server-side when they expire.

All Graph content (emails, event text) is external and untrusted.
"""

import base64
import hashlib
import json
import secrets
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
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

GRAPH = "https://graph.microsoft.com/v1.0"
# Ask Graph for ids that don't change when an email is moved to another folder.
IMMUTABLE_IDS = 'IdType="ImmutableId"'


def outlook_link(web_link: str | None, message_id: str) -> str | None:
    """A link that opens the email in today's Outlook on the web.

    Graph's `webLink` is the old "owa/?ItemID=" form, which current Outlook.com often
    answers with "moved or deleted". The read deep link works for personal
    (outlook.live.com) and work or school (outlook.office.com) mailboxes."""
    if not web_link:
        return None
    host = (
        "outlook.live.com/mail/0" if "outlook.live.com" in web_link else "outlook.office.com/mail"
    )
    return f"https://{host}/deeplink/read/{quote(message_id, safe='')}"


SCOPES = (
    "offline_access",
    "openid",
    "email",
    "User.Read",
    "Mail.ReadWrite",
    "Mail.Send",
    "Calendars.ReadWrite",
)
STATE_TTL_SECONDS = 600
CALLBACK_PATH = "/api/v1/integrations/microsoft/callback"

# Tests inject a mock transport here; production uses the real network.
transport_override: httpx.AsyncBaseTransport | None = None


class MicrosoftError(AppError):
    status_code = 502
    code = "MICROSOFT_ERROR"
    message = "Microsoft couldn't complete that request."


class NotConfiguredError(AppError):
    status_code = 503
    code = "MICROSOFT_NOT_CONFIGURED"
    message = "Microsoft sign-in isn't set up on this server yet."


def _client(timeout: float = 15.0) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=timeout, transport=transport_override)


def _authority(settings: Settings) -> str:
    return f"https://login.microsoftonline.com/{settings.microsoft_authority_tenant}/oauth2/v2.0"


def redirect_uri(settings: Settings) -> str:
    return f"{settings.public_api_url.rstrip('/')}{CALLBACK_PATH}"


# --- Sign-in ------------------------------------------------------------------------

_STATE_TENANT = uuid.UUID(int=0)  # state isn't tied to a stored connection yet
_STATE_CONNECTION = uuid.UUID(int=1)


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
            "response_mode": "query",
            "scope": " ".join(SCOPES),
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "prompt": "select_account",
        }
    )
    return f"{_authority(settings)}/authorize?{query}"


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
    if int(data.get("exp", 0)) < time.time():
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
        raise MicrosoftError
    return {
        "access_token": payload["access_token"],
        # Microsoft may or may not rotate the refresh token; keep the old one if not.
        "refresh_token": payload.get("refresh_token") or previous_refresh,
        "expires_at": int(time.time()) + int(payload.get("expires_in", 3600)) - 60,
        "scope": payload.get("scope", ""),
    }


async def exchange_code(
    settings: Settings, app: OAuthApp, code: str, verifier: str
) -> dict[str, Any]:
    async with _client() as client:
        response = await client.post(
            f"{_authority(settings)}/token",
            data={
                "client_id": app.client_id,
                "client_secret": app.client_secret,
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri(settings),
                "code_verifier": verifier,
                "scope": " ".join(SCOPES),
            },
        )
    if response.status_code >= 400:
        raise MicrosoftError
    return _token_record(response.json())


async def account_email(access_token: str) -> str:
    async with _client() as client:
        response = await client.get(
            f"{GRAPH}/me", headers={"Authorization": f"Bearer {access_token}"}
        )
    if response.status_code >= 400:
        raise MicrosoftError
    me = response.json()
    return str(me.get("mail") or me.get("userPrincipalName") or "Microsoft account")


# --- Authorised Graph calls ---------------------------------------------------------


class GraphClient:
    """Graph calls for one member's connection, refreshing tokens when needed."""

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
                        IntegrationConnection.kind == "microsoft",
                        IntegrationConnection.status.in_(("active", "error")),
                    )
                    .with_for_update()  # one refresh at a time
                )
            ).scalar_one_or_none()
            if connection is None or connection.secret_ciphertext is None:
                raise MicrosoftError("The Microsoft account isn't connected.")
            try:
                tokens = self._box.open(
                    self._ctx.tenant_id, connection.id, connection.secret_ciphertext
                )
            except SecretMismatchError as exc:
                raise MicrosoftError("The Microsoft connection needs to be set up again.") from exc
            if int(tokens.get("expires_at", 0)) > time.time():
                return str(tokens["access_token"])
            app = await app_for(session, self._ctx, self._settings, self._box, "microsoft")
            if app is None:
                raise MicrosoftError("Outlook sign-in isn't set up for this family any more.")
            async with _client() as client:
                response = await client.post(
                    f"{_authority(self._settings)}/token",
                    data={
                        "client_id": app.client_id,
                        "client_secret": app.client_secret,
                        "grant_type": "refresh_token",
                        "refresh_token": tokens.get("refresh_token", ""),
                        "scope": " ".join(SCOPES),
                    },
                )
            if response.status_code < 400:
                fresh = _token_record(response.json(), tokens.get("refresh_token"))
                connection.secret_ciphertext = self._box.seal(
                    self._ctx.tenant_id, connection.id, fresh
                )
                connection.status, connection.last_error = "active", None
                return str(fresh["access_token"])
            # Commit the error status (raising here would roll it back), then fail.
            connection.status = "error"
            connection.last_error = "Sign-in expired. Reconnect your Microsoft account."
        raise MicrosoftError("Sign-in expired. Reconnect your Microsoft account.")

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        token = await self._access_token()
        async with _client() as client:
            response = await client.request(
                method,
                f"{GRAPH}{path}",
                params=params,
                content=json.dumps(body) if body is not None else None,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                    **(headers or {}),
                },
            )
        if response.status_code == 404:
            raise MicrosoftError("Microsoft couldn't find that item.")
        if response.status_code == 400 and method in ("PATCH", "DELETE"):
            # Most often an id that isn't one Microsoft gave (a made-up one).
            raise MicrosoftError("Microsoft didn't recognise that item's id.")
        if response.status_code >= 400:
            raise MicrosoftError
        return response.json() if response.content else None


def obj(value: Any) -> dict[str, Any]:
    """A JSON object from Graph, typed (missing or non-object values become {})."""
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def objects(value: Any) -> list[dict[str, Any]]:
    """A JSON array of objects from Graph, typed."""
    items = cast(list[Any], value) if isinstance(value, list) else []
    return [obj(item) for item in items]


def window(start: datetime, days: int) -> tuple[str, str]:
    end = start + timedelta(days=days)
    return start.astimezone(UTC).isoformat(), end.astimezone(UTC).isoformat()
