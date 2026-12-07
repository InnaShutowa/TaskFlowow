"""Telegram /start command handler."""

import asyncio
from html import escape
import logging
import time
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware, Bot, F, Router
from aiogram.filters import CommandStart, StateFilter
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
    remove_reply_keyboard,
    start_keyboard,
    task_description_reply_keyboard,
)
from app.bot.states import CategoryCreation, TaskCreation
from app.services.categories import (
    ActiveUserNotFoundError,
    CategoryAlreadyExistsError,
    CategoryDeletionResult,
    InvalidCategoryNameError,
    SystemCategoryNotFoundError,
    create_category_for_user,
    delete_category_if_empty,
    get_active_categories_for_user,
    get_active_category_for_user,
    resolve_category_with_tasks,
)
from app.services.users import register_user
from app.services.tasks import (
    ActiveTaskCategoryNotFoundError,
    ActiveTaskUserNotFoundError,
    InvalidTaskTitleError,
    create_task_for_user,
    get_today_tasks_for_category,
    get_dashboard_tasks_for_user,
    set_task_completed_for_user,
    soft_delete_task_for_user,
)


logger = logging.getLogger(__name__)
router = Router(name="start")
_navigation_message_ids: dict[int, set[int]] = {}
_category_list_prompt_message_ids: dict[int, set[int]] = {}
_dialog_user_message_ids: dict[int, set[int]] = {}
_active_add_dialog_chats: set[int] = set()
_selected_category_ids: dict[tuple[int, int], int] = {}
_BUTTON_TEXTS = frozenset(
    {
        "В главное меню",
        "Добавить категорию",
        "Добавить задачу",
        "Добавить задачку",
        "Посмотреть задачки на сегодня",
        "Удалить категорию",
        "Создать",
        "Создать без описания",
    }
)
_BUTTON_DEBOUNCE_SECONDS = 2.0
_button_action_locks: dict[tuple[int, int, str], asyncio.Lock] = {}
_button_action_expirations: dict[tuple[int, int, str], float] = {}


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


async def _safe_answer_callback(
    callback: CallbackQuery,
    text: str | None = None,
    *,
    show_alert: bool = False,
) -> None:
    try:
        await callback.answer(text, show_alert=show_alert)
    except Exception:
        logger.exception("Failed to answer callback query %s", callback.id)


def _track_navigation_message(message: Message) -> None:
    _navigation_message_ids.setdefault(message.chat.id, set()).add(message.message_id)


def _track_category_list_prompt(message: Message) -> None:
    _category_list_prompt_message_ids.setdefault(message.chat.id, set()).add(
        message.message_id
    )


def _track_dialog_user_message(message: Message) -> None:
    _dialog_user_message_ids.setdefault(message.chat.id, set()).add(message.message_id)


class ButtonActionDeduplicationMiddleware(BaseMiddleware):
    """Serialize and briefly deduplicate repeated Telegram button actions."""

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        key = self._key_for_event(event)
        if isinstance(event, Message):
            if (
                event.chat.id in _active_add_dialog_chats
                and not (event.text or "").startswith("/start")
            ):
                _track_dialog_user_message(event)
        if key is None:
            return await handler(event, data)

        now = time.monotonic()
        for expired_key, expiry in tuple(_button_action_expirations.items()):
            if expiry <= now:
                _button_action_expirations.pop(expired_key, None)
                old_lock = _button_action_locks.get(expired_key)
                if old_lock is not None and not old_lock.locked():
                    _button_action_locks.pop(expired_key, None)

        lock = _button_action_locks.setdefault(key, asyncio.Lock())
        async with lock:
            if _button_action_expirations.get(key, 0) > time.monotonic():
                _button_action_expirations[key] = (
                    time.monotonic() + _BUTTON_DEBOUNCE_SECONDS
                )
                if isinstance(event, CallbackQuery):
                    await _safe_answer_callback(event)
                logger.debug("Skipped repeated button action %s", key[2])
                return None

            _button_action_expirations[key] = float("inf")
            try:
                result = await handler(event, data)
            except Exception:
                _button_action_expirations.pop(key, None)
                raise
            _button_action_expirations[key] = time.monotonic() + _BUTTON_DEBOUNCE_SECONDS
            return result

    @staticmethod
    def _key_for_event(event: TelegramObject) -> tuple[int, int, str] | None:
        if isinstance(event, Message):
            if event.from_user is None or event.text not in _BUTTON_TEXTS:
                return None
            return event.chat.id, event.from_user.id, f"message:{event.text}"
        if isinstance(event, CallbackQuery):
            if event.message is None:
                return None
            return (
                event.message.chat.id,
                event.from_user.id,
                f"callback:{event.message.message_id}:{event.data or ''}",
            )
        return None


