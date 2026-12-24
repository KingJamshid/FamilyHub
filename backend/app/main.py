from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.errors import register_error_handlers
from app.api.routes import health
from app.config.settings import Settings, get_settings
from app.database.engine import create_engine
from app.diagnostics import format_results, startup_checks
from app.observability.logging import configure_logging
from app.observability.middleware import RequestIdMiddleware

logger = structlog.get_logger(__name__)

API_V1_PREFIX = "/api/v1"


def create_app(settings: Settings | None = None, *, run_startup_checks: bool = True) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level, json=settings.log_json)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        app.state.settings = settings
        app.state.engine = create_engine(settings)
        if run_startup_checks:
            results = await startup_checks(settings, app.state.engine)
            logger.info("startup_checks", report=format_results(results))
        try:
            yield
        finally:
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
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "X-Request-Id"],
    )
    app.add_middleware(RequestIdMiddleware)

    app.include_router(health.router)
    return app
