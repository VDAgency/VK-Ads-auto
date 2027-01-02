"""Раздел «Реклама»: с чего начать запуск, список кампаний, показы и остановка (spec §7, §8.2).

Кампания создаётся остановленной. Показы включает отдельная кнопка на экране, где видно
бюджет, срок и рекламный кабинет.
"""

from __future__ import annotations

from typing import Any, Final

from aiogram import F, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, Message

from bot import core_client, screen
from bot.access import OperatorOnly
from bot.api_client import CoreUnavailable
from bot.core_client import LONG_TIMEOUT, CoreRefused
from bot.handlers.clients import VARIANTS
from bot.keyboards import buttons
from bot.ui import Event, Rows, ask, button, day, h, keyboard, page_note, page_row, plain, rub

router = Router(name="campaigns")
router.message.filter(OperatorOnly())
router.callback_query.filter(OperatorOnly())

PER_PAGE: Final = 8
LIST_CD: Final = "go:campaigns"
STATUS: Final = {
    "prepared": "⏸ готова, показы выключены",
    "launched": "▶️ показы идут",
    "moderation": "🔎 на проверке в VK",
    "stopped": "⏹ остановлена",
    "failed": "⚠️ не создалась",
}
_LOST_START: Final = (
    "⚠️ Ответ не пришёл. Показы могли включиться, тогда деньги уже тратятся.\n\n"
    "Проверьте состояние кампании или сразу остановите показы."
)
_LOST_STOP: Final = (
    "⚠️ Ответ не пришёл. Остановка могла не пройти, показы могут продолжаться.\n\n"
    "Проверьте состояние кампании или остановите её ещё раз."
)
_RUNNING: Final = ("launched", "moderation")
_TABS: Final = {
    "all": ("Все", ()),
    "on": ("Идут", _RUNNING),
    "ready": ("Готовы", ("prepared",)),
    "off": ("Закончены", ("stopped", "failed")),
}


def _campaign_id(callback: CallbackQuery) -> int:
    return int((callback.data or "").split(":")[2])


# --- с чего начать ---------------------------------------------------------------


@router.callback_query(F.data == "go:newad")
async def start_ad(callback: CallbackQuery) -> None:
    """Запуск начинается с анкеты: свежие сверху, либо через клиента."""
    data = await ask(
        callback,
        "GET",
        "/admin/briefs",
        params={"status": "all"},
        operator_id=callback.from_user.id,
        retry="go:newad",
        back="nav:ads",
    )
    if data is None:
        return
    rows: Rows = [
        [
            button(
                f"📄 {item['client_name'] or 'без имени'} · {day(item['created_at'])} · "
                f"№{item['brief_id']}",
                f"brief:{item['brief_id']}",
            )
        ]
        for item in data["items"][:PER_PAGE]
    ]
    rows.append([button("👥 Выбрать клиента", "go:clients")])
    text = (
        "Выберите анкету, свежие сверху. Дальше проверьте ответы и загрузите картинку или видео."
        if data["items"]
        else "Анкет пока нет. Отправьте клиенту анкету: реклама собирается из его ответов."
    )
    await screen.show(
        callback,
        f"🚀 Новая реклама\n\n{text}",
        keyboard(rows),
        here="go:newad",
        back="nav:ads",
        howto="new_ad",
    )


