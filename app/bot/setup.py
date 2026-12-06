"""Factory for the aiogram bot and dispatcher."""

from aiogram import Bot, Dispatcher
from aiogram.enums import ParseMode
from aiogram.client.default import DefaultBotProperties

from app.bot.middleware import TypingMiddleware
from app.bot.routers.start import router as start_router
from app.config import Settings


def create_bot_dispatcher(settings: Settings) -> tuple[Bot, Dispatcher]:
    """Create a bot and dispatcher with application routers attached."""

    bot = Bot(
        token=settings.telegram_bot_token.get_secret_value(),
        default=DefaultBotProperties(parse_mode=ParseMode.HTML)
    )
    dispatcher = Dispatcher()
    dispatcher.message.middleware(TypingMiddleware())
    dispatcher.callback_query.middleware(TypingMiddleware())
    dispatcher.include_router(start_router)
    return bot, dispatcher
