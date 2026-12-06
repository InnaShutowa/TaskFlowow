"""Application services for reading a user's categories."""

import logging
from datetime import datetime, timezone
from enum import Enum

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import AppUser, Category, Task


logger = logging.getLogger(__name__)


class CategoryAlreadyExistsError(Exception):
    """Raised when an active category with the same normalized name exists."""


class ActiveUserNotFoundError(Exception):
    """Raised when the Telegram user has no active application account."""


class InvalidCategoryNameError(ValueError):
    """Raised when a category name is empty after normalization."""


class CategoryDeletionResult(str, Enum):
    DELETED = "deleted"
    HAS_ACTIVE_TASKS = "has_active_tasks"
    NOT_AVAILABLE = "not_available"
    SYSTEM_CATEGORY = "system_category"


class SystemCategoryNotFoundError(RuntimeError):
    """Raised when the user's active system category cannot be found."""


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
        .order_by(Category.is_system.asc(),
            Category.id.asc())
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


async def delete_category_if_empty(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    telegram_id: int,
    category_id: int,
) -> CategoryDeletionResult:
    """Soft-delete an owned category if it has no active tasks."""

    session = session_factory()
    try:
        async with session.begin():
            user_id, category = await _lock_owned_active_category(
                session, telegram_id=telegram_id, category_id=category_id
            )
            if category is None:
                return CategoryDeletionResult.NOT_AVAILABLE
            if category.is_system:
                return CategoryDeletionResult.SYSTEM_CATEGORY

            has_tasks = await session.scalar(
                select(Task.id)
                .where(
                    Task.user_id == user_id,
                    Task.category_id == category.id,
                    Task.deleted_at.is_(None),
                )
                .limit(1)
            )
            if has_tasks is not None:
                return CategoryDeletionResult.HAS_ACTIVE_TASKS

            category.deleted_at = datetime.now(timezone.utc)
        logger.info(
            "Deleted empty category %s for Telegram user %s", category_id, telegram_id
        )
        return CategoryDeletionResult.DELETED
    except Exception:
        logger.exception(
            "Failed to delete empty category %s for Telegram user %s",
            category_id,
            telegram_id,
        )
        raise
    finally:
        await session.close()


async def resolve_category_with_tasks(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    telegram_id: int,
    category_id: int,
    action: str,
) -> CategoryDeletionResult:
    """Resolve a category with active tasks atomically by moving or soft-deleting them."""

    if action not in {"move", "delete"}:
        raise ValueError("Unsupported category deletion action")

    session = session_factory()
    try:
        async with session.begin():
            user_id, category = await _lock_owned_active_category(
                session, telegram_id=telegram_id, category_id=category_id
            )
            if category is None:
                return CategoryDeletionResult.NOT_AVAILABLE
            if category.is_system:
                return CategoryDeletionResult.SYSTEM_CATEGORY

            now = datetime.now(timezone.utc)
            task_filter = (
                Task.user_id == user_id,
                Task.category_id == category.id,
                Task.deleted_at.is_(None),
            )
            if action == "move":
                other_id = await session.scalar(
                    select(Category.id).where(
                        Category.user_id == user_id,
                        Category.is_system.is_(True),
                        Category.deleted_at.is_(None),
                    )
                )
                if other_id is None:
                    raise SystemCategoryNotFoundError(
                        f"No active system category for Telegram user {telegram_id}"
                    )
                await session.execute(
                    update(Task).where(*task_filter).values(category_id=other_id)
                )
            else:
                await session.execute(
                    update(Task).where(*task_filter).values(deleted_at=now)
                )
            category.deleted_at = now
        logger.info(
            "Resolved category %s deletion with action %s for Telegram user %s",
            category_id,
            action,
            telegram_id,
        )
        return CategoryDeletionResult.DELETED
    except Exception:
        logger.exception(
            "Failed to resolve category %s deletion for Telegram user %s",
            category_id,
            telegram_id,
        )
        raise
    finally:
        await session.close()


async def _lock_owned_active_category(
    session: AsyncSession,
    *,
    telegram_id: int,
    category_id: int,
) -> tuple[int | None, Category | None]:
    result = await session.execute(
        select(AppUser.id, Category)
        .join(Category, Category.user_id == AppUser.id)
        .where(
            AppUser.telegram_id == telegram_id,
            AppUser.is_deleted.is_(False),
            Category.id == category_id,
            Category.deleted_at.is_(None),
        )
        .with_for_update(of=Category)
    )
    row = result.first()
    if row is None:
        return None, None
    return row[0], row[1]
