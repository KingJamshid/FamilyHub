"""FastAPI dependencies: settings, database transaction, authenticated user and tenant.

Each request gets exactly one transaction (scope="function": committed before the
response is sent, so a client never sees success for a write that failed to commit).
The user comes from the bearer token; the tenant comes from the server-side session and
is re-validated against the database on every request.
"""

from collections.abc import AsyncIterator
from typing import Annotated

import structlog
from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.api.errors import AuthenticationError
from app.auth import service as auth_service
from app.config.settings import Settings
from app.database.session import transaction
from app.tenancy.context import (
    TenantContext,
    TenantNotSelectedError,
    UserContext,
    resolve_tenant_context,
)
from app.vault.storage import ObjectStorage


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_engine(request: Request) -> AsyncEngine:
    return request.app.state.engine


def get_storage(request: Request) -> ObjectStorage:
    return request.app.state.storage


def request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


async def db_session(request: Request) -> AsyncIterator[AsyncSession]:
    async with transaction(get_engine(request)) as session:
        yield session


SettingsDep = Annotated[Settings, Depends(get_settings)]
EngineDep = Annotated[AsyncEngine, Depends(get_engine)]
StorageDep = Annotated[ObjectStorage, Depends(get_storage)]
DbSession = Annotated[AsyncSession, Depends(db_session, scope="function")]


def _bearer_token(request: Request) -> str:
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise AuthenticationError
    return token.strip()


async def current_user(request: Request, session: DbSession, settings: SettingsDep) -> UserContext:
    user = await auth_service.authenticate(
        session, settings, _bearer_token(request), request_id(request)
    )
    structlog.contextvars.bind_contextvars(user_id=str(user.user_id))
    return user


CurrentUser = Annotated[UserContext, Depends(current_user, scope="function")]


async def current_tenant(request: Request, session: DbSession, user: CurrentUser) -> TenantContext:
    ctx = await resolve_tenant_context(session, user, user.active_tenant_id)
    if ctx is None:
        raise TenantNotSelectedError
    # Kept for the denial-audit error handler; never read for authorisation decisions.
    request.state.tenant_context = ctx
    structlog.contextvars.bind_contextvars(tenant_id=str(ctx.tenant_id))
    return ctx


CurrentTenant = Annotated[TenantContext, Depends(current_tenant, scope="function")]
