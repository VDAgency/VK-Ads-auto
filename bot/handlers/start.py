"""`/start`: синее меню команд и главное меню."""

from __future__ import annotations

from aiogram import Bot, Router
from aiogram.filters import CommandStart
from aiogram.types import Message

from bot.access import OperatorOnly
from bot.handlers.menu import show_main_menu
from bot.menu import setup_bot_commands

router = Router(name="start")
router.message.filter(OperatorOnly())


@router.message(CommandStart())
async def start(message: Message, bot: Bot) -> None:
    """Обновить синее меню и открыть главное."""
    await setup_bot_commands(bot)
    await show_main_menu(message)