button_action_deduplication = ButtonActionDeduplicationMiddleware()
router.message.outer_middleware(button_action_deduplication)
router.callback_query.outer_middleware(button_action_deduplication)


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


async def _send_main_menu(
    bot: Bot,
    chat_id: int,
    *,
    notice: str | None = None,
) -> None:
    menu_text = Text(Bold("Что будем делать?"), "💜")
    if notice:
        await _send_navigation_message(
            bot,
            chat_id=chat_id,
            text=notice,
            reply_markup=remove_reply_keyboard(),
        )

    message = await bot.send_message(
        chat_id=chat_id,
        **menu_text.as_kwargs(),
        reply_markup=start_keyboard(main_menu=True),
    )
    _track_navigation_message(message)


async def _complete_dialog(
    bot: Bot,
    *,
    chat_id: int,
    user_id: int | None,
    state: FSMContext | None = None,
    additional_user_message_ids: tuple[int, ...] = (),
    notice: str | None = None,
) -> None:
    if state is not None:
        try:
            await state.clear()
        except Exception:
            logger.exception("Failed to clear FSM state for chat %s", chat_id)
    try:
        await asyncio.gather(
            _delete_dialog_user_messages(
                bot,
                chat_id,
                additional_message_ids=additional_user_message_ids,
            ),
            _delete_navigation_messages(bot, chat_id),
        )
    except Exception:
        logger.exception("Failed to clean completed dialog in chat %s", chat_id)
    finally:
        _active_add_dialog_chats.discard(chat_id)
        if user_id is not None:
            _selected_category_ids.pop((chat_id, user_id), None)

    await _send_main_menu(bot, chat_id, notice=notice)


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


async def _load_dashboard_tasks_safely(
    session_factory: async_sessionmaker[AsyncSession],
    telegram_id: int,
):
    try:
        return await get_dashboard_tasks_for_user(
            session_factory,
            telegram_id=telegram_id,
        )
    except Exception:
        logger.exception("Failed to load dashboard tasks for Telegram user %s", telegram_id)
        return None


def _format_dashboard_task_messages(
    groups: list[tuple[Any, list[Any]]],
    *,
    max_length: int = 4000,
) -> list[str]:
    sections: list[str] = []
    for category, tasks in groups:
        ordered_tasks = sorted(
            tasks,
            key=lambda task: (task.status != "completed", task.id),
        )
        lines = [f"<b>{escape(category.name)}</b>"]
        for task in ordered_tasks:
            emoji = "✅" if task.status == "completed" else "🐣"
            line = f"{emoji} <b>{escape(task.title)}</b>"
            if task.description:
                line += f" - {escape(task.description)}"
            lines.append(line)
        sections.append("\n".join(lines))

    messages: list[str] = []
    current = ""
    for section in sections:
        candidate = f"{current}\n\n{section}" if current else section
        if current and len(candidate) > max_length:
            messages.append(current)
            current = section
        else:
            current = candidate
    if current:
        messages.append(current)
    return messages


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
    await _complete_dialog(
        message.bot,
        chat_id=message.chat.id,
        user_id=message.from_user.id if message.from_user else None,
        state=state,
        additional_user_message_ids=(message.message_id,),
    )


@router.message(F.text == "Добавить категорию", StateFilter(None))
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