@router.callback_query(F.data.regexp(r"^go:newad:\d+$"))
async def start_client_ad(callback: CallbackQuery) -> None:
    client_id = _campaign_id(callback)
    here = f"go:newad:{client_id}"
    card = await ask(callback, "GET", f"/clients/{client_id}", retry=here)
    if card is None:
        return
    if not card["briefs"]:
        await screen.show(
            callback,
            f"🚀 У клиента «{card['display_name']}» ещё нет анкеты.\n\n"
            "Реклама собирается из ответов анкеты, поэтому начните с неё.",
            buttons(("📨 Отправить анкету", f"go:cinv:{client_id}")),
            here=here,
            back=f"go:client:{client_id}",
            howto="new_ad",
        )
        return
    rows: Rows = []
    connected = card["connection"]["state"] == "connected"
    if not connected:
        rows.append([button("🔌 Подключить кабинет", f"go:conn:{client_id}")])
    rows += [
        [
            button(
                f"📄 №{brief['id']} от {day(brief['created_at'])} · "
                f"{VARIANTS.get(brief['variant'], 'анкета')}",
                f"brief:{brief['id']}",
            )
        ]
        for brief in card["briefs"][:PER_PAGE]
    ]
    warning = (
        ""
        if connected
        else "⚠️ Свой рекламный кабинет у клиента ещё не подключён. Сначала подключите его.\n\n"
    )
    await screen.show(
        callback,
        f"🚀 Новая реклама: {card['display_name']}\n\n{warning}По какой анкете запускаем? "
        "Свежая сверху.",
        keyboard(rows),
        here=here,
        back=f"go:client:{client_id}",
        howto="new_ad",
    )


# --- список ----------------------------------------------------------------------


async def show_campaigns(
    event: Event, tab: str = "all", page: int = 1, client_id: int | None = None
) -> None:
    link = f"go:camps:{client_id}~{{page}}" if client_id else f"{LIST_CD}~{tab}:{{page}}"
    here = link.format(page=page)
    parent = f"go:client:{client_id}" if client_id else "nav:ads"
    params: dict[str, Any] = {"page": page, "per_page": PER_PAGE, "status": list(_TABS[tab][1])}
    if client_id:
        params["client_id"] = client_id
    data = await ask(event, "GET", "/campaigns", params=params, retry=here, back=parent)
    if data is None:
        return
    rows: Rows = [
        [
            button(
                # Имя последним: длинное обрежется, а состояние останется видно.
                f"№{item['id']} · {STATUS.get(item['status'], 'состояние неизвестно')} · "
                f"{item['client_name'] or 'без имени'}",
                f"go:campaign:{item['id']}",
            )
        ]
        for item in data["items"]
    ]
    rows += page_row(page, data["pages"], link)
    if not client_id:
        rows.append(
            [
                button(f"• {label} •" if key == tab else label, f"{LIST_CD}~{key}:1")
                for key, (label, _) in _TABS.items()
            ]
        )
    rows.append([button("🚀 Новая реклама", f"go:newad:{client_id}" if client_id else "go:newad")])
    text = (
        f"Всего: {data['total']}. Нажмите на кампанию, чтобы включить показы, остановить их "
        "или посмотреть цифры."
        if data["items"]
        else "Здесь пока пусто."
    )
    await screen.show(
        event,
        f"📋 Кампании\n\n{text}{page_note(page, data['pages'])}",
        keyboard(rows),
        here=here,
        back=parent,
        howto="campaigns",
    )


@router.message(Command("campaigns"))
@router.callback_query(F.data == LIST_CD)
async def open_campaigns(event: Event) -> None:
    await show_campaigns(event)


@router.callback_query(F.data.regexp(r"^go:campaigns~(all|on|ready|off):\d+$"))
async def turn_campaigns(callback: CallbackQuery) -> None:
    tab, page = (callback.data or "").split("~")[1].split(":")
    await show_campaigns(callback, tab, int(page))


@router.callback_query(F.data.regexp(r"^go:camps:\d+(~\d+)?$"))
async def open_client_campaigns(callback: CallbackQuery) -> None:
    path, _, page = (callback.data or "").partition("~")
    await show_campaigns(callback, page=int(page or 1), client_id=int(path.split(":")[2]))


# --- карточка --------------------------------------------------------------------


