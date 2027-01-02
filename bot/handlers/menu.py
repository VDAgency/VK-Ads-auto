"""Главное меню оператора и его разделы, `/cancel`, возврат из инструкции (§8.1, §8.2).

Раздел — экран с кнопками `go:*`; каждую обрабатывает модуль своей функции.
"""

from __future__ import annotations

from typing import Final, NamedTuple

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, Message

from bot import screen
from bot.access import OperatorOnly
from bot.help_content import HOWTO
from bot.keyboards import HELP_MENU_CD, buttons

router = Router(name="menu")
router.message.filter(OperatorOnly())
router.callback_query.filter(OperatorOnly())


class Section(NamedTuple):
    """Раздел главного меню."""

    title: str
    hint: str
    items: tuple[tuple[str, str], ...]


SECTIONS: Final[dict[str, Section]] = {
    "nav:clients": Section(
        "👥 Клиенты",
        "Карточки клиентов, анкеты и подключение рекламных кабинетов.",
        (
            ("👥 Список клиентов", "go:clients"),
            ("🔎 Найти клиента", "go:findclient"),
            ("➕ Добавить клиента", "go:addclient"),
            ("📨 Отправить анкету", "go:send_brief"),
            ("📥 Анкеты: ждём и пришли", "go:pending"),
            ("🔑 Ключи от kotbot", "go:keys"),
            ("🗄 Архив", "go:clients~archived:1"),
        ),
    ),
    "nav:ads": Section(
        "🚀 Реклама",
        "Новая реклама создаётся с выключенными показами. Включаете их вы, отдельной кнопкой.",
        (
            ("🚀 Новая реклама", "go:newad"),
            ("📋 Кампании", "go:campaigns"),
            ("💼 Рекламные кабинеты", "go:cabinets"),
            ("🎯 Куда можно вести рекламу", "go:surfaces"),
        ),
    ),
    "nav:stats": Section(
        "📊 Аналитика",
        "Расход, показы, клики и результаты. Цифры обновляются каждый час.",
        (
            ("📊 Всё вместе", "go:stats"),
            ("👥 По клиентам", "go:anlist:c~7d:1"),
            ("🚀 По кампаниям", "go:anlist:m~7d:1"),
        ),
    ),
    "nav:settings": Section(
        "⚙️ Настройки",
        "Подключения и доступы.",
        (
            ("📱 Подключить Telegram-аккаунт", "go:link_userbot"),
            ("🩺 Состояние Telegram-аккаунта", "go:userbot_status"),
            ("🤖 Подключить kotbot", "go:link_kotbot"),
            ("🔀 Способ подключения клиентов", "go:default_method"),
            ("💬 Senler: привязать сообщество", "go:senler_token"),
            ("✂️ Senler: отвязать сообщество", "go:senler_unlink"),
            ("📧 Почта панели управления", "go:panel_email"),
            ("🔒 Пароль панели управления", "go:set_password"),
        ),
    ),
    "nav:site": Section(
        "🌐 Панель на сайте",
        "Панель управления в браузере: те же клиенты и реклама на большом экране.",
        (
            ("🔐 Получить ссылку для входа", "go:admin"),
            ("📧 Почта для входа", "go:panel_email"),
            ("🔒 Пароль для входа", "go:set_password"),
        ),
    ),
}

_MENU = "🏠 <b>Главное меню</b>\n\nВыберите раздел."
_CANCELLED = "Действие прервано, введённое не сохранено."


async def show_main_menu(event: Message | CallbackQuery) -> None:
    """Показать главное меню в рабочем сообщении."""
    items = [(section.title, cd) for cd, section in SECTIONS.items()]
    items.insert(4, ("❓ Помощь", HELP_MENU_CD))
    items.append((screen.BTN_HOWTO, f"{screen.HOWTO_PREFIX}menu"))
    await screen.show(
        event, _MENU, buttons(*items), parse_mode="HTML", here=screen.MENU_CD, nav=False
    )


async def show_stale(callback: CallbackQuery) -> None:
    """Кнопка неизвестна или устарела: сказать об этом и открыть главное меню."""
    await screen.ack(callback, screen.STALE)
    screen.note(callback, f"⌛ {screen.STALE}, открываю меню.")
    await show_main_menu(callback)


@router.message(Command("menu"))
@router.callback_query(F.data == screen.MENU_CD)
async def main_menu(event: Message | CallbackQuery) -> None:
    await show_main_menu(event)


@router.message(Command("cancel"))
async def cancel(message: Message) -> None:
    """`/cancel`: ввод уже прерван в `bot/dialog.py`, осталось показать меню."""
    screen.note(message, _CANCELLED)
    await show_main_menu(message)


@router.callback_query(F.data.in_(SECTIONS))
async def open_section(callback: CallbackQuery) -> None:
    section = SECTIONS[callback.data or ""]
    await screen.show(
        callback,
        f"<b>{section.title}</b>\n\n{section.hint}",
        buttons(*section.items),
        parse_mode="HTML",
        here=callback.data,
        back=screen.MENU_CD,
        howto=(callback.data or "").removeprefix("nav:"),
    )


@router.callback_query(F.data.startswith(screen.HOWTO_PREFIX))
async def open_howto(callback: CallbackQuery) -> None:
    """«Как это сделать»: инструкция поверх шага, состояние диалога не трогаем."""
    text = HOWTO.get((callback.data or "").removeprefix(screen.HOWTO_PREFIX))
    if text is None:
        await show_stale(callback)
        return
    await screen.open_howto(callback, text)


@router.callback_query(F.data == screen.RESUME_CD)
async def resume(callback: CallbackQuery) -> None:
    """Вернуться из инструкции на тот же шаг."""
    if not await screen.redraw(callback, resume=True):
        await show_stale(callback)
        return
    await screen.ack(callback)


@router.callback_query(F.data.regexp(rf"^{screen.PAGE_PREFIX}\d+$"))
async def turn_page(callback: CallbackQuery) -> None:
    """Листать экран, который не влез в одно сообщение."""
    page = int((callback.data or "").rsplit(":", 1)[1])
    if not await screen.redraw(callback, page=page):
        await show_stale(callback)
        return
    await screen.ack(callback)
