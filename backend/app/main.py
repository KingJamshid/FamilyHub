import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path

import structlog
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.routing import Route
from starlette.types import Receive, Scope, Send

from app.api import websocket
from app.api.errors import PermissionDeniedError, error_body, register_error_handlers
from app.api.routes import (
    access_tokens,
    auth,
    cards,
    chat,
    confirmations,
    files,
    health,
    inbox,
    integrations,
    mcp,
    messaging,
    onboarding,
    plan,
    reminders,
    roles,
    screens,
    tasks,
    tenants,
    vaults,
    voice,
    webhooks,
    whatsapp_setup,
)
from app.api.routes import ai as ai_routes  # `ai` is create_app's parameter
from app.audit.service import record_detached
from app.config.settings import Settings, get_settings
from app.database.engine import create_engine
from app.diagnostics import format_results, startup_checks
from app.files.cards import CARD_JOB, card_handler
from app.files.service import FILES_JOB, files_handler
from app.inbox.service import INBOX_JOB, scan_handler
from app.mcp_server import JarvisMcp
from app.messaging.base import MessagingChannel
from app.messaging.bridges import Bridges, Channels
from app.models.services import AIServices, build_ai_services
from app.observability.logging import configure_logging
from app.observability.middleware import RequestIdMiddleware
from app.planning import share
from app.reminders.service import REMINDER_JOB, reminder_handler
from app.scheduler.worker import stop as stop_worker
from app.scheduler.worker import worker_loop
from app.tenancy.catalogue import P
from app.tenancy.context import TenantContext
from app.tools.base import ToolContext
from app.tools.calendar import ListEventsArgs, list_events
from app.vault.ingestion import INGEST_JOB, ingest_handler
from app.vault.storage import LocalFileStorage
from app.web import default_dist, serve_web_app

logger = structlog.get_logger(__name__)

API_V1_PREFIX = "/api/v1"


async def calendar_text(app: FastAPI, ctx: TenantContext, day: date) -> str:
    """Today's events for the morning briefing: the same view as the calendar tool."""
    if not ctx.has(P.CALENDAR_READ):
        return ""
    tool_ctx = ToolContext(app.state.engine, ctx, app.state.settings, app.state.ai.secrets)
    result = await list_events(tool_ctx, ListEventsArgs(start_date=day, days=1))
    return result.content


class _McpEndpoint:
    """An ASGI app (not a request handler), so MCP can stream its own responses."""

    def __init__(self, app: FastAPI) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self._app.state.mcp_server.asgi(scope, receive, send)


def create_app(
    settings: Settings | None = None,
    *,
    run_startup_checks: bool = True,
    ai: AIServices | None = None,
    channels: dict[str, MessagingChannel] | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, json=settings.log_json)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        app.state.settings = settings
        app.state.engine = create_engine(settings)
        app.state.storage = LocalFileStorage(settings.storage_root)
        app.state.ai = ai or build_ai_services(settings)
        # Each family's WhatsApp number runs as its own bridge; `channels` (tests) are
        # shared by every family.
        bridges = Bridges(settings, app.state.ai.secrets)
        app.state.channels = Channels(bridges, channels)
        share.channels_provider = lambda: app.state.channels
        if settings.run_whatsapp_bridges:
            await bridges.load(app.state.engine)
        if run_startup_checks:
            results = await startup_checks(settings, app.state.engine)
            logger.info("startup_checks", report=format_results(results))
        worker = None
        if settings.run_background_worker:
            handlers = {
                INGEST_JOB: ingest_handler(app.state.storage, app.state.ai.router),
                INBOX_JOB: scan_handler(app.state.engine, settings, lambda: app.state.ai),
                FILES_JOB: files_handler(app.state.engine, app.state.storage),
                CARD_JOB: card_handler(settings, lambda: app.state.ai, app.state.storage),
                REMINDER_JOB: reminder_handler(
                    app.state.engine,
                    settings,
                    lambda: app.state.channels,
                    calendar_today=lambda ctx, day: calendar_text(app, ctx, day),
                ),
            }
            worker = asyncio.create_task(worker_loop(app.state.engine, handlers))
        jarvis_mcp = JarvisMcp(app)
        app.state.mcp_server = jarvis_mcp
        await jarvis_mcp.start()
        try:
            yield
        finally:
            await stop_worker(worker)
            await webhooks.drain()  # let in-flight WhatsApp messages finish
            bridges.stop_all()
            await jarvis_mcp.stop()
            await app.state.engine.dispose()

    app = FastAPI(
        title=settings.app_name,
        version="0.1.0",
        lifespan=lifespan,
        # Interactive docs are a development convenience only.
        docs_url=None if settings.is_production else "/docs",
        redoc_url=None,
        openapi_url=None if settings.is_production else "/openapi.json",
    )
    register_error_handlers(app)
    app.add_exception_handler(PermissionDeniedError, _permission_denied_handler)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "X-Request-Id"],
    )
    app.add_middleware(RequestIdMiddleware)

    app.include_router(health.router)
    for module in (
        auth,
        onboarding,
        tenants,
        roles,
        tasks,
        vaults,
        cards,
        chat,
        ai_routes,
        access_tokens,
        confirmations,
        files,
        inbox,
        integrations,
        mcp,
        messaging,
        plan,
        screens,
        reminders,
        voice,
        webhooks,
        whatsapp_setup,
    ):
        app.include_router(module.router, prefix=API_V1_PREFIX)
    app.include_router(websocket.router)

    # Jarvis's own tools for other AI apps, with a personal access token (app/mcp_server.py).
    app.router.routes.append(Route("/mcp", _McpEndpoint(app), methods=["GET", "POST", "DELETE"]))
    # Last: the built web app, so one address serves everything (app/web.py).
    if settings.web_app_dist != "none":
        dist = Path(settings.web_app_dist) if settings.web_app_dist else default_dist()
        serve_web_app(app, dist)
    return app


async def _permission_denied_handler(request: Request, exc: Exception) -> JSONResponse:
    """Audit every denial (in its own transaction, as the request's is rolled back)."""
    assert isinstance(exc, PermissionDeniedError)  # noqa: S101 - registered for this type only
    ctx = getattr(request.state, "tenant_context", None)
    if isinstance(ctx, TenantContext):
        await record_detached(
            request.app.state.engine,
            ctx,
            "permission.denied",
            metadata={"method": request.method, "path": request.url.path},
        )
    return JSONResponse(status_code=exc.status_code, content=error_body(exc.code, exc.message))
