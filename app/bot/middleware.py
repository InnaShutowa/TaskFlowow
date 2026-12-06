"""Shared middleware for Telegram update handling."""

import asyncio
import logging
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware, Bot
from aiogram.enums import ChatAction
from aiogram.types import CallbackQuery, Message, TelegramObject


logger = logging.getLogger(__name__)


class TypingMiddleware(BaseMiddleware):
    """Show a typing indicator while a message or callback handler is running."""

    refresh_interval_seconds = 4.0

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        bot: Bot | None = data.get("bot")
        chat_id = self._get_chat_id(event)
        if bot is None or chat_id is None:
            return await handler(event, data)

        typing_task = asyncio.create_task(self._send_typing_periodically(bot, chat_id))
        try:
            return await handler(event, data)
        finally:
            typing_task.cancel()
            await asyncio.gather(typing_task, return_exceptions=True)

    async def _send_typing_periodically(self, bot: Bot, chat_id: int) -> None:
        while True:
            await self._send_typing(bot, chat_id)
            await asyncio.sleep(self.refresh_interval_seconds)

    @staticmethod
    def _get_chat_id(event: TelegramObject) -> int | None:
        if isinstance(event, Message):
            return event.chat.id
        if isinstance(event, CallbackQuery):
            if event.message is not None:
                return event.message.chat.id
            return event.from_user.id
        return None

    @staticmethod
    async def _send_typing(bot: Bot, chat_id: int) -> None:
        try:
            await bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)
        except Exception:
            logger.exception("Failed to send typing indicator to chat %s", chat_id)
