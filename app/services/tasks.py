"""Application service for creating user tasks."""

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import AppUser, Category, Task


logger = logging.getLogger(__name__)


class ActiveTaskUserNotFoundError(Exception):
    """Raised when the Telegram user has no active application account."""


class ActiveTaskCategoryNotFoundError(Exception):
    """Raised when the category is not active or does not belong to the user."""


class InvalidTaskTitleError(ValueError):
    """Raised when the task title is empty after trimming whitespace."""


async def create_task_for_user(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    telegram_id: int,
    category_id: int,
    title: str,
    description: str | None = None,
) -> int:
    """Create a pending task in an active category owned by the Telegram user."""

    normalized_title = title.strip()
    if not normalized_title:
        raise InvalidTaskTitleError("Task title cannot be empty")
    normalized_description = description.strip() if description else None
    if normalized_description == "":
        normalized_description = None

    session = session_factory()
    try:
        async with session.begin():
            user_row = (
                await session.execute(
                    select(AppUser.id, AppUser.utc_offset_minutes).where(
                        AppUser.telegram_id == telegram_id,
                        AppUser.is_deleted.is_(False),
                    )
                )
            ).first()
            if user_row is None:
                raise ActiveTaskUserNotFoundError(
                    f"No active application user for Telegram ID {telegram_id}"
                )
            user_id, utc_offset_minutes = user_row

            active_category_id = await session.scalar(
                select(Category.id).where(
                    Category.id == category_id,
                    Category.user_id == user_id,
                    Category.deleted_at.is_(None),
                )
            )
            if active_category_id is None:
                raise ActiveTaskCategoryNotFoundError(
                    f"No active category {category_id} for Telegram ID {telegram_id}"
                )

            planned_date = (
                datetime.now(timezone.utc)
                + timedelta(minutes=utc_offset_minutes)
            ).date()
            task_id = await session.scalar(
                insert(Task)
                .values(
                    user_id=user_id,
                    category_id=active_category_id,
                    title=normalized_title,
                    description=normalized_description,
                    planned_date=planned_date,
                    status="pending",
                )
                .returning(Task.id)
            )

        logger.info(
            "Created task %s in category %s for Telegram user %s",
            task_id,
            category_id,
            telegram_id,
        )
        return task_id
    except (ActiveTaskUserNotFoundError, ActiveTaskCategoryNotFoundError):
        raise
    except Exception:
        logger.exception(
            "Failed to create a task in category %s for Telegram user %s",
            category_id,
            telegram_id,
        )
        raise
    finally:
        await session.close()


async def get_today_tasks_for_category(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    telegram_id: int,
    category_id: int,
) -> list[Task]:
    """Return active tasks planned for the user's local date in an owned category."""

    session = session_factory()
    try:
        user_row = (
            await session.execute(
                select(AppUser.id, AppUser.utc_offset_minutes)
                .join(Category, Category.user_id == AppUser.id)
                .where(
                    AppUser.telegram_id == telegram_id,
                    AppUser.is_deleted.is_(False),
                    Category.id == category_id,
                    Category.deleted_at.is_(None),
                )
            )
        ).first()
        if user_row is None:
            raise ActiveTaskCategoryNotFoundError(
                f"No active category {category_id} for Telegram ID {telegram_id}"
            )

        user_id, utc_offset_minutes = user_row
        local_today = (
            datetime.now(timezone.utc) + timedelta(minutes=utc_offset_minutes)
        ).date()
        result = await session.scalars(
            select(Task)
            .where(
                Task.user_id == user_id,
                Task.category_id == category_id,
                Task.planned_date == local_today,
                Task.deleted_at.is_(None),
            )
            .order_by(Task.id)
        )
        return list(result.all())
    except ActiveTaskCategoryNotFoundError:
        raise
    except Exception:
        logger.exception(
            "Failed to load today's tasks for category %s and Telegram user %s",
            category_id,
            telegram_id,
        )
        raise
    finally:
        await session.close()
