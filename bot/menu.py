"""Синее меню команд Telegram у поля ввода (spec 2027-01-02 §8.1).

Только три команды: остальное открывается кнопками главного меню. Старые команды
(`/pending`, `/cabinets`, …) в меню не показываются, но продолжают работать.
"""

from __future__ import annotations

import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import BotCommand

logger = logging.getLogger(__name__)

# (команда, описание). Порядок = порядок показа.
_COMMANDS: tuple[tuple[str, str], ...] = (
    ("menu", "Главное меню"),
    ("help", "Помощь"),
    ("cancel", "Прервать текущее действие"),
)


def bot_commands() -> list[BotCommand]:
    """Список команд для `setMyCommands`."""
    return [BotCommand(command=name, description=desc) for name, desc in _COMMANDS]


async def setup_bot_commands(bot: Bot) -> None:
    """Зарегистрировать нативное меню команд (идемпотентно). Отказ боту не мешает."""
    try:
        await bot.set_my_commands(bot_commands())
    except TelegramAPIError as exc:
        logger.warning("bot: commands were not registered: %s", type(exc).__name__)