def _plan_lines(preview: dict[str, Any]) -> list[str]:
    """Бюджет, срок и рекламный кабинет: одинаковы в карточке и перед включением показов."""
    budget = preview["daily_budget_rub"]
    account = preview["ad_account_title"]
    lines = [
        f"💰 Бюджет в день: {rub(budget)}" if budget is not None else "💰 Бюджет в день: не указан",
        f"📅 Срок: {preview['term_days']} дн., последний день {day(preview['end_date'])}"
        if preview["term_days"] and preview["end_date"]
        else "📅 Срок: не указан",
        f"💼 Рекламный кабинет: {h(account)}" if account else "💼 Рекламный кабинет: не выбран",
    ]
    return lines


async def _numbers(campaign_id: int) -> tuple[dict[str, Any], str]:
    """Клиент и короткие цифры. Без аналитики карточка тоже полезна."""
    try:
        data = await core_client.request(
            "GET", "/analytics", params={"period": "all", "campaign_id": campaign_id}
        )
    except (CoreRefused, CoreUnavailable):
        return {}, "📊 Цифры сейчас недоступны."
    line: dict[str, Any] = next(iter(data["campaigns"]), {})
    metrics = data["metrics"]
    if not data["has_data"] or metrics is None:
        return line, "📊 Пока нет данных."
    return line, (
        f"📊 Потрачено {rub(metrics['spent'])}, показов {metrics['shows']}, "
        f"кликов {metrics['clicks']}, результатов {metrics['results']}"
    )


async def show_campaign(event: Event, campaign_id: int) -> None:
    here = f"go:campaign:{campaign_id}"
    preview = await ask(
        event, "GET", f"/campaigns/{campaign_id}/start-preview", retry=here, back=LIST_CD
    )
    if preview is None:
        return
    line, numbers = await _numbers(campaign_id)
    status = preview["status"]
    lines = [f"🚀 <b>Кампания №{campaign_id}</b>", h(preview["name"]), ""]
    if line.get("client_name"):
        lines.append(f"👤 Клиент: {h(line['client_name'])}")
    lines.append(f"Состояние: {STATUS.get(status, 'неизвестно')}")
    lines += [*_plan_lines(preview), numbers]
    rows: list[tuple[str, str]] = []
    if status in _RUNNING:
        rows.append(_stop_button(campaign_id))
    elif preview["can_start"]:
        rows.append(("▶️ Включить показы", f"go:start:{campaign_id}"))
    elif status != "failed" and preview["blocker_message"]:
        lines += ["", f"⚠️ {h(plain(preview['blocker_message']))}"]
    rows.append(("📊 Аналитика", f"go:an:m:{campaign_id}"))
    if line.get("client_id"):
        rows.append(("👤 Карточка клиента", f"go:client:{line['client_id']}"))
    await screen.show(
        event,
        "\n".join(lines),
        buttons(*rows),
        parse_mode="HTML",
        here=here,
        back=LIST_CD,
        howto="campaign",
    )


@router.callback_query(F.data.regexp(r"^go:campaign:\d+$"))
async def open_campaign(callback: CallbackQuery) -> None:
    await show_campaign(callback, _campaign_id(callback))


# --- показы ----------------------------------------------------------------------


def _stop_button(campaign_id: int) -> tuple[str, str]:
    return "⏹ Остановить показы", f"go:stop:{campaign_id}"


async def _switch(
    callback: CallbackQuery, campaign_id: int, action: str, busy: str
) -> dict[str, Any] | None:
    """Включить или остановить. При любом неясном исходе остановка остаётся под рукой.

    Повтор только через экран с вопросом: ответ мог потеряться уже после действия.
    """
    await screen.busy(callback, busy)
    check = ("🔎 Проверить состояние", f"go:campaign:{campaign_id}")
    try:
        return await core_client.request(
            "POST", f"/campaigns/{campaign_id}/{action}", timeout=LONG_TIMEOUT
        )
    except CoreUnavailable:
        text = _LOST_START if action == "start" else _LOST_STOP
        rows = [_stop_button(campaign_id), check]
    except CoreRefused as exc:
        text = f"⚠️ {plain(exc.text)}"
        if exc.code == "campaign_not_found":
            rows = []
        elif action == "stop" or exc.code in ("start_uncertain", "already_running"):
            rows = [_stop_button(campaign_id), check]
        else:
            rows = [(screen.BTN_RETRY, f"go:start:{campaign_id}"), check]
    await screen.show(callback, text, buttons(*rows), back=LIST_CD, howto="stop_ads")
    return None


