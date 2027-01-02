"""Кнопки уведомлений оператору: `go:<действие>:<id>` (spec 2027-01-02 §9, AC21).

Только открывают экран, ничего не выполняют: уведомление могло устареть. Пишет их ядро
(`services/notifier.py: NotifyButton`), действие без `id` — это раздел бота, его
обрабатывает модуль раздела.

| Действие   | `id`                  | Что открывает сейчас          |
|------------|-----------------------|-------------------------------|
| `brief`    | анкета                | карточка анкеты               |
| `client`   | клиент                | подсказка: карточка на сайте  |
| `campaign` | кампания              | список активных кампаний      |
| `key`      | запрос ключей         | запрос ключей                 |
| `adacc`    | рекламный кабинет     | список рекламных кабинетов    |

Полные экраны клиента, кампании и кабинета подключит ЕК-8: достаточно поправить `_OPEN`.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Final

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from bot import screen
from bot.access import OperatorOnly
from bot.handlers.ad_accounts import cabinets_command
from bot.handlers.brief_card import open_brief
from bot.handlers.key_requests import open_request
from bot.handlers.menu import show_stale
from bot.handlers.stop_campaign import choose_campaign
from bot.keyboards import buttons

router = Router(name="notify_go")
router.message.filter(OperatorOnly())
router.callback_query.filter(OperatorOnly())


def _as(callback: CallbackQuery, data: str) -> CallbackQuery:
    """То же нажатие с другой `callback_data`: экран открывает его собственный хендлер."""
    return callback.model_copy(update={"data": data})


async def _brief(callback: CallbackQuery, record_id: int, state: FSMContext) -> None:
    await open_brief(_as(callback, f"brief:{record_id}"), state)


async def _client(callback: CallbackQuery, record_id: int, _state: FSMContext) -> None:
    await screen.show(
        callback,
        f"👤 Клиент №{record_id}\n\nКарточка клиента пока открывается только в панели "
        "управления на сайте, в разделе «Клиенты».",
        buttons(("🔐 Получить ссылку для входа", "go:admin")),
        back="nav:clients",
    )


async def _campaign(callback: CallbackQuery, _record_id: int, _state: FSMContext) -> None:
    await choose_campaign(callback)


async def _key(callback: CallbackQuery, record_id: int, _state: FSMContext) -> None:
    await open_request(_as(callback, f"keys:open:{record_id}"))


async def _adacc(callback: CallbackQuery, _record_id: int, state: FSMContext) -> None:
    await cabinets_command(callback, state)


_OPEN: Final[dict[str, Callable[[CallbackQuery, int, FSMContext], Awaitable[None]]]] = {
    "brief": _brief,
    "client": _client,
    "campaign": _campaign,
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