@router.message(
    F.text.in_({"Добавить задачу", "Добавить задачку"}), StateFilter(None)
)
async def ask_task_name(message: Message, state: FSMContext) -> None:
    telegram_id = message.from_user.id if message.from_user else None
    category_id = (
        _selected_category_ids.get((message.chat.id, telegram_id))
        if telegram_id is not None
        else None
    )
    if category_id is None:
        await message.answer("Сначала выбери категорию для задачи.")
        return

    await state.clear()
    _track_dialog_user_message(message)
    _active_add_dialog_chats.add(message.chat.id)
    await state.update_data(category_id=category_id)
    await state.set_state(TaskCreation.waiting_for_title)
    await _send_navigation_message(
        message.bot,
        chat_id=message.chat.id,
        text="Укажи название задачи💜",
        reply_markup=main_menu_reply_keyboard(),
    )


@router.message(TaskCreation.waiting_for_title)
async def receive_task_title(message: Message, state: FSMContext) -> None:
    title = message.text.strip() if message.text else ""
    if not title:
        await _send_navigation_message(
            message.bot,
            chat_id=message.chat.id,
            text="Название задачи не может быть пустым. Укажи название задачи💜",
            reply_markup=main_menu_reply_keyboard(),
        )
        return

    await state.update_data(title=title, description=None)
    await state.set_state(TaskCreation.waiting_for_description)
    await _send_navigation_message(
        message.bot,
        chat_id=message.chat.id,
        text="Хочешь добавить описание?💜",
        reply_markup=task_description_reply_keyboard(),
    )


