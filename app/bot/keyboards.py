"""Telegram inline and reply keyboards."""

from aiogram.types import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
)


def start_keyboard(*, main_menu: bool = False) -> InlineKeyboardMarkup:
    categories_callback_data = "categories:main" if main_menu else "categories"
    tasks_callback_data = "tasks:main" if main_menu else "tasks"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Категории",
                    callback_data=categories_callback_data,
                ),
                InlineKeyboardButton(text="Задачи", callback_data=tasks_callback_data),
            ]
        ]
    )


def add_category_reply_keyboard() -> ReplyKeyboardMarkup:
    buttons = [KeyboardButton(text="Добавить категорию"),
               KeyboardButton(text="В главное меню")]
    return ReplyKeyboardMarkup(
        keyboard=[buttons],
        resize_keyboard=True,
    )


def main_menu_reply_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="В главное меню")]],
        resize_keyboard=True,
    )


def task_description_reply_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [
                KeyboardButton(text="Создать без описания"),
                KeyboardButton(text="В главное меню"),
            ]
        ],
        resize_keyboard=True,
    )


def category_actions_reply_keyboard(*, is_system: bool) -> ReplyKeyboardMarkup:
    actions = [KeyboardButton(text="Добавить задачку")]
    if not is_system:
        actions.append(KeyboardButton(text="Удалить категорию"))
    return ReplyKeyboardMarkup(
        keyboard=[
            actions,
            [KeyboardButton(text="Посмотреть задачки на сегодня")],
            [KeyboardButton(text="В главное меню")],
        ],
        resize_keyboard=True,
    )


def remove_reply_keyboard() -> ReplyKeyboardRemove:
    return ReplyKeyboardRemove()
