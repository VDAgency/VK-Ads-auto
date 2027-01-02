"""Подключение юзер-бота: телефон → код кнопками → пароль 2FA — spec §9.

Каждый оператор подключает СВОЮ сессию (`sender_id = from_user.id`).

Безопасность (§9):
- при пустом `USERBOT_BASE_URL` — мок-режим: показываем шаги, но честно говорим,
  что сервис не подключён (в БД/сеть ничего не уходит);
- **код набирается ТОЛЬКО кнопками** (инлайн-клавиатура): Telegram сканирует
  исходящие сообщения аккаунта и блокирует вход, если код был отправлен текстом
  (анти-фишинг) — даже верный. Callback-кнопки исходящих сообщений не создают.
  Текст, присланный на шаге кода, удаляем и предупреждаем;
- пароль 2FA вводится сообщением (Telegram перехватывает только коды входа,
  не облачные пароли) и сразу удаляется из чата;
- в логах маскируем код и пароль (`_redact`).
"""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command, StateFilter, or_f
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot import api_client, screen, step_secrets
from bot.access import OperatorOnly
from bot.api_client import UserbotAuthError, UserbotUnavailable
from bot.keyboards import code_keypad
from bot.states import LinkUserbot

logger = logging.getLogger(__name__)

router = Router(name="link_userbot")
router.message.filter(OperatorOnly())
router.callback_query.filter(OperatorOnly())

_MOCK_NOTICE = (
    "ℹ️ Пробный режим: отправка через ваш Telegram на сервере ещё не настроена. Шаги можно "
    "посмотреть, но подключения не будет."
)
_ERROR_HINT = {
    "phone_code_invalid": "⚠️ Неверный код. Начните подключение заново.",
    "password_invalid": "⚠️ Неверный пароль. Начните подключение заново.",
}
_AUTH_FAILED = "⚠️ Войти не получилось. Начните подключение заново."
_UNAVAILABLE = "Сервис отправки в Telegram недоступен, попробуйте позже."
_SIGNING_IN = "⏳ Вхожу в Telegram, это может занять до двух минут…"
_TEXT_CODE_WARNING = (
    "⚠️ Сообщение удалено. Код нельзя отправлять текстом: Telegram заметит его и заблокирует "
    "вход, даже если код верный. Если вы отправили именно код, он уже не сработает: нажмите "
    "«Отмена» и начните подключение заново."
)
_CONNECTED = (
    "✅ Telegram-аккаунт подключён. Анкеты в Telegram теперь уходят клиентам от вашего имени."
)

# Код Telegram — 5 цифр; запас на будущее, но не даём набирать бесконечно.
_MAX_CODE_LEN = 8


def _redact(value: str) -> str:
    """Замаскировать секрет для логов: длину видно, содержимое — нет."""
    return f"<redacted:{len(value)}>"


def _code_prompt(code: str) -> str:
    """Текст над клавиатурой: инструкция + текущий набор."""
    shown = " ".join(code) if code else "—"
    return (
        "Код отправлен в Telegram (чат «Telegram», иногда SMS).\n"
        "⚠️ НЕ отправляйте код сообщением — Telegram заблокирует вход.\n"
        f"Наберите его кнопками ниже и нажмите «Готово».\n\nКод: {shown}"
    )


async def _show_keypad(event: Message | CallbackQuery, code: str) -> None:
    await screen.show(event, _code_prompt(code), code_keypad(), private=True, restore="code:show")


@router.message(or_f(Command("link_userbot"), Command("link")))
@router.callback_query(F.data == "go:link_userbot")
async def start_link(event: Message | CallbackQuery, state: FSMContext) -> None:
    """Начать сценарий: показать статус СВОЕЙ сессии и запросить телефон (или мок)."""
    if event.from_user is None:
        return
    if not api_client.userbot_configured():
        screen.note(event, _MOCK_NOTICE)
        await state.set_state(LinkUserbot.entering_phone)
        await screen.show(event, "Введите номер телефона (формат +7...):", back="nav:settings")
        return

    try:
        health = await api_client.userbot_status(event.from_user.id)
    except UserbotUnavailable:
        await screen.show(event, _UNAVAILABLE, back="nav:settings")
        return
    if health.authorized:
        await screen.show(
            event,
            f"✅ Ваш Telegram-аккаунт уже подключён (номер {health.phone}).",
            back="nav:settings",
            private=True,
        )
        return

    await state.set_state(LinkUserbot.entering_phone)
    await screen.show(
        event,
        "Введите номер телефона вашего аккаунта (формат +7...):",
        back="nav:settings",
        howto="userbot_phone",
    )


