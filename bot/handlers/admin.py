"""Команда `/admin`: выдать оператору ссылку входа в веб-админку.

Ссылку генерирует сам бот (подписанный токен, `services/admin_auth`) и шлёт оператору —
публичного эндпоинта «выдать ссылку» нет (иначе любой, зная Telegram-ID оператора,
выпустил бы себе доступ). Двойной гейт: `OperatorOnly` в боте + подпись секретом ядра.
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message
from config.settings import get_settings
from services.admin_auth import generate_admin_link

from bot import screen
from bot.access import OperatorOnly

router = Router(name="admin")
router.message.filter(OperatorOnly())
router.callback_query.filter(OperatorOnly())


@router.message(Command("admin"))
@router.callback_query(F.data == "go:admin")
async def admin_link(event: Message | CallbackQuery) -> None:
    """Прислать оператору одноразовую ссылку входа в веб-админку (15 минут)."""
    user = event.from_user
    if user is None:
        return
    settings = get_settings()
    token = generate_admin_link(user.id, settings.secret_key.get_secret_value())
    url = f"{settings.public_base_url}/admin.html?token={token}"
    await screen.show(
        event,
        "🔐 Вход в панель управления. Ссылка действует 15 минут, не пересылайте её:\n" + url,
        back="nav:site",
        private=True,
        restore="go:admin",
        howto="panel_link",
    )
