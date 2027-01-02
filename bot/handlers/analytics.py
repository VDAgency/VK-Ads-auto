"""Раздел «Аналитика»: итоги, клиенты и кампании за период, сравнение (spec §10).

Адрес экрана: `go:an:<чей отчёт>:<номер>~<период>`. Чей: `t` — всё вместе, `c` — клиент,
`m` — кампания. Период: `7d`, `30d`, `all` либо свои даты `ГГГГММДД-ГГГГММДД`.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any, Final

from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot import core_client, screen
from bot.access import OperatorOnly
from bot.states import AnalyticsDates
from bot.ui import MSK, Event, Rows, ask, button, day, h, keyboard, page_note, page_row, rub

router = Router(name="analytics")
router.message.filter(OperatorOnly())
router.callback_query.filter(OperatorOnly())

PER_PAGE: Final = 8
NO_DATA: Final = "Пока нет данных"
_PERIODS: Final = {"7d": "7 дней", "30d": "30 дней", "all": "Всё время"}
_DEFAULT: Final = "7d"
_DATES_HINT: Final = (
    "📅 Пришлите две даты через дефис: первый и последний день.\n\n"
    "Например: 01.12.2026 - 15.12.2026"
)
_DATE_RE: Final = re.compile(r"(\d{1,2})\.(\d{1,2})\.(\d{4})")
_SCOPE: Final = r"[tcm]:\d+"
_PERIOD: Final = r"(7d|30d|all|\d{8}-\d{8})"


def _params(scope: str, period: str) -> dict[str, Any]:
    kind, number = scope.split(":")
    params: dict[str, Any] = {}
    if kind == "c":
        params["client_id"] = int(number)
    elif kind == "m":
        params["campaign_id"] = int(number)
    if period in _PERIODS:
        return {**params, "period": period}
    first, last = (f"{part[:4]}-{part[4:6]}-{part[6:]}" for part in period.split("-"))
    return {**params, "period": "custom", "from": first, "to": last}


def _change(percent: float | None) -> str:
    """«+12%» к прошлому такому же периоду; сравнить не с чем, значит пусто."""
    if percent is None:
        return ""
    # Половина вверх, как в панели и личном кабинете: `round` дал бы 54 из 54,5.
    whole = int(abs(percent) + 0.5)
    return f" ({'−' if percent < 0 and whole else '+'}{whole}%)"


def _number(value: float) -> str:
    return f"{value:,.0f}".replace(",", " ")


def render_metrics(data: dict[str, Any]) -> list[str]:
    """Цифры отчёта. Нет данных — так и пишем, а не «0 ₽»."""
    metrics = data["metrics"]
    if not data["has_data"] or metrics is None:
        return [NO_DATA + "."]
    comparison = data.get("comparison")
    change = comparison["change_percent"] if comparison else {}
    ctr, price = metrics["ctr"], metrics["cost_per_result"]
    lines = [
        f"💰 Потрачено: {rub(metrics['spent'])}{_change(change.get('spent'))}",
        f"👀 Показы: {_number(metrics['shows'])}{_change(change.get('shows'))}",
        f"👆 Клики: {_number(metrics['clicks'])}{_change(change.get('clicks'))}",
        f"🎯 Результаты: {_number(metrics['results'])}{_change(change.get('results'))}",
    ]
    if ctr is not None:
        share = f"{ctr:.2f}".replace(".", ",")
        lines.append(f"Кликают из увидевших: {share}%{_change(change.get('ctr'))}")
    if price is not None:
        lines.append(f"Цена результата: {rub(price)}{_change(change.get('cost_per_result'))}")
    if comparison:
        lines += [
            "",
            f"В скобках сравнение с прошлым периодом: {day(comparison['date_from'])} - "
            f"{day(comparison['date_to'])}.",
        ]
    if data["incomplete"]:
        lines += ["", "ℹ️ Данные неполные: за часть дней цифр от VK ещё нет."]
    return lines


def _brief_line(item: dict[str, Any]) -> str:
    """Клиент или кампания в списке одной строкой."""
    metrics = item["metrics"]
    if not item["has_data"] or metrics is None:
        return NO_DATA.lower()
    mark = ", неполные данные" if item["incomplete"] else ""
    return f"{rub(metrics['spent'])}, результатов {_number(metrics['results'])}{mark}"


def _range(data: dict[str, Any]) -> str:
    if data["date_from"] is None:
        return "за всё время"
    return f"{day(data['date_from'])} - {day(data['date_to'])}"


def _title(scope: str, data: dict[str, Any]) -> str:
    kind, number = scope.split(":")
    if kind == "c":
        name = next(
            (i["client_name"] for i in data["clients"] if i["client_id"] == int(number)), "клиент"
        )
        return f"📊 <b>Аналитика: {h(name)}</b>"
    if kind == "m":
        item = next(iter(data["campaigns"]), None)
        name = f" · {h(item['client_name'])}" if item else ""
        return f"📊 <b>Кампания №{number}</b>{name}"
    return "📊 <b>Аналитика по всем клиентам</b>"


async def show_report(event: Event, scope: str, period: str) -> None:
    """Отчёт за период: всё вместе, один клиент или одна кампания."""
    kind, number = scope.split(":")
    here = f"go:an:{scope}~{period}"
    parent = {"t": "nav:stats", "c": f"go:client:{number}", "m": f"go:campaign:{number}"}[kind]
    data = await ask(
        event, "GET", "/analytics", params=_params(scope, period), retry=here, back=parent
    )
    if data is None:
        return
    lines = [_title(scope, data), _range(data), "", *render_metrics(data)]
    if kind == "c":
        known = [item for item in data["ad_accounts"] if item["balance_rub"]]
        lines += [""] if known else []
        for item in known:
            checked = f", проверен {day(item['checked_at'])}" if item["checked_at"] else ""
            lines.append(f"💼 {h(item['title'])}: {rub(item['balance_rub'])}{checked}")
    own = period not in _PERIODS
    rows: Rows = [
        [
            button(f"• {label} •" if key == period else label, f"go:an:{scope}~{key}")
            for key, label in _PERIODS.items()
        ],
        [button("• Свои даты •" if own else "📅 Свои даты", f"an:dates:{scope}")],
    ]
    if kind == "t":
        rows.append(
            [
                button("👥 По клиентам", f"go:anlist:c~{period}:1"),
                button("🚀 По кампаниям", f"go:anlist:m~{period}:1"),
            ]
        )
    elif kind == "c":
        rows.append([button("📋 Кампании клиента", f"go:camps:{number}")])
    rows.append([button("🔄 Обновить цифры", f"an:sync:{scope}:{period}")])
    await screen.show(
        event,
        "\n".join(lines),
        keyboard(rows),
        parse_mode="HTML",
        here=here,
        back=parent,
        howto="analytics",
    )


@router.message(Command("stats"))
@router.callback_query(F.data == "go:stats")
async def open_total(event: Event) -> None:
    """Раздел, кнопка ежедневной сводки и старая команда `/stats`."""
    await show_report(event, "t:0", _DEFAULT)


@router.callback_query(F.data.regexp(rf"^go:an:{_SCOPE}(~{_PERIOD})?$"))
async def open_report(callback: CallbackQuery) -> None:
    path, _, period = (callback.data or "").partition("~")
    await show_report(callback, path.removeprefix("go:an:"), period or _DEFAULT)


@router.callback_query(F.data.regexp(rf"^go:anlist:[cm]~{_PERIOD}:\d+$"))
async def open_lines(callback: CallbackQuery) -> None:
    """Все клиенты или все кампании за период, по страницам."""
    path, _, view = (callback.data or "").partition("~")
    kind, (period, number) = path.rsplit(":", 1)[1], view.split(":")
    data = await ask(
        callback, "GET", "/analytics", params=_params("t:0", period), retry=callback.data
    )
    if data is None:
        return
    # Кампании удалённых клиентов собраны в строку без номера: открывать там нечего.
    items = data["clients"] if kind == "c" else data["campaigns"]
    pages = max(1, -(-len(items) // PER_PAGE))
    page = max(1, min(int(number), pages))
    lines, rows = [], []
    for item in items[(page - 1) * PER_PAGE : page * PER_PAGE]:
        if kind == "c":
            label, target = item["client_name"], item["client_id"]
        else:
            target = item["campaign_id"]
            label = f"№{target} · {item['client_name']} · {item['status_title'].lower()}"
        lines.append(f"• {label}: {_brief_line(item)}")
        if target is not None:
            rows.append([button(label, f"go:an:{kind}:{target}~{period}")])
    title = "👥 По клиентам" if kind == "c" else "🚀 По кампаниям"
    rows += page_row(page, pages, f"go:anlist:{kind}~{period}:{{page}}")
    await screen.show(
        callback,
        f"{title}, {_range(data)}\n\n"
        + ("\n".join(lines) or f"{NO_DATA}.")
        + page_note(page, pages),
        keyboard(rows),
        here=callback.data,
        back="go:stats",
        howto="analytics",
    )


@router.callback_query(F.data.regexp(rf"^an:dates:{_SCOPE}$"))
async def ask_dates(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AnalyticsDates.entering_dates)
    await state.update_data(scope=(callback.data or "").removeprefix("an:dates:"))
    await screen.show(callback, _DATES_HINT)


@router.message(StateFilter(AnalyticsDates.entering_dates), F.text)
async def got_dates(message: Message, state: FSMContext) -> None:
    found = _DATE_RE.findall(message.text or "")
    try:
        first, last = (date(int(y), int(m), int(d)) for d, m, y in found)
    except ValueError:  # не две даты либо несуществующий день
        await screen.show(message, f"⚠️ Не понял даты.\n\n{_DATES_HINT}")
        return
    if first > last or last > datetime.now(MSK).date():
        await screen.show(
            message, f"⚠️ Первая дата не позже второй, а вторая не позже сегодня.\n\n{_DATES_HINT}"
        )
        return
    scope = str((await state.get_data())["scope"])
    await state.clear()
    await show_report(message, scope, f"{first:%Y%m%d}-{last:%Y%m%d}")


@router.callback_query(F.data.regexp(rf"^an:sync:{_SCOPE}:{_PERIOD}$"))
async def refresh(callback: CallbackQuery) -> None:
    """Спросить свежие цифры у VK, не дожидаясь ежечасного обновления."""
    _, _, kind, number, period = (callback.data or "").split(":")
    done = await ask(
        callback,
        "POST",
        "/stats/sync",
        busy="⏳ Спрашиваю свежие цифры у VK…",
        retry=f"go:an:{kind}:{number}~{period}",
        timeout=core_client.LONG_TIMEOUT,
    )
    if done is None:
        return
    screen.note(
        callback,
        "⚠️ Часть кампаний VK не отдал, по ним показаны прошлые цифры."
        if done["failed"]
        else "✅ Цифры обновлены.",
    )
    await show_report(callback, f"{kind}:{number}", period)
