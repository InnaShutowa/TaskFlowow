"""Telegram /start command handler."""

import asyncio
import logging
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware, Bot, F, Router
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    TelegramObject,
)
from aiogram.utils.formatting import Bold, Text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.bot.keyboards import (
    add_category_reply_keyboard,
    category_actions_reply_keyboard,
    main_menu_reply_keyboard,
    start_keyboard,
)
from app.bot.states import CategoryCreation
from app.services.categories import (
    ActiveUserNotFoundError,
    CategoryAlreadyExistsError,
    InvalidCategoryNameError,
    create_category_for_user,
    get_active_categories_for_user,
    get_active_category_for_user,
)
from app.services.users import register_user


logger = logging.getLogger(__name__)
router = Router(name="start")
_navigation_message_ids: dict[int, set[int]] = {}
_category_list_prompt_message_ids: dict[int, set[int]] = {}
_dialog_user_message_ids: dict[int, set[int]] = {}
_active_add_dialog_chats: set[int] = set()


async def _safe_delete_message(
    bot: Bot,
    *,
    chat_id: int,
    message_id: int,
    description: str,
) -> bool:
    try:
        await bot.delete_message(chat_id=chat_id, message_id=message_id)
    except Exception:
        logger.exception(
            "Failed to delete %s (message_id=%s, chat_id=%s)",
            description,
            message_id,
            chat_id,
        )
        return False
    return True


def _track_navigation_message(message: Message) -> None:
    _navigation_message_ids.setdefault(message.chat.id, set()).add(message.message_id)


def _track_category_list_prompt(message: Message) -> None:
    _category_list_prompt_message_ids.setdefault(message.chat.id, set()).add(
        message.message_id
    )


def _track_dialog_user_message(message: Message) -> None:
    _dialog_user_message_ids.setdefault(message.chat.id, set()).add(message.message_id)


