"""Главное меню оператора и его разделы, `/cancel`, возврат из инструкции (§8.1, §8.2).

Разделы открывают кнопки под строкой ввода. В MAX таких кнопок нет, там они под сообщением.
Раздел — экран с кнопками `go:*`; каждую обрабатывает модуль своей функции.
"""

from __future__ import annotations

from typing import Final, NamedTuple

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import CallbackQuery, KeyboardButton, Message, ReplyKeyboardMarkup

from bot import channel, screen
from bot.access import OperatorOnly
from bot.help_content import HOWTO
from bot.keyboards import BTN_HELP, HELP_MENU_CD, buttons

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

# Подпись кнопки → что она открывает, в порядке показа.
_ITEMS: Final = [(section.title, cd) for cd, section in SECTIONS.items()]
_ITEMS.insert(4, (BTN_HELP, HELP_MENU_CD))
MENU_BUTTONS: Final[dict[str, str]] = dict(_ITEMS)
screen.command_texts.update(MENU_BUTTONS)

_MENU = "🏠 <b>Главное меню</b>\n\nВыберите раздел."
_MENU_BELOW = (
    "🏠 <b>Главное меню</b>\n\nВыберите раздел кнопкой внизу, под строкой ввода.\n\n"
    "Не видно кнопок? Нажмите значок клавиатуры справа в строке ввода или отправьте /menu."
)
_PINNED = "👇 Разделы бота теперь внизу, под строкой ввода."
_CANCELLED = "Действие прервано, введённое не сохранено."


async def pin_menu(event: Message | CallbackQuery, *, renew: bool = False) -> None:
    """Кнопки разделов под строкой ввода, по две в ряд."""
    if channel.is_max():
        return
    titles = [KeyboardButton(text=title) for title in MENU_BUTTONS]
    rows = [titles[start : start + 2] for start in range(0, len(titles), 2)]
    markup = ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True, is_persistent=True)
    await screen.pin_keyboard(event, _PINNED, markup, renew=renew)


async def show_main_menu(event: Message | CallbackQuery) -> None:
    """Показать главное меню в рабочем сообщении."""
    await pin_menu(event)
    howto = (screen.BTN_HOWTO, f"{screen.HOWTO_PREFIX}menu")
    items = [*_ITEMS, howto] if channel.is_max() else [howto]
    await screen.show(
        event,
        _MENU if channel.is_max() else _MENU_BELOW,
        buttons(*items),
        parse_mode="HTML",
        here=screen.MENU_CD,
        nav=False,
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


@router.message(F.text.in_({section.title for section in SECTIONS.values()}))
@router.callback_query(F.data.in_(SECTIONS))
async def open_section(event: Message | CallbackQuery) -> None:
    pressed = MENU_BUTTONS[event.text or ""] if isinstance(event, Message) else event.data or ""
    section = SECTIONS[pressed]
    await screen.show(
        event,
        f"<b>{section.title}</b>\n\n{section.hint}",
        buttons(*section.items),
        parse_mode="HTML",
        here=pressed,
        back=screen.MENU_CD,
        howto=pressed.removeprefix("nav:"),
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
