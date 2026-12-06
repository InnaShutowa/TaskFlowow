"""Finite states for multi-step category creation."""

from aiogram.fsm.state import State, StatesGroup


class CategoryCreation(StatesGroup):
    waiting_for_name = State()


class TaskCreation(StatesGroup):
    waiting_for_title = State()
    waiting_for_description = State()
