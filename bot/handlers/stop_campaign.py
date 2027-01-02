"""Остановка кампании: список с кнопками и `/stop_campaign <id>` (spec 2026-07-17 §5).

Тонкий хендлер: берём номер кампании из кнопки или аргумента и зовём ядро
(`POST /api/v1/campaigns/{id}/stop`) — вся логика (скоуп тенанта, выбор канала,
вызов площадки, смена статуса) живёт в `services/launch_service`.
Ответы честные: если площадку останавливать было нечего или канал не принял
остановку — говорим прямо, успех не имитируем (CLAUDE.md §7).
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, Message

from bot import api_client, screen
from bot.access import OperatorOnly
from bot.api_client import CampaignNotFound, CampaignStopFailed, CoreUnavailable
from bot.keyboards import buttons

router = Router(name="stop_campaign")
router.message.filter(OperatorOnly())
router.callback_query.filter(OperatorOnly())

_BY_NUMBER = "Остановить по номеру можно командой, например: /stop_campaign 12"
_NOT_FOUND = "Кампания не найдена. Проверьте номер: /stop_campaign 12"
_STOP_FAILED = (
    "⚠️ Канал не принял остановку — кампания могла остаться запущенной.\n"
    "Проверьте канал (VK API / kotbot) и повторите."
)
_UNAVAILABLE = "Сервис временно недоступен, попробуйте позже."


_FINISHED = ("stopped", "failed")
_STATUS_RU = {"prepared": "подготовлена", "launched": "запущена", "moderation": "на модерации"}
_MAX_BUTTONS = 30


def _parse_campaign_id(args: str | None) -> int | None:
    """Номер кампании из аргумента команды; `None` — аргумента нет или он не число."""
    raw = (args or "").strip()
    return int(raw) if raw.isdigit() else None


async def _show_list(event: Message | CallbackQuery, operator_id: int) -> None:
    try:
        items = await api_client.list_campaigns(operator_id)
    except CoreUnavailable:
        await screen.show(event, f"{_UNAVAILABLE}\n\n{_BY_NUMBER}", back="nav:ads")
        return
    active = [item for item in items if item.status not in _FINISHED]
    if not active:
        await screen.show(event, "Активных кампаний нет, останавливать нечего.", back="nav:ads")
        return
    rows = [
        (
            f"№{item.id} · {item.client_name or 'без имени'} · "
            f"{_STATUS_RU.get(item.status, item.status)}"[:60],
            f"stop:ask:{item.id}",
        )
        for item in active[:_MAX_BUTTONS]
    ]
    text = "⏹ Какую кампанию остановить?"
    if len(active) > _MAX_BUTTONS:
        text += f"\n\nПоказаны последние {_MAX_BUTTONS}. {_BY_NUMBER}"
    await screen.show(event, text, buttons(*rows), back="nav:ads")


@router.callback_query(F.data == "go:stop_campaign")
async def choose_campaign(callback: CallbackQuery) -> None:
    """Кнопка раздела: список активных кампаний."""
    await _show_list(callback, callback.from_user.id)


@router.callback_query(F.data.regexp(r"^stop:ask:\d+$"))
async def confirm_stop(callback: CallbackQuery) -> None:
    campaign_id = int((callback.data or "").rsplit(":", 1)[1])
    await screen.show(
        callback,
        f"Остановить кампанию №{campaign_id}? Показы рекламы прекратятся.",
        buttons(("⏹ Да, остановить", f"stop:do:{campaign_id}")),
        back="go:stop_campaign",
    )


@router.callback_query(F.data.regexp(r"^stop:do:\d+$"))
async def stop_confirmed(callback: CallbackQuery) -> None:
    await _stop(callback, int((callback.data or "").rsplit(":", 1)[1]))


@router.message(Command("stop_campaign"))
async def stop_campaign(message: Message, command: CommandObject) -> None:
    """`/stop_campaign 12` останавливает сразу, без номера показывает список."""
    campaign_id = _parse_campaign_id(command.args)
    if campaign_id is not None:
        await _stop(message, campaign_id)
    elif command.args or message.from_user is None:
        await screen.show(message, _BY_NUMBER, back="nav:ads")
    else:
        await _show_list(message, message.from_user.id)


async def _stop(event: Message | CallbackQuery, campaign_id: int) -> None:
    """Остановить кампанию и отчитаться оператору."""
    retry = buttons((screen.BTN_RETRY, f"stop:do:{campaign_id}"))
    await screen.busy(event, "⏳ Останавливаю кампанию…")
    try:
        result = await api_client.stop_campaign(campaign_id)
    except CampaignNotFound:
        await screen.show(event, _NOT_FOUND, back="nav:ads")
        return
    except CampaignStopFailed:
        await screen.show(event, _STOP_FAILED, retry, back="nav:ads")
        return
    except CoreUnavailable:
        await screen.show(event, _UNAVAILABLE, retry, back="nav:ads")
        return
    if result.external_id is None:
        await screen.show(
            event,
            f"⏹ Кампания №{result.campaign_id} помечена как остановленная.\n"
            "На площадке останавливать было нечего: у кампании нет внешнего id "
            "(она не создавалась в VK/kotbot).",
            back="nav:ads",
        )
        return
    await screen.show(
        event,
        f"⏹ Кампания №{result.campaign_id} остановлена на площадке (id {result.external_id}). "
        "Показы прекращены, деньги не тратятся.",
        back="nav:ads",
    )
