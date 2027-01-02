"""Транспорт по умолчанию для `services/notifier.py` — Telegram Bot API по HTTP.

Тонкий адаптер к методу `sendMessage` Telegram Bot API на httpx, без aiogram —
ядро остаётся headless (инвариант CLAUDE.md 1.3). Регистрируется в lifespan
ядра (`core/app.py`), потому что `POST /briefs` живёт в процессе `api`, а бот —
отдельный процесс: колбэк, зарегистрированный ботом, ядру недоступен.

Токен бота — секрет: в логи не пишем ни URL запроса, ни текст httpx-исключений
(и то и другое содержит токен) — только тип ошибки. Telegram ID получателя тоже не
пишем: через эту же функцию идут сообщения клиентам.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence
from typing import Any

import httpx
from config.settings import Settings, get_settings

from services.notifier import NotifyButton, OperatorSender, register_operator_notifier

logger = logging.getLogger(__name__)

# Событие редкое (приём брифа) — клиент создаётся на каждую отправку.
_TIMEOUT = 10.0


async def send_telegram_message(
    bot_token: str, chat_id: int, text: str, reply_markup: dict[str, Any] | None = None
) -> bool:
    """Отправить сообщение от бота. `False` — не настроено или Telegram не принял."""
    if not bot_token:
        return False
    body: dict[str, Any] = {"chat_id": chat_id, "text": text}
    if reply_markup is not None:
        body["reply_markup"] = reply_markup
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            response = await client.post(
                f"https://api.telegram.org/bot{bot_token}/sendMessage", json=body
            )
    except Exception as exc:  # noqa: BLE001 — уведомление не должно ронять действие
        # str(exc) у httpx-ошибок содержит URL с токеном — логируем
        # только тип исключения.
        logger.warning("telegram message is not sent: %s", type(exc).__name__)
        return False
    if not response.is_success:
        logger.warning("telegram message is not sent: HTTP %s", response.status_code)
    return response.is_success


def build_operator_sender(bot_token: str, operator_ids: Iterable[int]) -> OperatorSender:
    """Собрать колбэк отправки текста каждому оператору через Bot API.

    Сбой по одному получателю не блокирует остальных; исключения наружу не
    пробрасываются (уведомление не должно ронять приём брифа).
    """
    chat_ids = list(operator_ids)

    async def send(text: str, buttons: Sequence[NotifyButton] = ()) -> None:
        keyboard = [[{"text": b.label, "callback_data": b.callback_data}] for b in buttons]
        markup = {"inline_keyboard": keyboard} if keyboard else None
        for chat_id in chat_ids:
            await send_telegram_message(bot_token, chat_id, text, markup)

    return send


def register_telegram_notifier(settings: Settings | None = None) -> None:
    """Зарегистрировать Telegram-транспорт уведомлений оператору в ядре.

    Без токена бота или списка операторов — no-op (тестовое/недонастроенное
    окружение): приём брифов работает, уведомления просто не отправляются.
    """
    settings = settings or get_settings()
    token = settings.bot_token.get_secret_value()
    if not token or not settings.operator_telegram_ids:
        logger.info("telegram notifier not configured; operator notifications disabled")
        return
    # sorted() — детерминированный порядок получателей (стабильность тестов).
    sender = build_operator_sender(token, sorted(settings.operator_telegram_ids))
    register_operator_notifier(sender)
