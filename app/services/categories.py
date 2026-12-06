"""Application services for reading a user's categories."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import AppUser, Category


async def get_active_categories_for_user(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    telegram_id: int,
) -> list[Category]:
    """Return active categories for an active Telegram user, ordered by ID."""

    statement = (
        select(Category)
        .join(AppUser, Category.user_id == AppUser.id)
        .where(
            AppUser.telegram_id == telegram_id,
            AppUser.is_deleted.is_(False),
            Category.deleted_at.is_(None),
        )
        .order_by(Category.id)
    )

    async with session_factory() as session:
        result = await session.scalars(statement)
        return list(result.all())


async def get_active_category_for_user(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    telegram_id: int,
    category_id: int,
) -> Category | None:
    """Return one active category only when it belongs to this active user."""

    statement = (
        select(Category)
        .join(AppUser, Category.user_id == AppUser.id)
        .where(
            AppUser.telegram_id == telegram_id,
            AppUser.is_deleted.is_(False),
            Category.id == category_id,
            Category.deleted_at.is_(None),
        )
    )

    async with session_factory() as session:
        return await session.scalar(statement)