@router.message(TaskCreation.waiting_for_description, F.text == "Создать без описания")
async def create_task_from_dialog(
    message: Message,
    state: FSMContext,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    telegram_id = message.from_user.id if message.from_user else None
    dialog_data = await state.get_data()
    title = dialog_data.get("title")
    category_id = dialog_data.get("category_id")
    description = dialog_data.get("description")

    if telegram_id is None or not isinstance(category_id, int) or not title:
        logger.error("Task creation state is incomplete for chat %s", message.chat.id)
        await _complete_dialog(
            message.bot,
            chat_id=message.chat.id,
            user_id=telegram_id,
            state=state,
            additional_user_message_ids=(message.message_id,),
            notice="Не удалось создать задачу. Начни добавление заново.",
        )
        return

    try:
        await create_task_for_user(
            session_factory,
            telegram_id=telegram_id,
            category_id=category_id,
            title=title,
            description=description,
        )
    except InvalidTaskTitleError:
        await _send_navigation_message(
            message.bot,
            chat_id=message.chat.id,
            text="Название задачи не может быть пустым.",
            reply_markup=task_description_reply_keyboard(),
        )
    except ActiveTaskCategoryNotFoundError:
        logger.warning(
            "Cannot create a task in inactive or unavailable category %s for Telegram user %s",
            category_id,
            telegram_id,
        )
        await _complete_dialog(
            message.bot,
            chat_id=message.chat.id,
            user_id=telegram_id,
            state=state,
            additional_user_message_ids=(message.message_id,),
            notice="Категория недоступна. Выбери её снова и повтори добавление задачи.",
        )
    except ActiveTaskUserNotFoundError:
        logger.warning("Cannot create a task for inactive Telegram user %s", telegram_id)
        await _complete_dialog(
            message.bot,
            chat_id=message.chat.id,
            user_id=telegram_id,
            state=state,
            additional_user_message_ids=(message.message_id,),
            notice="Не удалось найти пользователя. Отправь /start.",
        )
    except Exception:
        logger.exception(
            "Failed to create a task for Telegram user %s in category %s",
            telegram_id,
            category_id,
        )
        await _send_navigation_message(
            message.bot,
            chat_id=message.chat.id,
            text="Не удалось создать задачу. Нажми «Создать», чтобы повторить.",
            reply_markup=task_description_reply_keyboard(),
        )
    else:
        await _complete_dialog(
            message.bot,
            chat_id=message.chat.id,
            user_id=telegram_id,
            state=state,
            additional_user_message_ids=(message.message_id,),
            notice="Задача успешно создана",
        )


@router.message(TaskCreation.waiting_for_description)
async def receive_task_description(
    message: Message,
    state: FSMContext,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    if message.text is None:
        await _send_navigation_message(
            message.bot,
            chat_id=message.chat.id,
            text="Отправь описание текстом или нажми «Создать».",
            reply_markup=task_description_reply_keyboard(),
        )
        return

    await state.update_data(description=message.text)
    await create_task_from_dialog(message, state, session_factory)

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
        await _complete_dialog(
            message.bot,
            chat_id=message.chat.id,
            user_id=telegram_id,
            state=state,
            additional_user_message_ids=(message.message_id,),
            notice="Операция успешна, категория создана",
        )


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


@router.callback_query(F.data.in_({"tasks", "tasks:main"}))
async def show_dashboard_tasks(
    callback: CallbackQuery,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    chat_id = callback.message.chat.id if callback.message else callback.from_user.id
    await callback.answer()

    if callback.data == "tasks:main" and callback.message is not None:
        groups, deleted = await asyncio.gather(
            _load_dashboard_tasks_safely(session_factory, callback.from_user.id),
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
        groups = await _load_dashboard_tasks_safely(
            session_factory,
            callback.from_user.id,
        )

    if groups is None:
        await _send_navigation_message(
            callback.bot,
            chat_id=chat_id,
            text="Не удалось загрузить список задач. Попробуй ещё раз.",
        )
        return

    if not groups:
        await _send_navigation_message(
            callback.bot,
            chat_id=chat_id,
            text="Активных задач нет.",
        )
        return

    for text in _format_dashboard_task_messages(groups):
        await _send_navigation_message(
            callback.bot,
            chat_id=chat_id,
            text=text,
        )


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
    _selected_category_ids[(chat_id, callback.from_user.id)] = category.id


@router.message(
    F.text == "Посмотреть задачки на сегодня",
    StateFilter(None),
)
async def show_today_category_tasks(
    message: Message,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    _track_dialog_user_message(message)
    telegram_id = message.from_user.id if message.from_user else None
    category_id = (
        _selected_category_ids.get((message.chat.id, telegram_id))
        if telegram_id is not None
        else None
    )
    if telegram_id is None or category_id is None:
        await message.answer("Сначала выбери категорию.")
        return

    try:
        tasks = await get_today_tasks_for_category(
            session_factory,
            telegram_id=telegram_id,
            category_id=category_id,
        )
    except ActiveTaskCategoryNotFoundError:
        logger.warning(
            "Cannot load tasks for unavailable category %s and Telegram user %s",
            category_id,
            telegram_id,
        )
        await message.answer("Категория недоступна. Открой её снова из списка.")
        return
    except Exception:
        logger.exception(
            "Failed to load tasks for category %s and Telegram user %s",
            category_id,
            telegram_id,
        )
        await _send_navigation_message(
            message.bot,
            chat_id=message.chat.id,
            text="Не удалось загрузить задачи. Попробуй ещё раз.",
        )
        return

    if not tasks:
        await _send_navigation_message(
            message.bot,
            chat_id=message.chat.id,
            text="На сегодня в этой категории задач нет.",
        )
        return

    for task in tasks:
        task_text = f"{"✅" if task.status == "completed" else ""} <b>{task.title}</b>"
        if task.description:
            task_text = f"{"✅" if task.status == "completed" else ""} <b>{task.title}</b> - {task.description}"
        status_button = InlineKeyboardButton(
            text="❌" if task.status == "completed" else "✅",
            callback_data=(
                f"task_reopen:{task.id}"
                if task.status == "completed"
                else f"task_complete:{task.id}"
            ),
        )
        delete_button = InlineKeyboardButton(
            text="🗑️",
            callback_data=f"task_delete:{task.id}",
        )
        await _send_navigation_message(
            message.bot,
            chat_id=message.chat.id,
            text=task_text,
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[status_button, delete_button]]
            ),
        )


def _parse_task_callback_id(callback: CallbackQuery) -> int | None:
    try:
        raw_task_id = (callback.data or "").split(":", 1)[1]
        task_id = int(raw_task_id)
    except (IndexError, ValueError):
        return None
    return task_id if task_id > 0 else None


async def _change_task_completion(
    callback: CallbackQuery,
    session_factory: async_sessionmaker[AsyncSession],
    *,
    completed: bool,
) -> None:
    task_id = _parse_task_callback_id(callback)
    if task_id is None:
        await callback.answer("Задача не найдена.", show_alert=True)
        return

    try:
        current_completed = await set_task_completed_for_user(
            session_factory,
            telegram_id=callback.from_user.id,
            task_id=task_id,
            completed=completed,
        )
    except Exception:
        logger.exception(
            "Failed to change completion for task %s and Telegram user %s",
            task_id,
            callback.from_user.id,
        )
        await callback.answer("Не удалось обновить задачу.", show_alert=True)
        return

    if current_completed is None:
        await callback.answer("Задача уже недоступна.", show_alert=True)
        return

    if callback.message is not None:
        status_button = InlineKeyboardButton(
            text="❌" if current_completed else "✅",
            callback_data=(
                f"task_reopen:{task_id}"
                if current_completed
                else f"task_complete:{task_id}"
            ),
        )
        delete_button = InlineKeyboardButton(
            text="🗑️",
            callback_data=f"task_delete:{task_id}",
        )

        task_text = callback.message.text
        if current_completed:
            task_text = f"✅ {task_text}"
        elif (task_text.find("✅") != -1):
            task_text = task_text.replace("✅", "", 1).strip()

        try:
            await callback.bot.edit_message_text(
                chat_id=callback.message.chat.id,
                message_id=callback.message.message_id,
                text=task_text,
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[[status_button, delete_button]]
                ),
            )
        except Exception:
            logger.exception(
                "Failed to update task %s buttons for Telegram user %s",
                task_id,
                callback.from_user.id,
            )

    await _safe_answer_callback(
        callback,
        "Задача отмечена выполненной." if current_completed else "Задача снова активна.",
    )


@router.callback_query(F.data.startswith("task_complete:"))
async def mark_task_completed(
    callback: CallbackQuery,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _change_task_completion(callback, session_factory, completed=True)


@router.callback_query(F.data.startswith("task_reopen:"))
async def reopen_task(
    callback: CallbackQuery,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    await _change_task_completion(callback, session_factory, completed=False)


@router.callback_query(F.data.startswith("task_delete:"))
async def delete_task_from_message(
    callback: CallbackQuery,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    task_id = _parse_task_callback_id(callback)
    if task_id is None:
        await callback.answer("Задача не найдена.", show_alert=True)
        return

    try:
        deleted = await soft_delete_task_for_user(
            session_factory,
            telegram_id=callback.from_user.id,
            task_id=task_id,
        )
    except Exception:
        logger.exception(
            "Failed to delete task %s for Telegram user %s",
            task_id,
            callback.from_user.id,
        )
        await callback.answer("Не удалось удалить задачу.", show_alert=True)
        return

    if not deleted:
        await callback.answer("Задача уже недоступна.", show_alert=True)
        return

    await _safe_answer_callback(callback, "Задача удалена")
    if callback.message is not None:
        message_id = callback.message.message_id
        chat_id = callback.message.chat.id
        deleted_message = await _safe_delete_message(
            callback.bot,
            chat_id=chat_id,
            message_id=message_id,
            description="soft-deleted task message",
        )
        if deleted_message:
            _forget_navigation_message(chat_id, message_id)


@router.message(F.text == "Удалить категорию", StateFilter(None))
async def request_category_deletion(
    message: Message,
    session_factory: async_sessionmaker[AsyncSession],
    state: FSMContext,
) -> None:
    telegram_id = message.from_user.id if message.from_user else None
    category_id = (
        _selected_category_ids.get((message.chat.id, telegram_id))
        if telegram_id is not None
        else None
    )
    if telegram_id is None or category_id is None:
        await message.answer("Категория уже недоступна. Открой её снова из списка.")
        return

    try:
        result = await delete_category_if_empty(
            session_factory,
            telegram_id=telegram_id,
            category_id=category_id,
        )
    except Exception:
        logger.exception(
            "Category deletion check failed for category %s and Telegram user %s",
            category_id,
            telegram_id,
        )
        await message.answer("Не удалось удалить категорию. Попробуй ещё раз.")
        return

    if result is CategoryDeletionResult.HAS_ACTIVE_TASKS:
        _track_dialog_user_message(message)
        _active_add_dialog_chats.add(message.chat.id)
        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text='Перенести в категорию "Другое"',
                        callback_data=f"category_delete:move:{category_id}",
                    )
                ],
                [
                    InlineKeyboardButton(
                        text="Удалить без возможности восстановления",
                        callback_data=f"category_delete:delete:{category_id}",
                    )
                ],
            ]
        )
        await _send_navigation_message(
            message.bot,
            chat_id=message.chat.id,
            text="К данной категории привязаны задачи! Что будем делать?",
            reply_markup=keyboard,
        )
        return

    if result is CategoryDeletionResult.DELETED:
        notice = "Операция успешна, категория удалена"
    else:
        notice = "Категория уже недоступна. Открой список категорий снова."
    await _complete_dialog(
        message.bot,
        chat_id=message.chat.id,
        user_id=telegram_id,
        state=state,
        additional_user_message_ids=(message.message_id,),
        notice=notice,
    )


async def _handle_category_deletion_choice(
    callback: CallbackQuery,
    *,
    action: str,
    session_factory: async_sessionmaker[AsyncSession],
    state: FSMContext,
) -> None:
    try:
        _, _, raw_category_id = (callback.data or "").split(":", 2)
        category_id = int(raw_category_id)
        if category_id <= 0:
            raise ValueError
    except ValueError:
        await callback.answer("Категория не найдена.", show_alert=True)
        return

    chat_id = callback.message.chat.id if callback.message else callback.from_user.id
    try:
        result = await resolve_category_with_tasks(
            session_factory,
            telegram_id=callback.from_user.id,
            category_id=category_id,
            action=action,
        )
    except SystemCategoryNotFoundError:
        logger.exception(
            "System category unavailable for category %s and Telegram user %s",
            category_id,
            callback.from_user.id,
        )
        await callback.answer(
            "Не удалось найти категорию «Другое». Изменения не сохранены.",
            show_alert=True,
        )
        return
    except Exception:
        logger.exception(
            "Category deletion action %s failed for category %s and Telegram user %s",
            action,
            category_id,
            callback.from_user.id,
        )
        await callback.answer(
            "Не удалось выполнить действие. Попробуй ещё раз.",
            show_alert=True,
        )
        return

    if result is CategoryDeletionResult.DELETED:
        await _safe_answer_callback(callback, "Операция успешна, категория удалена")
    else:
        await _safe_answer_callback(
            callback,
            "Категория уже удалена или недоступна.", show_alert=True
        )
    if callback.message is not None:
        _track_navigation_message(callback.message)
    await _complete_dialog(
        callback.bot,
        chat_id=chat_id,
        user_id=callback.from_user.id,
        state=state,
    )


@router.callback_query(F.data.startswith("category_delete:move:"))
async def move_tasks_and_delete_category(
    callback: CallbackQuery,
    session_factory: async_sessionmaker[AsyncSession],
    state: FSMContext,
) -> None:
    await _handle_category_deletion_choice(
        callback, action="move", session_factory=session_factory, state=state
    )


@router.callback_query(F.data.startswith("category_delete:delete:"))
async def delete_tasks_and_category(
    callback: CallbackQuery,
    session_factory: async_sessionmaker[AsyncSession],
    state: FSMContext,
) -> None:
    await _handle_category_deletion_choice(
        callback, action="delete", session_factory=session_factory, state=state
    )
