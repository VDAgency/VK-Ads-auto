"""Команда `/set_password`: задать пароль входа в панель управления оператора.

Экран входа в веб-админку (`web/components/admin/LoginScreen.tsx`) прямо говорит
оператору: «Пароль задаётся командой /set_password в боте» — самой команды не
было, хотя эндпоинты (`POST /admin/login`, `POST /admin/password`,
spec 2026-08-31, `core/api/v1/admin.py`) уже на проде. Без неё задать пароль
было нечем — вход по одноразовой ссылке `/admin` при этом продолжал работать.

Тонкий хендлер: ввод и рендер здесь, всё остальное — в ядре через
`bot/api_client` (CLAUDE.md §1.3). Сообщение с паролем удаляется из чата сразу
после приёма — тот же приём, что в `/senler_token` и `/cabinets`
(`bot/handlers/senler.py`, `bot/handlers/ad_accounts.py`).
"""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from config.settings import get_settings

from bot import api_client, core_client, screen
from bot.access import OperatorOnly
from bot.api_client import CoreUnavailable, WeakPassword
from bot.states import SetPassword

logger = logging.getLogger(__name__)

router = Router(name="set_password")
router.message.filter(OperatorOnly())
router.callback_query.filter(OperatorOnly())

_ASK_PASSWORD = (
    "🔒 Пришлите новый пароль для входа в панель управления, не меньше 10 символов. "
    "Сообщение я сразу удалю."
)
_UNAVAILABLE = "Сервис временно недоступен, попробуйте позже."
_EMPTY_PASSWORD = "⚠️ Здесь нужен пароль текстом. Пришлите его ещё раз."


def _redact(value: str) -> str:
    """Замаскировать секрет для логов: длину видно, содержимое — нет."""
    return f"<redacted:{len(value)}>"


@router.message(Command("set_password"))
@router.callback_query(F.data == "go:set_password")
async def start(event: Message | CallbackQuery, state: FSMContext) -> None:
    """`/set_password` — задать (или сменить) пароль входа в панель управления."""
    await state.set_state(SetPassword.entering_password)
    await screen.show(event, _ASK_PASSWORD, back="nav:settings")


@router.message(StateFilter(SetPassword.entering_password))
async def got_password(message: Message, state: FSMContext) -> None:
    """Принять пароль, немедленно стереть сообщение и задать его через ядро."""
    password = (message.text or "").strip()
    await screen.delete_secret(message)
    if not password:
        await screen.show(message, _EMPTY_PASSWORD)
        return
    user = message.from_user
    if user is None:
        return
    logger.info("operator password received: %s", _redact(password))

    try:
        await api_client.set_operator_password(user.id, password)
    except WeakPassword as exc:
        # Состояние оставляем: следующий пароль можно прислать сразу.
        await screen.show(message, f"❌ {exc.reason}\n\n{_ASK_PASSWORD}")
        return
    except CoreUnavailable:
        await state.clear()
        await screen.show(message, _UNAVAILABLE)
        return
    await state.clear()

    # ID — в hash: он не уходит на сервер и не попадает в журналы запросов.
    url = f"{get_settings().public_base_url}/admin.html#user_id={user.id}"
    email = await _panel_email(user.id)
    rows = [[InlineKeyboardButton(text="🌐 Открыть панель управления", url=url)]]
    if email is None:
        rows.append([InlineKeyboardButton(text="📧 Указать почту", callback_data="go:panel_email")])
    await screen.show(
        message,
        "✅ Пароль сохранён.\n\n"
        + (
            f"Входите в панель по почте {email} и этому паролю."
            if email
            else "Чтобы входить по почте и паролю, укажите ещё почту. Без неё откройте панель "
            "кнопкой ниже и введите только пароль."
        ),
        InlineKeyboardMarkup(inline_keyboard=rows),
        back="nav:settings",
    )


async def _panel_email(operator_id: int) -> str | None:
    """Почта для входа. Не узнали: предложим указать, это ничего не сломает."""
    try:
        me = await core_client.request("GET", "/admin/me", operator_id=operator_id)
    except (CoreUnavailable, core_client.CoreRefused):
        return None
    return me["email"] or None
