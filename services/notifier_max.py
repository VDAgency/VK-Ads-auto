"""Уведомления оператору в MAX — рядом с Telegram (`services/notifier_telegram.py`).

Ядро шлёт каждое уведомление во все настроенные мессенджеры.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence

from config.settings import Settings, get_settings
from integrations.max_api import TEXT_LIMIT, MaxApi, MaxApiError, callback_button, keyboard

from services.notifier import NotifyButton, OperatorSender, add_operator_notifier

logger = logging.getLogger(__name__)

_TIMEOUT = 10.0


def build_max_sender(token: str, max_ids: Iterable[int]) -> OperatorSender:
    """Колбэк отправки каждому оператору. Сбой по одному не мешает остальным."""
    people = sorted(max_ids)

    async def send(text: str, buttons: Sequence[NotifyButton] = ()) -> None:
        rows = [[callback_button(b.label, b.callback_data)] for b in buttons]
        body = {"text": text[:TEXT_LIMIT], "attachments": keyboard(rows)}
        api = MaxApi(token, timeout=_TIMEOUT)
        try:
            for person in people:
                try:
                    await api.call("POST", "/messages", params={"user_id": person}, json=body)
                except MaxApiError as exc:
                    logger.warning("max message is not sent: HTTP %s", exc.status)
        finally:
            await api.close()

    return send


def register_max_notifier(settings: Settings | None = None) -> None:
    """Добавить MAX к уведомлениям оператору. Без токена или операторов — ничего."""
    settings = settings or get_settings()
    token = settings.max_bot_token.get_secret_value()
    # Убрали человека из операторов: пара осталась, но имена клиентов ему больше не шлём.
    people = [m for m, person in settings.operator_max_ids.items() if settings.is_operator(person)]
    if token and people:
        add_operator_notifier(build_max_sender(token, people))
