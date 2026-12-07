"""Shared middleware for Telegram update handling."""

import asyncio
import logging
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware, Bot
from aiogram.enums import ChatAction
from aiogram.types import CallbackQuery, Message, TelegramObject


logger = logging.getLogger(__name__)


class TypingMiddleware(BaseMiddleware):
    """Show one typing indicator while a message or callback handler runs."""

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

        # Callback buttons already show their own progress state. Chat actions
        # can remain visible for up to five seconds and have no Bot API cancel.
        if isinstance(event, CallbackQuery) and (event.data or "").startswith(
            ("task_complete:", "task_reopen:")
        ):
            return await handler(event, data)

        typing_task = asyncio.create_task(self._send_typing_once(bot, chat_id))
        try:
            return await handler(event, data)
        finally:
            typing_task.cancel()
            await asyncio.gather(typing_task, return_exceptions=True)

    async def _send_typing_once(self, bot: Bot, chat_id: int) -> None:
        await self._send_typing(bot, chat_id)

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