@router.callback_query(F.data.regexp(r"^go:start:\d+$"))
async def preview_start(callback: CallbackQuery) -> None:
    """Последняя проверка перед тем, как начнут тратиться деньги."""
    campaign_id = _campaign_id(callback)
    here = f"go:start:{campaign_id}"
    preview = await ask(callback, "GET", f"/campaigns/{campaign_id}/start-preview", retry=here)
    if preview is None:
        return
    lines = [f"▶️ <b>Включить показы кампании №{campaign_id}?</b>", "", *_plan_lines(preview), ""]
    rows = []
    if preview["can_start"]:
        lines.append("После включения VK начнёт тратить деньги с этого рекламного кабинета.")
        rows.append(("▶️ Да, включить показы", f"camp:start:{campaign_id}"))
    else:
        reason = preview["blocker_message"] or "Сейчас включить показы нельзя."
        lines.append(f"⚠️ {h(plain(reason))}")
        if preview["status"] in _RUNNING:
            rows.append(_stop_button(campaign_id))
    await screen.show(
        callback,
        "\n".join(lines),
        buttons(*rows),
        parse_mode="HTML",
        here=here,
        back=f"go:campaign:{campaign_id}",
        howto="start_ads",
    )


@router.callback_query(F.data.regexp(r"^camp:start:\d+$"))
async def start_campaign(callback: CallbackQuery) -> None:
    campaign_id = _campaign_id(callback)
    done = await _switch(
        callback,
        campaign_id,
        "start",
        "⏳ Включаю показы. Это может занять пару минут, дождитесь ответа.",
    )
    if done is not None:
        screen.note(callback, "✅ Показы включены. Первые цифры появятся в течение дня.")
        await show_campaign(callback, campaign_id)


@router.message(Command("stop_campaign"))
async def stop_command(message: Message, command: CommandObject) -> None:
    """`/stop_campaign 12` спрашивает о кампании 12, без номера показывает идущие."""
    raw = (command.args or "").strip()
    if raw.isascii() and raw.isdigit() and len(raw) < 10:
        await _confirm_stop(message, int(raw))
    else:
        await show_campaigns(message, "on")


@router.callback_query(F.data == "go:stop_campaign")
async def choose_to_stop(callback: CallbackQuery) -> None:
    await show_campaigns(callback, "on")


@router.callback_query(F.data.regexp(r"^go:stop:\d+$"))
async def confirm_stop(callback: CallbackQuery) -> None:
    await _confirm_stop(callback, _campaign_id(callback))


async def _confirm_stop(event: Event, campaign_id: int) -> None:
    await screen.show(
        event,
        f"⏹ Остановить показы кампании №{campaign_id}?\n\nРеклама перестанет показываться, "
        "деньги перестанут тратиться. Потом показы можно включить снова.",
        buttons(("⏹ Да, остановить", f"camp:stop:{campaign_id}")),
        back=f"go:campaign:{campaign_id}",
        howto="stop_ads",
    )


@router.callback_query(F.data.regexp(r"^camp:stop:\d+$"))
async def stop_campaign(callback: CallbackQuery) -> None:
    campaign_id = _campaign_id(callback)
    done = await _switch(callback, campaign_id, "stop", "⏳ Останавливаю показы…")
    if done is not None:
        screen.note(callback, plain(done["message"]))
        await show_campaign(callback, campaign_id)
