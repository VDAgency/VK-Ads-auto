"""Рендер экрана диагностики юзербота (`/userbot_status`).

Вся вёрстка — чистые функции без aiogram и без сети: экран проверяется таблицей,
а не поднятым ботом (CLAUDE.md §1.3).

Телефон маскируется всегда: экран остаётся в истории чата, и светить полный номер
оператора там незачем.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class SessionReport:
    """Строка экрана: состояние одной сессии юзербота."""

    sender_id: int
    authorized: bool
    unreachable: bool
    phone: str | None = None
    is_operator: bool = True
    # Сервис только что запустился и сессию ещё не проверил.
    checking: bool = False


def mask_phone(phone: str | None) -> str:
    """Замаскировать номер: `79871658054` → `+7987…054`. Пусто → прочерк."""
    digits = "".join(ch for ch in (phone or "") if ch.isdigit())
    if len(digits) < 7:
        return "—"
    return f"+{digits[:4]}…{digits[-3:]}"


def _session_lines(report: SessionReport) -> list[str]:
    who = "👤 Аккаунт"
    if report.phone:
        who += f" ({mask_phone(report.phone)})"
    if not report.is_operator:
        who += ", не в списке операторов"
    lines = [who]
    if report.authorized:
        lines.append("   ✅ работает")
    elif report.unreachable:
        lines.append("   ⚠️ нет связи с Telegram")
        lines.append("   Подключать заново не нужно: бот пробует сам")
    elif report.checking:
        lines.append("   … проверяется, обычно до минуты")
    else:
        lines.append("   ⛔ не подключён")
        lines.append("   Подключить: «⚙️ Настройки», «📱 Подключить Telegram-аккаунт»")
    return lines


def render_status(*, service_up: bool | None, sessions: list[SessionReport]) -> str:
    """Экран `/userbot_status`: состояние отправки и всех аккаунтов."""
    if service_up is None:
        service = "ещё не проверяли"
    elif service_up:
        service = "✅ работает"
    else:
        service = "⛔ не отвечает"
    lines = [
        "📱 <b>Telegram-аккаунт</b>",
        f"Отправка анкет: {service}",
        "",
    ]
    if service_up is False:
        lines.append("Состояние аккаунтов сейчас неизвестно.")
        lines.append("Анкеты пока отправляйте на почту.")
        return "\n".join(lines)
    if not sessions:
        lines.append("Ни один аккаунт не подключён. Начните с «📱 Подключить Telegram-аккаунт».")
        return "\n".join(lines)
    for report in sessions:
        lines.extend(_session_lines(report))
        lines.append("")
    if any(report.unreachable for report in sessions):
        lines.append("Пока связи нет, отправляйте анкеты на почту или вручную.")
    return "\n".join(lines).rstrip()


def render_endpoints(rows: list[dict[str, object]]) -> str:
    """Есть ли связь с серверами Telegram: сколько адресов отвечает."""
    title = "🌐 <b>Связь с Telegram</b>"
    if not rows:
        return f"{title}\n\nПроверять нечего: аккаунты ещё не подключены."
    reachable = sum(1 for row in rows if row.get("reachable"))
    mark = "✅ Связь есть" if reachable else "⛔ Связи нет"
    lines = [title, "", f"{mark}: отвечают {reachable} из {len(rows)} адресов Telegram."]
    if not reachable:
        lines.append("Подключать аккаунт заново не нужно, бот пробует сам.")
    return "\n".join(lines)
