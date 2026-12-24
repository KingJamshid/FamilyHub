"""Async SQLAlchemy engine construction.

The engine is created once per process by the application factory and stored on
`app.state`; there is no module-level global engine or session.
"""

from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.config.settings import Settings


def create_engine(settings: Settings, *, migration_role: bool = False) -> AsyncEngine:
    url = (
        settings.database_migration_url if migration_role else settings.database_url
    ).get_secret_value()
    return create_async_engine(
        url,
        pool_size=settings.database_pool_size,
        pool_pre_ping=True,
        connect_args={"timeout": settings.database_connect_timeout_seconds},
    )
