"""Общие мелочи разделов: запрос с показом отказа, листание, числа и даты."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from html import escape
from typing import Any, Final

from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot import core_client, screen
from bot.api_client import CoreUnavailable
from bot.core_client import CoreRefused

Event = Message | CallbackQuery
Rows = list[list[InlineKeyboardButton]]

MSK: Final = timezone(timedelta(hours=3))
# Подпись кнопки: длиннее Telegram всё равно обрежет на экране телефона.
_LABEL = 60


def button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text[:_LABEL], callback_data=data)


def keyboard(rows: Rows) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=rows)


def page_row(page: int, pages: int, link: str) -> Rows:
    """Ряд листания. `link` — callback_data с `{page}` на месте номера."""
    row = []
    if page > 1:
        row.append(button("◀ Раньше", link.format(page=page - 1)))
    if page < pages:
        row.append(button("Дальше ▶", link.format(page=page + 1)))
    return [row] if row else []


def page_note(page: int, pages: int) -> str:
    return f"\n\nСтраница {page} из {pages}" if pages > 1 else ""


async def ask(
    event: Event,
    method: str,
    path: str,
    *,
    retry: str | None = None,
    back: str | None = None,
    busy: str | None = None,
    **kwargs: Any,
) -> dict[str, Any] | None:
    """Спросить ядро. Отказ показывает сам и возвращает `None`.

    Состояние диалога не трогает: введённое остаётся, можно прислать ещё раз или нажать
    «Повторить» (`retry` — callback_data этой кнопки). `busy` — текст на время долгого запроса.
    """
    if busy:
        await screen.busy(event, busy)
    try:
        return await core_client.request(method, path, **kwargs)
    except CoreUnavailable:
        markup = keyboard([[button(screen.BTN_RETRY, retry)]]) if retry else None
        await screen.show(event, core_client.UNAVAILABLE, markup, back=back)
    except CoreRefused as exc:
        await screen.show(event, f"⚠️ {plain(exc.text)}", back=back)
    return None


def client_name(item: dict[str, Any]) -> str:
    return str(item.get("display_name") or item.get("full_name") or "без имени")


def contacts(item: dict[str, Any]) -> str:
    return " · ".join(str(item[key]) for key in ("email", "phone", "telegram") if item.get(key))


def plain(text: str) -> str:
    """Убрать из текста ядра названия настроек сервера: человеку они ничего не говорят."""
    return re.sub(r"\s*\([A-Z]+(_[A-Z]+)+\)", "", text)


def h(value: object) -> str:
    """Текст от людей для экрана с HTML."""
    return escape(str(value))


def rub(value: float | str | None) -> str:
    """«1 250 ₽», копейки только если они есть."""
    if value is None:
        return "не указан"
    amount = float(value)
    text = f"{amount:,.0f}" if amount == int(amount) else f"{amount:,.2f}"
    return text.replace(",", " ").replace(".", ",") + " ₽"


def day(value: str | None) -> str:
    """Дата из ISO-строки ядра: «05.01.2027», моменты — по Москве."""
    if not value:
        return ""
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is not None:
        moment = moment.astimezone(MSK)
    return f"{moment:%d.%m.%Y}"