@router.message(LinkUserbot.entering_phone, F.text)
async def enter_phone(message: Message, state: FSMContext) -> None:
    """Принять телефон, запросить код и показать клавиатуру набора."""
    if message.from_user is None:
        return
    phone = (message.text or "").strip()
    await screen.delete_secret(message)
    if not api_client.userbot_configured():
        step_secrets.put(message.from_user.id, phone=phone, phone_code_hash="", code="")
        await state.set_state(LinkUserbot.entering_code)
        await screen.show(
            message,
            "Пробный режим: код никуда не отправлялся. Наберите любые цифры кнопками:",
            reply_markup=code_keypad(),
        )
        return

    await screen.busy(message, "⏳ Запрашиваю код у Telegram, это может занять до двух минут…")
    try:
        phone_code_hash = await api_client.userbot_start_auth(message.from_user.id, phone)
    except UserbotUnavailable:
        await state.clear()
        await screen.show(message, _UNAVAILABLE)
        return
    step_secrets.put(message.from_user.id, phone=phone, phone_code_hash=phone_code_hash, code="")
    await state.set_state(LinkUserbot.entering_code)
    await _show_keypad(message, "")


@router.message(LinkUserbot.entering_code)
async def code_typed_text(message: Message, state: FSMContext) -> None:
    """Текст на шаге кода: удалить и предупредить — такой код Telegram уже сжёг."""
    await screen.delete_secret(message)
    logger.info("link_userbot: text message during code entry deleted")
    await screen.show(message, _TEXT_CODE_WARNING, code_keypad(), private=True, restore="code:show")


@router.callback_query(StateFilter(LinkUserbot.entering_code), F.data.startswith("code:"))
async def code_button(callback: CallbackQuery, state: FSMContext) -> None:
    """Набор кода кнопками: цифра / стереть / готово / отмена."""
    parts = (callback.data or "").split(":")
    action = parts[1] if len(parts) > 1 else ""
    secrets = step_secrets.get(callback.from_user.id)
    if "code" not in secrets:
        # Бот перезапускался: состояние в Redis осталось, секреты шага нет (У23).
        await state.clear()
        await screen.show(callback, step_secrets.LOST)
        return
    code = secrets["code"]

    if action == "d" and len(parts) > 2:
        if len(code) >= _MAX_CODE_LEN:
            await screen.ack(callback, "Цифр уже достаточно — нажмите «Готово».")
            return
        code += parts[2]
        step_secrets.put(callback.from_user.id, code=code)
        await _show_keypad(callback, code)
        return

    if action == "show":  # возврат из инструкции
        await _show_keypad(callback, code)
        return

    if action == "del":
        if code:
            code = code[:-1]
            step_secrets.put(callback.from_user.id, code=code)
            await _show_keypad(callback, code)
        else:
            await screen.ack(callback)
        return

    if action == "cancel":
        await state.clear()
        await screen.show(callback, "Подключение отменено.")
        return

    if action == "ok":
        await _submit_code(callback, state, secrets)
        return

    await screen.ack(callback)


async def _submit_code(callback: CallbackQuery, state: FSMContext, secrets: dict[str, str]) -> None:
    """Отправить набранный код в userbot-сервис; при 2FA — запросить пароль."""
    code = secrets["code"]
    if not code:
        await screen.ack(callback, "Сначала наберите код кнопками.", show_alert=True)
        return
    logger.info("link_userbot: submitting code %s", _redact(code))

    if not api_client.userbot_configured():
        await state.clear()
        await screen.show(callback, _MOCK_NOTICE)
        return

    step_secrets.drop(callback.from_user.id)
    await screen.busy(callback, _SIGNING_IN)
    try:
        needs_password = await api_client.userbot_submit_code(
            callback.from_user.id, secrets["phone"], code, secrets["phone_code_hash"]
        )
    except UserbotAuthError as exc:
        await state.clear()
        await screen.show(callback, _ERROR_HINT.get(exc.code, _AUTH_FAILED))
        return
    except UserbotUnavailable:
        await state.clear()
        await screen.show(callback, _UNAVAILABLE)
        return

    if needs_password:
        await state.set_state(LinkUserbot.entering_password)
        await screen.show(
            callback,
            "🔒 У вас включён облачный пароль Telegram. Пришлите его, сообщение я сразу удалю.",
        )
        return
    await state.clear()
    await screen.show(callback, _CONNECTED)


@router.message(LinkUserbot.entering_password, F.text)
async def enter_password(message: Message, state: FSMContext) -> None:
    """Принять пароль 2FA, удалить его из чата, завершить авторизацию."""
    if message.from_user is None:
        return
    password = (message.text or "").strip()
    await screen.delete_secret(message)
    logger.info("link_userbot: received password %s", _redact(password))

    if not api_client.userbot_configured():
        await state.clear()
        await screen.show(message, _MOCK_NOTICE)
        return

    await screen.busy(message, _SIGNING_IN)
    try:
        await api_client.userbot_submit_password(message.from_user.id, password)
    except UserbotAuthError as exc:
        await state.clear()
        await screen.show(message, _ERROR_HINT.get(exc.code, _AUTH_FAILED))
        return
    except UserbotUnavailable:
        await state.clear()
        await screen.show(message, _UNAVAILABLE)
        return
    await state.clear()
    await screen.show(message, _CONNECTED)
