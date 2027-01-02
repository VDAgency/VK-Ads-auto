"""`/start`: синее меню команд и главное меню."""

from __future__ import annotations

from aiogram import Bot, Router
from aiogram.filters import CommandObject, CommandStart
from aiogram.types import Message

from bot import screen
from bot.access import OperatorOnly
from bot.handlers.menu import show_main_menu
from bot.menu import setup_bot_commands

router = Router(name="start")
router.message.filter(OperatorOnly())


@router.message(CommandStart())
async def start(message: Message, bot: Bot, command: CommandObject) -> None:
    """Обновить синее меню и открыть главное."""
    await setup_bot_commands(bot)
    if (command.args or "").startswith("c_"):
        screen.note(message, "ℹ️ Эта ссылка для клиента: её нужно открыть в его Telegram.")
    await show_main_menu(message)
