"""Подключение kotbot: стратегия → логин → пароль → код — spec 2026-07-17 §5.

kotbot.ru не имеет API: вход выполняет сервис kotbot/ браузером (Playwright,
K-PR3). Здесь — только диалог с оператором.

Безопасность (§5):
- пароль и код подтверждения вводятся сообщениями и СРАЗУ удаляются из чата
  (`_delete_secret`); коды kotbot/VK — не телеграмные, кейпад не нужен;
- в логах секреты маскируются (`_redact`);
- при пустом `KOTBOT_BASE_URL` — мок-режим: показываем шаги, но честно говорим,
  что сервис не подключён (в сеть ничего не уходит).
"""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command, StateFilter, or_f
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot import api_client, screen, step_secrets
from bot.access import OperatorOnly
from bot.api_client import KotbotAuthError, KotbotUnavailable
from bot.keyboards import kotbot_strategy_keyboard
from bot.states import LinkKotbot

logger = logging.getLogger(__name__)

router = Router(name="link_kotbot")
router.message.filter(OperatorOnly())
router.callback_query.filter(OperatorOnly())

_MOCK_NOTICE = (
    "ℹ️ Пробный режим: kotbot на сервере ещё не настроен. Шаги можно посмотреть, но "
    "подключения не будет."
)
_SIGNING_IN = "⏳ Вхожу в kotbot, это может занять до двух минут…"
_UNAVAILABLE = "Сервис kotbot сейчас недоступен, попробуйте позже."
_ERROR_HINT = {
    "invalid_credentials": "⚠️ Неверный логин или пароль. Начните вход заново.",
    "code_invalid": "⚠️ Неверный код. Начните вход заново.",
    "attempt_expired": "⚠️ Время вышло. Начните вход заново.",
    "captcha_required": (
        "⚠️ ВКонтакте просит подтвердить, что вы не робот. Войдите в kotbot в обычном браузере, "
        "потом начните вход здесь заново."
    ),
    "not_configured": "⚠️ kotbot на сервере ещё не настроен. Нужна помощь администратора.",
    "not_implemented": "⚠️ Такой вход пока не работает. Выберите другой способ.",
}
_STRATEGY_LABELS = {"email": "почта и пароль", "vk": "страница ВКонтакте"}
_LOGIN_PROMPTS = {
    "email": "Введите почту, под которой входите на kotbot.ru:",
    "vk": "Введите телефон или почту, с которыми входите во ВКонтакте:",
}
_PASSWORD_PROMPT = "Введите пароль сообщением (я сразу удалю его из чата):"
_CODE_PROMPT = "Введите код подтверждения сообщением (я сразу удалю его из чата):"


def _redact(value: str) -> str:
    """Замаскировать секрет для логов: длину видно, содержимое — нет."""
    return f"<redacted:{len(value)}>"


def _hint(code: str) -> str:
    """Человеческая подсказка по машинному коду ошибки kotbot-сервиса."""
    return _ERROR_HINT.get(code, "⚠️ Войти не получилось. Начните вход заново.")


def _success_text(strategy: str) -> str:
    return f"✅ kotbot подключён, вход: {_STRATEGY_LABELS.get(strategy, 'другой')}."


@router.message(or_f(Command("link_kotbot"), Command("kotbot")))
@router.callback_query(F.data == "go:link_kotbot")
async def start_link(event: Message | CallbackQuery, state: FSMContext) -> None:
    """Начать сценарий: предупредить о мок-режиме и показать выбор стратегии."""
    if not api_client.kotbot_configured():
        screen.note(event, _MOCK_NOTICE)
    await state.set_state(LinkKotbot.choosing_strategy)
    await screen.show(
        event, "Как входить на kotbot.ru?", kotbot_strategy_keyboard(), back="nav:settings"
    )


@router.callback_query(StateFilter(LinkKotbot.choosing_strategy), F.data.startswith("kotbot:"))
async def choose_strategy(callback: CallbackQuery, state: FSMContext) -> None:
    """Выбор стратегии кнопкой: почта / VK / отмена."""
    parts = (callback.data or "").split(":")
    action = parts[1] if len(parts) > 1 else ""

    if action == "cancel":
        await state.clear()
        await screen.show(callback, "Вход отменён.")
        return

    if action not in _STRATEGY_LABELS:
        await screen.ack(callback)
        return

    await state.update_data(strategy=action)
    await state.set_state(LinkKotbot.entering_login)
    await screen.show(callback, _LOGIN_PROMPTS[action])


@router.message(LinkKotbot.entering_login, F.text)
async def enter_login(message: Message, state: FSMContext) -> None:
    """Принять логин, запросить пароль."""
    if message.from_user is None:
        return
    login = (message.text or "").strip()
    await screen.delete_secret(message)
    step_secrets.put(message.from_user.id, login=login)
    await state.set_state(LinkKotbot.entering_password)
    await screen.show(message, _PASSWORD_PROMPT)


@router.message(LinkKotbot.entering_password, F.text)
async def enter_password(message: Message, state: FSMContext) -> None:
    """Принять пароль, удалить его из чата, начать вход через kotbot-сервис."""
    if message.from_user is None:
        return
    password = (message.text or "").strip()
    await screen.delete_secret(message)
    logger.info("link_kotbot: received password %s", _redact(password))

    login = step_secrets.get(message.from_user.id).get("login")
    step_secrets.drop(message.from_user.id)
    if not api_client.kotbot_configured():
        await state.clear()
        await screen.show(message, _MOCK_NOTICE)
        return

    data = await state.get_data()
    strategy = str(data.get("strategy", "email"))
    if login is None:
        await state.clear()
        await screen.show(message, step_secrets.LOST)
        return
    await screen.busy(message, _SIGNING_IN)
    try:
        result = await api_client.kotbot_start_auth(strategy, login, password)
    except KotbotAuthError as exc:
        await state.clear()
        await screen.show(message, _hint(exc.code))
        return
    except KotbotUnavailable:
        await state.clear()
        await screen.show(message, _UNAVAILABLE)
        return

    if result.status == "code_required":
        step_secrets.put(message.from_user.id, attempt_id=result.attempt_id or "")
        await state.set_state(LinkKotbot.entering_code)
        prompt = f"{result.hint}\n{_CODE_PROMPT}" if result.hint else _CODE_PROMPT
        await screen.show(message, prompt)
        return

    await state.clear()
    await screen.show(message, _success_text(strategy))


@router.message(LinkKotbot.entering_code, F.text)
async def enter_code(message: Message, state: FSMContext) -> None:
    """Принять код подтверждения, удалить его из чата, завершить вход."""
    if message.from_user is None:
        return
    code = (message.text or "").strip()
    await screen.delete_secret(message)
    logger.info("link_kotbot: received confirmation code %s", _redact(code))

    if not api_client.kotbot_configured():
        await state.clear()
        await screen.show(message, _MOCK_NOTICE)
        return

    data = await state.get_data()
    strategy = str(data.get("strategy", "email"))
    attempt_id = step_secrets.get(message.from_user.id).get("attempt_id")
    step_secrets.drop(message.from_user.id)
    if attempt_id is None:
        await state.clear()
        await screen.show(message, step_secrets.LOST)
        return
    await screen.busy(message, _SIGNING_IN)
    try:
        await api_client.kotbot_submit_code(attempt_id, code)
    except KotbotAuthError as exc:
        await state.clear()
        await screen.show(message, _hint(exc.code))
        return
    except KotbotUnavailable:
        await state.clear()
        await screen.show(message, _UNAVAILABLE)
        return

    await state.clear()
    await screen.show(message, _success_text(strategy))
