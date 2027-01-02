"""Экран диагностики юзербота (`/userbot_status`) и его кнопки.

Тонкий хендлер: состояние читается из сервиса (дешёвый запрос к памяти), вёрстка —
в `services.userbot_report`. Кнопки делают то, что стоит денег по времени:
«Проверить сейчас» ходит в Telegram, «Точки подключения» снимает матрицу
достижимости — то, что раньше приходилось делать вручную по SSH.
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InaccessibleMessage, Message
from config.settings import get_settings
from services.userbot_report import SessionReport, render_endpoints, render_status

from bot import api_client, screen
from bot.access import OperatorOnly
from bot.api_client import UserbotUnavailable
from bot.keyboards import userbot_status_keyboard

router = Router(name="userbot_status")
router.message.filter(OperatorOnly())
router.callback_query.filter(OperatorOnly())

_NOT_CONFIGURED = (
    "📱 <b>Telegram-аккаунт</b>\n\nОтправка на сервере ещё не настроена. Нужна помощь "
    "администратора."
)
_UNAVAILABLE = "Сервис отправки в Telegram недоступен, попробуйте позже."
_CHECKING = "⏳ Проверяю подключение, это занимает до минуты…"
_PROBING = "⏳ Проверяю связь с Telegram…"


async def _render_screen() -> str:
    """Текст экрана состояния; `UserbotUnavailable` — отдельная честная ветка."""
    settings = get_settings()
    try:
        sessions = await api_client.userbot_health_all()
    except UserbotUnavailable:
        return render_status(service_up=False, sessions=[])
    reports = [
        SessionReport(
            sender_id=sender_id,
            authorized=state.authorized,
            unreachable=state.unreachable,
            phone=state.phone,
            is_operator=sender_id in settings.operator_telegram_ids,
            checking=state.state == "unknown",
        )
        for sender_id, state in sorted(sessions.items())
    ]
    return render_status(service_up=True, sessions=reports)


async def _show_screen(target: Message | CallbackQuery) -> None:
    # Номера телефонов сессий в Redis не сохраняем.
    await screen.show(
        target,
        await _render_screen(),
        userbot_status_keyboard(),
        parse_mode="HTML",
        here="go:userbot_status",
        back="nav:settings",
        private=True,
        howto="userbot_phone",
    )


@router.message(Command("userbot_status"))
@router.callback_query(F.data == "go:userbot_status")
async def show_status(event: Message | CallbackQuery) -> None:
    """`/userbot_status` — состояние сервиса и сессий операторов."""
    if not api_client.userbot_configured():
        await screen.show(event, _NOT_CONFIGURED, parse_mode="HTML", back="nav:settings")
        return
    await _show_screen(event)


def _target(callback: CallbackQuery) -> Message | None:
    message = callback.message
    if message is None or isinstance(message, InaccessibleMessage):
        return None
    return message


@router.callback_query(F.data == "ubstatus:probe")
async def probe_now(callback: CallbackQuery) -> None:
    """«Проверить сейчас» — форсировать проверку сессии вызвавшего оператора."""
    message = _target(callback)
    if message is None:
        await screen.ack(callback)
        return
    await screen.busy(callback, _CHECKING)
    try:
        await api_client.userbot_probe(callback.from_user.id)
    except UserbotUnavailable:
        await screen.show(message, _UNAVAILABLE)
        return
    await _show_screen(message)


@router.callback_query(F.data == "ubstatus:endpoints")
async def show_endpoints(callback: CallbackQuery) -> None:
    """«Точки подключения» — матрица достижимости изнутри контейнера."""
    message = _target(callback)
    if message is None:
        await screen.ack(callback)
        return
    await screen.busy(callback, _PROBING)
    try:
        rows = await api_client.userbot_endpoints()
    except UserbotUnavailable:
        await screen.show(message, _UNAVAILABLE)
        return
    await screen.show(message, render_endpoints(rows), parse_mode="HTML", back="go:userbot_status")
