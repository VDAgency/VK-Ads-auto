"""Справочник `/help`: меню разделов и листаемые страницы в одном сообщении.

Позиция целиком лежит в `callback_data`, своего состояния у справки нет.

Контент — `bot/help_content.py`, развёрнутая версия — `docs/BOT_MANUAL.md`.
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command, or_f
from aiogram.types import CallbackQuery, Message

from bot import help_content, screen
from bot.access import OperatorOnly
from bot.help_content import HelpSection
from bot.keyboards import (
    BTN_HELP,
    HELP_MENU_CD,
    HELP_PAGE_PREFIX,
    help_menu_keyboard,
    help_page_keyboard,
)

router = Router(name="help")
router.message.filter(OperatorOnly())
router.callback_query.filter(OperatorOnly())

# Лимит текста сообщения Telegram. Считается вместе с HTML-тегами.
TELEGRAM_TEXT_LIMIT = 4096

_STALE_HINT = "Справка обновилась — открыл меню разделов."


def _clip(text: str, limit: int = TELEGRAM_TEXT_LIMIT) -> str:
    """Страховка от лимита Telegram: обрезать по границе строки.

    Резать можно только по переводу строки: теги в контенте не переносятся между
    строками (правило вёрстки `bot/help_content.py`), поэтому разметка не рвётся.
    """
    if len(text) <= limit:
        return text
    cut = text.rfind("\n", 0, limit)
    if cut <= 0:
        cut = limit
    return text[:cut].rstrip() + "\n…"


def render_menu() -> str:
    """Экран меню разделов."""
    return (
        "ℹ️ <b>Справочник по боту</b>\n"
        "\n"
        f"{len(help_content.SECTIONS)} разделов, {help_content.total_pages()} страниц. "
        "Внутри раздела листайте кнопками «⬅️ Назад» и «Далее ▶», кнопка «≡ Разделы "
        "справки» вернёт сюда.\n"
        "\n"
        "Выберите раздел:"
    )


def render_page(section: HelpSection, page: int) -> str:
    """Страница раздела: шапка с позицией, заголовок, тело."""
    item = section.pages[page]
    header = f"{section.icon} <b>{section.title}</b> · {page + 1}/{len(section.pages)}"
    return _clip(f"{header}\n\n<b>{item.title}</b>\n\n{item.body}")


def parse_page_callback(data: str) -> tuple[HelpSection, int] | None:
    """Разобрать `help:s:{ключ}:{номер}`.

    `None` — мусор или неизвестный раздел (карточка от прошлой версии справки).
    Номер вне диапазона зажимается в границы раздела: ошибиться страницей — не
    повод показывать ошибку.
    """
    if not data.startswith(HELP_PAGE_PREFIX):
        return None
    key, _, raw_page = data[len(HELP_PAGE_PREFIX) :].partition(":")
    section = help_content.find_section(key)
    if section is None:
        return None
    try:
        page = int(raw_page)
    except ValueError:
        return None
    return section, max(0, min(page, len(section.pages) - 1))


@router.message(or_f(Command("help"), F.text == BTN_HELP))
@router.callback_query(F.data == HELP_MENU_CD)
async def show_help(event: Message | CallbackQuery) -> None:
    """`/help`, «❓ Помощь» и «≡ Разделы справки»: список разделов."""
    await screen.show(
        event,
        render_menu(),
        help_menu_keyboard(help_content.menu_items()),
        parse_mode="HTML",
        nav=False,
    )


@router.callback_query(F.data.startswith(HELP_PAGE_PREFIX))
async def open_page(callback: CallbackQuery) -> None:
    """Открыть страницу раздела — единственная точка навигации внутри справки."""
    parsed = parse_page_callback(callback.data or "")
    if parsed is None:
        await screen.ack(callback, _STALE_HINT)
        await show_help(callback)
        return
    section, page = parsed
    following = help_content.next_section(section.key)
    await screen.show(
        callback,
        render_page(section, page),
        help_page_keyboard(
            section.key,
            page,
            len(section.pages),
            next_section=(following.key, following.title) if following is not None else None,
        ),
        parse_mode="HTML",
        nav=False,
    )
