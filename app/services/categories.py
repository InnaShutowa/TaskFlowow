"""Application services for reading a user's categories."""

import logging

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import AppUser, Category


logger = logging.getLogger(__name__)


class CategoryAlreadyExistsError(Exception):
    """Raised when an active category with the same normalized name exists."""


class ActiveUserNotFoundError(Exception):
    """Raised when the Telegram user has no active application account."""


class InvalidCategoryNameError(ValueError):
    """Raised when a category name is empty after normalization."""


def normalize_category_name(name: str) -> tuple[str, str]:
    """Collapse Unicode whitespace and build a case-insensitive uniqueness key."""

    normalized_name = " ".join(name.split())
    if not normalized_name:
        raise InvalidCategoryNameError("Category name cannot be empty")
    return normalized_name, normalized_name.casefold()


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


async def create_category_for_user(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    telegram_id: int,
    name: str,
) -> int:
    """Create an active category for the Telegram user and return its ID."""

    normalized_name, name_key = normalize_category_name(name)
    session = session_factory()
    try:
        async with session.begin():
            user_id = await session.scalar(
                select(AppUser.id).where(
                    AppUser.telegram_id == telegram_id,
                    AppUser.is_deleted.is_(False),
                )
            )
            if user_id is None:
                raise ActiveUserNotFoundError(
                    f"No active application user for Telegram ID {telegram_id}"
                )

            statement = (
                insert(Category)
                .values(
                    user_id=user_id,
                    name=normalized_name,
                    name_key=name_key,
                    is_system=False,
                )
                .on_conflict_do_nothing(
                    index_elements=[Category.user_id, Category.name_key],
                    index_where=Category.deleted_at.is_(None),
                )
                .returning(Category.id)
            )
            category_id = await session.scalar(statement)
            if category_id is None:
                raise CategoryAlreadyExistsError(normalized_name)
            return category_id
    except (
        ActiveUserNotFoundError,
        CategoryAlreadyExistsError,
        InvalidCategoryNameError,
    ):
        raise
    except Exception:
        logger.exception("Failed to create category for Telegram user %s", telegram_id)
        raise
    finally:
        await session.close()
