"""Уведомления оператору из ядра — без прямой зависимости от Telegram.

Ядро не импортирует aiogram (headless-инвариант). Канал доставки регистрирует
колбэк `register_operator_notifier(send_message)`; ядро зовёт его через
`notify_operator_brief_received`. Если колбэк не зарегистрирован (например, бот
не поднят) — тихо логируем и выходим, приём брифа от этого не падает.

ПДн клиента (контакт, имя) в логах маскируются (CLAUDE.md 1.1).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

logger = logging.getLogger(__name__)

# Колбэк отправки сообщения оператору: (text) либо (text, buttons) -> awaitable.
# Регистрируется при старте ядра, чтобы сам модуль не знал про Telegram.
OperatorSender = Callable[..., Awaitable[None]]

_CALLBACK_LIMIT = 64  # байт, ограничение Telegram


@dataclass(frozen=True, slots=True)
class NotifyButton:
    """Кнопка под уведомлением. Только открывает экран бота, ничего не выполняет.

    С `id` — экран одной записи (`go:<action>:<id>`, действия перечислены в
    `bot/handlers/notify_go.py`), без него — раздел бота (`go:<action>`).
    """

    label: str
    action: str
    id: int | None = None

    def __post_init__(self) -> None:
        if len(self.callback_data.encode()) > _CALLBACK_LIMIT:
            raise ValueError(f"callback_data is too long: {self.action}")

    @property
    def callback_data(self) -> str:
        return f"go:{self.action}" if self.id is None else f"go:{self.action}:{self.id}"


_sender: OperatorSender | None = None


def register_operator_notifier(sender: OperatorSender) -> None:
    """Зарегистрировать колбэк отправки сообщений оператору (зовёт канал при старте)."""
    global _sender
    _sender = sender


def add_operator_notifier(sender: OperatorSender) -> None:
    """Добавить ещё один канал: уведомление уйдёт и в него, и в прежний."""
    previous = _sender
    if previous is None:
        register_operator_notifier(sender)
        return

    async def both(*args: object) -> None:
        for result in await asyncio.gather(previous(*args), sender(*args), return_exceptions=True):
            if isinstance(result, Exception):
                logger.error("operator notice failed in one channel: %s", type(result).__name__)

    register_operator_notifier(both)


def reset_operator_notifier() -> None:
    """Сбросить колбэк (используется в тестах)."""
    global _sender
    _sender = None


async def notify_operator(text: str, buttons: Sequence[NotifyButton] = ()) -> None:
    """Отправить оператору произвольное сообщение (напр. о реферале). No-op без колбэка."""
    if _sender is None:
        logger.info("operator notifier not registered; skip notice")
        return
    try:
        await (_sender(text, buttons) if buttons else _sender(text))
    except Exception:  # noqa: BLE001 — уведомление не должно ронять вызывающую операцию
        logger.exception("failed to send operator notice")


def mask_pii(value: str) -> str:
    """Замаскировать ПДн для логов: оставить края, середину скрыть.

    `ivan@mail.ru` → `iv***@mail.ru`-подобно; короткие значения → `***`.
    Точная форма не важна — важно не писать контакт целиком в лог.
    """
    if "@" in value:
        local, _, domain = value.partition("@")
        head = local[:2] if len(local) > 2 else local[:1]
        return f"{head}***@{domain}"
    if len(value) <= 4:
        return "***"
    return f"{value[:2]}***{value[-2:]}"


async def notify_operator_brief_received(
    *,
    client_name: str,
    variant: str,
    contact_value: str | None = None,
    brief_id: int | None = None,
) -> None:
    """Сообщить оператору, что клиент прислал бриф.

    Формат по §8.3 спеки. Контакт в логах маскируется; в самом сообщении оператору
    имя клиента показываем (это его рабочая информация), но в лог пишем маску.
    """
    variant_label = "физлицо" if variant == "individual" else "сообщество"
    text = f"📥 Клиент «{client_name}» прислал анкету ({variant_label})."
    buttons = [NotifyButton("📄 Открыть анкету", "brief", brief_id)] if brief_id else []

    if _sender is None:
        logger.info(
            "operator notifier not registered; skip brief-received notice for %s",
            mask_pii(contact_value or client_name),
        )
        return

    try:
        await (_sender(text, buttons) if buttons else _sender(text))
    except Exception:  # noqa: BLE001 — уведомление не должно ронять приём брифа
        logger.exception(
            "failed to notify operator about brief from %s",
            mask_pii(contact_value or client_name),
        )