class AddDialogMessageTrackingMiddleware(BaseMiddleware):
    """Record user messages in add dialogs without consuming their updates."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if isinstance(event, Message) and event.chat.id in _active_add_dialog_chats:
            _track_dialog_user_message(event)
        return await handler(event, data)


router.message.outer_middleware(AddDialogMessageTrackingMiddleware())


def _forget_navigation_message(chat_id: int, message_id: int) -> None:
    message_ids = _navigation_message_ids.get(chat_id)
    if message_ids is not None:
        message_ids.discard(message_id)
        if not message_ids:
            _navigation_message_ids.pop(chat_id, None)

    prompt_message_ids = _category_list_prompt_message_ids.get(chat_id)
    if prompt_message_ids is not None:
        prompt_message_ids.discard(message_id)
        if not prompt_message_ids:
            _category_list_prompt_message_ids.pop(chat_id, None)


async def _send_navigation_message(
    bot: Bot,
    *,
    chat_id: int,
    text: str,
    reply_markup=None,
) -> Message:
    message = await bot.send_message(
        chat_id=chat_id,
        text=text,
        reply_markup=reply_markup,
    )
    _track_navigation_message(message)
    return message


async def _delete_navigation_messages(
    bot: Bot,
    chat_id: int,
    *,
    additional_message_ids: tuple[int, ...] = (),
) -> None:
    message_ids = set(_navigation_message_ids.get(chat_id, set()))
    message_ids.update(_category_list_prompt_message_ids.get(chat_id, set()))
    message_ids.update(additional_message_ids)
    semaphore = asyncio.Semaphore(4)

    async def delete_one(message_id: int) -> None:
        async with semaphore:
            deleted = await _safe_delete_message(
                bot,
                chat_id=chat_id,
                message_id=message_id,
                description="previous navigation message",
            )
        if deleted:
            _forget_navigation_message(chat_id, message_id)

    await asyncio.gather(*(delete_one(message_id) for message_id in message_ids))


async def _delete_dialog_user_messages(
    bot: Bot,
    chat_id: int,
    *,
    additional_message_ids: tuple[int, ...] = (),
) -> None:
    message_ids = set(_dialog_user_message_ids.get(chat_id, set()))
    message_ids.update(additional_message_ids)
    semaphore = asyncio.Semaphore(4)

    async def delete_one(message_id: int) -> None:
        async with semaphore:
            deleted = await _safe_delete_message(
                bot,
                chat_id=chat_id,
                message_id=message_id,
                description="user message from an add-item dialog",
            )
        if deleted:
            tracked_ids = _dialog_user_message_ids.get(chat_id)
            if tracked_ids is not None:
                tracked_ids.discard(message_id)
                if not tracked_ids:
                    _dialog_user_message_ids.pop(chat_id, None)

    await asyncio.gather(*(delete_one(message_id) for message_id in message_ids))


async def _load_categories_safely(
    session_factory: async_sessionmaker[AsyncSession],
    telegram_id: int,
):
    try:
        return await get_active_categories_for_user(
            session_factory,
            telegram_id=telegram_id,
        )
    except Exception:
        logger.exception("Failed to load categories for Telegram user %s", telegram_id)
        return None


@router.message(CommandStart())
async def handle_start(
    message: Message,
    session_factory: async_sessionmaker[AsyncSession],
    state: FSMContext,
) -> None:
    await state.clear()
    _active_add_dialog_chats.discard(message.chat.id)
    telegram_user = message.from_user
    first_name = telegram_user.first_name if telegram_user else ""
    registered = False

    try:
        if telegram_user is None:
            logger.warning("Received /start without Telegram user information")
        else:
            await register_user(
                session_factory,
                telegram_id=telegram_user.id,
                first_name=telegram_user.first_name,
            )
            registered = True
    except Exception:
        logger.exception(
            "Failed to register Telegram user %s",
            telegram_user.id if telegram_user else None,
        )
    finally:
        await message.answer(
            f"Привет, {first_name}! 💜\n\n"
            "Я TaskFlow — твой маленький помощник по делам и планам.\n\n"
            "Помогу собрать все задачи в одном месте, ничего не забыть и немного разгрузить голову.\n\n"
            "Не нужно держать всё в памяти — давай лучше займёмся чем-нибудь приятным? ✨"
        )

        capabilities = Text(
            "Что я умею:\n\n",
            "📝 ",
            Bold("Задачи"),
            " — добавлять дела и отмечать выполненные.\n\n",
            "📂 ",
            Bold("Категории"),
            " — раскладывать всё по полочкам: работа, дом, личное и всё остальное.\n\n",
            "📅 ",
            Bold("Планирование"),
            " — назначать задачи на нужные даты и видеть, что пора сделать.\n\n",
            "🌙 ",
            Bold("Ежедневная сводка"),
            " — вечером напоминать, что удалось выполнить и что ещё ждёт своего часа.\n\n",
            "А теперь давай начнём! Добавим твою первую задачу? 💜",
        )
        await message.answer(
            **capabilities.as_kwargs(),
            reply_markup=start_keyboard() if registered else None,
        )


@router.message(F.text == "В главное меню")
async def show_main_menu(message: Message, state: FSMContext) -> None:
    await state.clear()
    main_menu_text = Text(Bold("Что будем делать?"), "💜")
    try:
        await asyncio.gather(
            _delete_dialog_user_messages(
                message.bot,
                message.chat.id,
                additional_message_ids=(message.message_id,),
            ),
            _delete_navigation_messages(message.bot, message.chat.id),
        )
    finally:
        _active_add_dialog_chats.discard(message.chat.id)
        response = await message.answer(
            **main_menu_text.as_kwargs(),
            reply_markup=start_keyboard(main_menu=True),
        )
        _track_navigation_message(response)


@router.message(F.text == "Добавить категорию")
async def ask_category_name(message: Message, state: FSMContext) -> None:
    await state.set_state(CategoryCreation.waiting_for_name)
    _track_dialog_user_message(message)
    _active_add_dialog_chats.add(message.chat.id)
    await _send_navigation_message(
        message.bot,
        chat_id=message.chat.id,
        text="Укажи название для новой категории💜",
        reply_markup=main_menu_reply_keyboard(),
    )


@router.message(F.text.in_({"Добавить задачу", "Добавить задачку"}))
async def ask_task_name(message: Message, state: FSMContext) -> None:
    await state.clear()
    _track_dialog_user_message(message)
    _active_add_dialog_chats.add(message.chat.id)
    await _send_navigation_message(
        message.bot,
        chat_id=message.chat.id,
        text="Укажи название задачи💜",
        reply_markup=main_menu_reply_keyboard(),
    )

@router.message(CategoryCreation.waiting_for_name)
async def create_category_from_message(
    message: Message,
    state: FSMContext,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    telegram_id = message.from_user.id if message.from_user else None
    try:
        if telegram_id is None:
            logger.error("Cannot create a category without Telegram user information")
            await _send_navigation_message(
                message.bot,
                chat_id=message.chat.id,
                text="Не удалось определить пользователя. Отправь /start.",
                reply_markup=main_menu_reply_keyboard(),
            )
            return
        if message.text is None:
            await _send_navigation_message(
                message.bot,
                chat_id=message.chat.id,
                text="Отправь название категории текстовым сообщением💜",
                reply_markup=main_menu_reply_keyboard(),
            )
            return

        await create_category_for_user(
            session_factory,
            telegram_id=telegram_id,
            name=message.text,
        )
    except CategoryAlreadyExistsError:
        await _send_navigation_message(
            message.bot,
            chat_id=message.chat.id,
            text="Такая категория уже существует",
            reply_markup=main_menu_reply_keyboard(),
        )
    except InvalidCategoryNameError:
        await _send_navigation_message(
            message.bot,
            chat_id=message.chat.id,
            text="Название категории не может быть пустым.",
            reply_markup=main_menu_reply_keyboard(),
        )
    except ActiveUserNotFoundError:
        logger.warning(
            "Cannot create a category for inactive or missing Telegram user %s",
            telegram_id,
        )
        await _send_navigation_message(
            message.bot,
            chat_id=message.chat.id,
            text="Не удалось найти активного пользователя. Отправь /start.",
            reply_markup=main_menu_reply_keyboard(),
        )
    except Exception:
        await _send_navigation_message(
            message.bot,
            chat_id=message.chat.id,
            text="Не удалось создать категорию. Попробуй ещё раз.",
            reply_markup=main_menu_reply_keyboard(),
        )
    else:
        await state.clear()
        await _send_navigation_message(
            message.bot,
            chat_id=message.chat.id,
            text="Категория успешно создана",
            reply_markup=main_menu_reply_keyboard(),
        )
        main_menu_message = await message.answer(
            **Text(Bold("Что будем делать?"), "💜").as_kwargs(),
            reply_markup=start_keyboard(main_menu=True),
        )
        _track_navigation_message(main_menu_message)


@router.callback_query(F.data.in_({"categories", "categories:main"}))
async def show_categories(
    callback: CallbackQuery,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    chat_id = callback.message.chat.id if callback.message else callback.from_user.id
    await callback.answer()

    if callback.data == "categories:main" and callback.message is not None:
        categories, deleted = await asyncio.gather(
            _load_categories_safely(session_factory, callback.from_user.id),
            _safe_delete_message(
                callback.bot,
                chat_id=chat_id,
                message_id=callback.message.message_id,
                description="message with the main-menu question",
            ),
        )
        if deleted:
            _forget_navigation_message(chat_id, callback.message.message_id)
    else:
        categories = await _load_categories_safely(
            session_factory,
            callback.from_user.id,
        )

    if not categories:
        await _send_navigation_message(
            callback.bot,
            chat_id=chat_id,
            text="Пока нет категорий, но ты можешь добавить новые!💜",
            reply_markup=add_category_reply_keyboard(),
        )
        return

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=category.name,
                    callback_data=f"category:{category.id}",
                )
            ]
            for category in categories
        ]
    )
    await _send_navigation_message(
        callback.bot,
        chat_id=chat_id,
        text="Твои категории:",
        reply_markup=keyboard,
    )
    category_list_prompt = await _send_navigation_message(
        callback.bot,
        chat_id=chat_id,
        text="Добавить новую категорию можно кнопкой ниже.",
        reply_markup=add_category_reply_keyboard(),
    )
    _track_category_list_prompt(category_list_prompt)


@router.callback_query(F.data == "tasks")
async def acknowledge_tasks_button(callback: CallbackQuery) -> None:
    await callback.answer()


@router.callback_query(F.data.startswith("category:"))
async def show_category_actions(
    callback: CallbackQuery,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    callback_data = callback.data or ""
    try:
        _, raw_category_id, *_ = callback_data.split(":")
        category_id = int(raw_category_id)
        if category_id <= 0:
            raise ValueError
    except ValueError:
        await callback.answer("Категория не найдена.", show_alert=True)
        return

    await callback.answer()
    category = None
    try:
        category = await get_active_category_for_user(
            session_factory,
            telegram_id=callback.from_user.id,
            category_id=category_id,
        )
    except Exception:
        logger.exception(
            "Failed to load category %s for Telegram user %s",
            category_id,
            callback.from_user.id,
        )

    if category is None:
        chat_id = callback.message.chat.id if callback.message else callback.from_user.id
        await _send_navigation_message(
            callback.bot,
            chat_id=chat_id,
            text="Не удалось открыть категорию.",
        )
        return

    chat_id = callback.message.chat.id if callback.message else callback.from_user.id
    await _delete_navigation_messages(
        callback.bot,
        chat_id,
        additional_message_ids=(
            (callback.message.message_id,) if callback.message is not None else ()
        ),
    )

    await _send_navigation_message(
        callback.bot,
        chat_id=chat_id,
        text=f"Категория: {category.name}",
        reply_markup=category_actions_reply_keyboard(is_system=category.is_system),
    )
