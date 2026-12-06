"""SQLAlchemy async engine and session lifecycle management."""

from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import Settings


@dataclass(slots=True)
class Database:
    """Own the async engine, its session factory, and engine shutdown."""

    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]
    _closed: bool = field(default=False, init=False, repr=False)

    async def close(self) -> None:
        """Dispose of the engine's connection pool; safe to call more than once."""

        if self._closed:
            return
        await self.engine.dispose()
        self._closed = True


def create_database(settings: Settings) -> Database:
    """Build database resources without opening a connection to PostgreSQL."""

    engine = create_async_engine(
        settings.database_url.get_secret_value(),
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout_seconds,
        pool_recycle=settings.db_pool_recycle_seconds,
        connect_args={"timeout": settings.db_connect_timeout_seconds},
    )
    session_factory = async_sessionmaker(
        bind=engine,
        class_=AsyncSession,
        expire_on_commit=False,
    )
    return Database(engine=engine, session_factory=session_factory)
