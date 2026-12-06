"""Application service for Telegram user registration."""

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import AppUser


async def register_user(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    telegram_id: int,
    first_name: str,
) -> int:
    """Create or refresh a user from Telegram identity data and return its ID."""

    statement = insert(AppUser).values(
        telegram_id=telegram_id,
        first_name=first_name,
    )
    statement = statement.on_conflict_do_update(
        index_elements=[AppUser.telegram_id],
        set_={
            "first_name": statement.excluded.first_name,
            "is_deleted": False,
        },
    ).returning(AppUser.id)

    async with session_factory() as session:
        async with session.begin():
            result = await session.execute(statement)
            return result.scalar_one()
