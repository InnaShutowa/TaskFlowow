"""TaskFlow application entry point."""

import asyncio
import logging
import sys
from pathlib import Path

from aiogram import Bot

# Support both `python -m app.main` and direct execution of this file.
if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.bot.setup import create_bot_dispatcher
from app.config import get_settings
from app.db.session import create_database


logger = logging.getLogger(__name__)


async def main() -> None:
    settings = get_settings()
    logging.basicConfig(level=settings.log_level)

    database = create_database(settings)
    bot: Bot | None = None

    try:
        bot, dispatcher = create_bot_dispatcher(settings)
        await dispatcher.start_polling(
            bot,
            settings=settings,
            session_factory=database.session_factory,
            close_bot_session=False,
        )
    finally:
        try:
            if bot is not None:
                await bot.session.close()
        finally:
            await database.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("TaskFlow stopped by user")
