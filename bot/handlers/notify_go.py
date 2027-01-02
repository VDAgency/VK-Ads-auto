"""Кнопки уведомлений оператору: `go:<действие>:<id>` (spec 2027-01-02 §9, AC21).

Только открывают экран, ничего не выполняют: уведомление могло устареть. Пишет их ядро
(`services/notifier.py: NotifyButton`), действие без `id` — это раздел бота, его
обрабатывает модуль раздела.

| Действие | `id`              | Что открывает              |
|----------|-------------------|----------------------------|
| `brief`  | анкета            | анкета с ответами          |
| `key`    | запрос ключей     | запрос ключей              |
| `adacc`  | рекламный кабинет | этот рекламный кабинет     |

`go:client:<id>` и `go:campaign:<id>` — обычные экраны разделов «Клиенты» и «Реклама».
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Final

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from bot.access import OperatorOnly
from bot.handlers.ad_accounts import show_account
from bot.handlers.brief_card import open_brief
from bot.handlers.key_requests import open_request
from bot.handlers.menu import show_stale

router = Router(name="notify_go")
router.message.filter(OperatorOnly())
router.callback_query.filter(OperatorOnly())


def _as(callback: CallbackQuery, data: str) -> CallbackQuery:
    """То же нажатие с другой `callback_data`: экран открывает его собственный хендлер."""
    return callback.model_copy(update={"data": data})


async def _brief(callback: CallbackQuery, record_id: int, state: FSMContext) -> None:
    await open_brief(_as(callback, f"brief:{record_id}"), state)


async def _key(callback: CallbackQuery, record_id: int, _state: FSMContext) -> None:
    await open_request(_as(callback, f"keys:open:{record_id}"))


async def _adacc(callback: CallbackQuery, record_id: int, _state: FSMContext) -> None:
    await show_account(callback, record_id)


_OPEN: Final[dict[str, Callable[[CallbackQuery, int, FSMContext], Awaitable[None]]]] = {
    "brief": _brief,
    "key": _key,
    "adacc": _adacc,
}


@router.callback_query(F.data.regexp(r"^go:\w+:\d+$"))
async def open_from_notification(callback: CallbackQuery, state: FSMContext) -> None:
    _, action, record_id = (callback.data or "").split(":")
    handler = _OPEN.get(action)
    if handler is None:
        await show_stale(callback)
        return
    await handler(callback, int(record_id), state)
