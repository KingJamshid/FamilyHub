"""Each family's own Microsoft and Google app registrations (set on the Connections page).

Outlook and Google sign-in need an app registration: a client ID and secret. A family's
owner or an admin enters theirs on the Connections page; it's sealed to the tenant and
the secret is never returned. If a family has none, the server's (MICROSOFT_* / GOOGLE_*
in .env) is used, if any. One family's app is never used for another's sign-in.
"""

from dataclasses import dataclass
from typing import Literal

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError, PermissionDeniedError
from app.audit.service import record
from app.config.settings import Settings
from app.database.entities import TenantOAuthApp
from app.integrations.secrets import SecretBox, SecretMismatchError
from app.tenancy.catalogue import P
from app.tenancy.context import TenantContext
from app.tenancy.permissions import require

Provider = Literal["microsoft", "google"]
PROVIDERS: tuple[Provider, ...] = ("microsoft", "google")


class InvalidSignInAppError(AppError):
    code = "INVALID_SIGN_IN_APP"
    message = "Those app details couldn't be used."


@dataclass(frozen=True, slots=True)
class OAuthApp:
    client_id: str
    client_secret: str
    source: Literal["family", "server"]


def server_app(settings: Settings, provider: str) -> OAuthApp | None:
    if provider == "microsoft":
        client_id, secret = settings.microsoft_client_id, settings.microsoft_client_secret
    else:
        client_id, secret = settings.google_client_id, settings.google_client_secret
    value = secret.get_secret_value()
    return OAuthApp(client_id, value, "server") if client_id and value else None


async def _row(session: AsyncSession, ctx: TenantContext, provider: str) -> TenantOAuthApp | None:
    return (
        await session.execute(
            select(TenantOAuthApp).where(
                TenantOAuthApp.tenant_id == ctx.tenant_id, TenantOAuthApp.provider == provider
            )
        )
    ).scalar_one_or_none()


async def app_for(
    session: AsyncSession, ctx: TenantContext, settings: Settings, box: SecretBox, provider: str
) -> OAuthApp | None:
    """The family's own app, else the server's, else None (sign-in isn't set up)."""
    row = await _row(session, ctx, provider)
    if row is not None:
        try:
            secret = str(box.open(row.tenant_id, row.id, row.secret_ciphertext)["client_secret"])
            return OAuthApp(row.client_id, secret, "family")
        except SecretMismatchError:
            pass
    return server_app(settings, provider)


def _can_manage(ctx: TenantContext) -> None:
    if ctx.is_child:
        raise PermissionDeniedError
    require(ctx, P.ADMIN_INTEGRATIONS)


async def family_row(
    session: AsyncSession, ctx: TenantContext, provider: str
) -> TenantOAuthApp | None:
    return await _row(session, ctx, provider)


async def save(
    session: AsyncSession,
    ctx: TenantContext,
    box: SecretBox,
    provider: Provider,
    client_id: str,
    client_secret: str | None,
) -> TenantOAuthApp:
    """Add or change the family's app. Leave the secret out to keep the current one."""
    _can_manage(ctx)
    row = await _row(session, ctx, provider)
    secret = (client_secret or "").strip()
    if row is None and not secret:
        raise InvalidSignInAppError("Enter the client secret too.")
    if row is None:
        row = TenantOAuthApp(
            tenant_id=ctx.tenant_id,
            provider=provider,
            client_id=client_id.strip(),
            secret_ciphertext=b"",
            set_by_membership_id=ctx.membership_id,
        )
        session.add(row)
        await session.flush()  # the id the seal is bound to
    row.client_id = client_id.strip()
    row.set_by_membership_id = ctx.membership_id
    if secret:
        row.secret_ciphertext = box.seal(ctx.tenant_id, row.id, {"client_secret": secret})
    await record(
        session,
        ctx,
        "integrations.app_set",
        resource_type="tenant",
        resource_id=ctx.tenant_id,
        metadata={"provider": provider},
    )
    await session.flush()
    return row


async def remove(session: AsyncSession, ctx: TenantContext, provider: Provider) -> None:
    _can_manage(ctx)
    await session.execute(
        delete(TenantOAuthApp).where(
            TenantOAuthApp.tenant_id == ctx.tenant_id, TenantOAuthApp.provider == provider
        )
    )
    await record(
        session,
        ctx,
        "integrations.app_removed",
        resource_type="tenant",
        resource_id=ctx.tenant_id,
        metadata={"provider": provider},
    )
