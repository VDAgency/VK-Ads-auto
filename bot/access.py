"""Фильтр доступа: бот принимает команды только от операторов (по Telegram ID)."""

from __future__ import annotations

from aiogram.enums import ChatType
from aiogram.filters import BaseFilter
from aiogram.types import CallbackQuery, Message
from config.settings import get_settings


def _in_private_chat(event: Message | CallbackQuery) -> bool:
    """Бот работает только в личных чатах: в группе он молчит и ничего не удаляет."""
    message = event.message if isinstance(event, CallbackQuery) else event
    return message is None or message.chat.type == ChatType.PRIVATE


class OperatorOnly(BaseFilter):
    """Пропускает только сообщения/нажатия от операторов из конфига в личном чате."""

    async def __call__(self, event: Message | CallbackQuery) -> bool:
        user = event.from_user
        return user is not None and _in_private_chat(event) and get_settings().is_operator(user.id)


class NonOperator(BaseFilter):
    """Пропускает в личном чате всех, кто НЕ оператор — для визитки-приветствия чужим.

    Дополняет `OperatorOnly`: операторские роутеры разбирают свои апдейты первыми,
    не-операторские доходят до роутера-визитки (регистрируется последним).
    """

    async def __call__(self, event: Message | CallbackQuery) -> bool:
        user = event.from_user
        return (
            user is not None and _in_private_chat(event) and not get_settings().is_operator(user.id)
        )
