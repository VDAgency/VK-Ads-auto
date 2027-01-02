"""Меню клиента и незнакомца: анкета, личный кабинет, связь со специалистом (spec §8.3, У7).

Последний роутер: сюда попадает всё, что написал или нажал не оператор, в том числе
кнопки операторских экранов. Действий оператора здесь нет.
"""

from __future__ import annotations

import re
from typing import Final

from aiogram import F, Router
from aiogram.filters import CommandObject, CommandStart
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    WebAppInfo,
)
from config.settings import get_settings

from bot import channel, core_client, screen, step_secrets
from bot.access import NonOperator
from bot.api_client import CoreUnavailable
from bot.core_client import CoreRefused
from bot.keyboards import buttons
from bot.ui import Event, button

router = Router(name="guest")
router.message.filter(NonOperator())
router.callback_query.filter(NonOperator())

_MENU: Final = (
    "👋 Здравствуйте!\n\n"
    "Здесь можно заказать рекламу во ВКонтакте и следить за ней.\n\n"
    "📝 Впервые у нас? Заполните анкету, это займёт около пяти минут.\n"
    "👤 Уже заполнили? Откройте личный кабинет: там видно, как идёт реклама.\n"
    "✍️ Есть вопрос? Напишите специалисту: сообщения в этом чате никто не читает."
)
_FORM: Final = "📝 Какую анкету открыть?\n\nЕсли рекламируете себя или свой блог, берите первую."
_HELP_MAX: Final = (
    "❔ Как это сделать\n\n"
    "1. Нажмите «📝 Заполнить анкету» и ответьте на вопросы на сайте.\n"
    "2. На почту придёт письмо со входом в личный кабинет."
)
_HELP: Final = (
    f"{_HELP_MAX}\n"
    "3. В личном кабинете нажмите «Подключить Telegram», тогда он будет открываться прямо "
    "отсюда, а сообщения о рекламе придут в этот чат."
)
_CODE_RE: Final = re.compile(r"c_[A-Za-z0-9_-]{1,64}")


def _base() -> str:
    return get_settings().public_base_url.rstrip("/")


def _link(text: str, url: str) -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton(text=text, url=url)]


def _home_row() -> list[InlineKeyboardButton]:
    return [button("⬅️ Назад", "guest:menu"), button(screen.BTN_MENU, "guest:menu")]


def _cabinet_rows() -> list[list[InlineKeyboardButton]]:
    return [
        [
            InlineKeyboardButton(
                text="👤 Открыть личный кабинет", web_app=WebAppInfo(url=f"{_base()}/app")
            )
        ],
        _link("🌐 Личный кабинет в браузере", f"{_base()}/cabinet.html"),
    ]


def _specialist_row() -> list[InlineKeyboardButton]:
    name = get_settings().operator_contact_username
    return _link("✍️ Написать специалисту", f"https://t.me/{name}")


async def _show(event: Event, text: str, rows: list[list[InlineKeyboardButton]]) -> None:
    await screen.show(event, text, InlineKeyboardMarkup(inline_keyboard=rows), nav=False)


async def show_menu(event: Event) -> None:
    await _show(
        event,
        _MENU,
        [
            [button("📝 Заполнить анкету", "guest:form")],
            *_cabinet_rows(),
            _specialist_row(),
            [button(screen.BTN_HOWTO, "guest:help")],
        ],
    )


# --- подключение Telegram к личному кабинету -------------------------------------


@router.message(CommandStart(deep_link=True, magic=F.args.startswith("c_")))
async def ask_link(message: Message, command: CommandObject) -> None:
    """Ссылка из личного кабинета. До ответа «Да» код остаётся непотраченным."""
    if message.from_user is None:
        return
    if channel.is_max():
        await show_menu(message)  # привязка личного кабинета есть только в Telegram
        return
    code = (command.args or "").strip()
    await screen.delete_reply(message)  # в ссылке одноразовый код
    if not _CODE_RE.fullmatch(code):
        await _failed(message, core_client.refusal_text("link_code_invalid"))
        return
    step_secrets.drop(message.from_user.id)  # и отметка о прошлой ссылке тоже
    step_secrets.put(message.from_user.id, link_code=code)
    await _preview(message, message.from_user.id)


async def _preview(event: Event, user_id: int) -> None:
    code = step_secrets.get(user_id).get("link_code")
    if code is None:
        await _failed(event, core_client.refusal_text("link_code_invalid"))
        return
    try:
        who = await core_client.request(
            "POST", "/clients/telegram-link/preview", json={"code": code}
        )
    except CoreUnavailable:
        await _unavailable(event, "guest:check")
        return
    except CoreRefused as exc:
        step_secrets.drop(user_id)
        await _failed(event, exc.text)
        return
    label = ", ".join(str(who[key]) for key in ("name", "email") if who.get(key))
    await _show(
        event,
        f"🔗 Подключить этот Telegram к личному кабинету «{label or 'без имени'}»?\n\n"
        "После этого личный кабинет будет открываться отсюда без пароля, а сообщения о "
        "рекламе придут в этот чат. Если это не вы, нажмите «Нет».",
        [
            [button("✅ Да, подключить", "guest:link"), button("✖ Нет", "guest:nolink")],
            [button(screen.BTN_HOWTO, "guest:help")],
        ],
    )


async def _unavailable(event: Event, retry: str) -> None:
    rows = buttons((screen.BTN_RETRY, retry)).inline_keyboard
    await _show(event, core_client.UNAVAILABLE, [*rows, _home_row()])


async def _failed(event: Event, text: str) -> None:
    await _show(event, f"⚠️ {text}", [*_cabinet_rows(), _specialist_row(), _home_row()])


@router.callback_query(F.data == "guest:check")
async def check_again(callback: CallbackQuery) -> None:
    await _preview(callback, callback.from_user.id)


@router.callback_query(F.data == "guest:link")
async def link(callback: CallbackQuery) -> None:
    user_id = callback.from_user.id
    code = step_secrets.get(user_id).get("link_code")
    if "linked" in step_secrets.get(user_id):
        await _linked(callback)  # второе нажатие «Да»: код уже потрачен, но не зря
        return
    if code is None:
        await _failed(callback, core_client.refusal_text("link_code_invalid"))
        return
    try:
        await core_client.request(
            "POST", "/clients/telegram-link", json={"code": code, "telegram_user_id": user_id}
        )
    except CoreUnavailable:
        await _unavailable(callback, "guest:link")
        return
    except CoreRefused as exc:
        if "linked" in step_secrets.get(user_id):
            await _linked(callback)  # пока ждали ответ, сработало первое нажатие
            return
        step_secrets.drop(user_id)
        await _failed(callback, exc.text)
        return
    step_secrets.drop(user_id)
    step_secrets.put(user_id, linked="1")
    await _linked(callback)


async def _linked(callback: CallbackQuery) -> None:
    await _show(
        callback,
        "✅ Готово, Telegram подключён. Личный кабинет открывается кнопкой ниже.",
        [*_cabinet_rows(), _home_row()],
    )


@router.callback_query(F.data == "guest:nolink")
async def refuse_link(callback: CallbackQuery) -> None:
    step_secrets.drop(callback.from_user.id)
    await show_menu(callback)


# --- меню ------------------------------------------------------------------------


@router.callback_query(F.data == "guest:form")
async def choose_form(callback: CallbackQuery) -> None:
    await _show(
        callback,
        _FORM,
        [
            _link("Для частного лица", f"{_base()}/brief-individual.html"),
            _link("Для бизнеса", f"{_base()}/brief-community.html"),
            [button(screen.BTN_HOWTO, "guest:help")],
            _home_row(),
        ],
    )


@router.callback_query(F.data == "guest:help")
async def show_help(callback: CallbackQuery) -> None:
    # Вопрос о подключении Telegram ещё ждёт ответа: вернуться нужно к нему.
    asked = "link_code" in step_secrets.get(callback.from_user.id)
    row = [button("⬅️ Назад", "guest:check")] if asked else _home_row()
    await _show(callback, _HELP_MAX if channel.is_max() else _HELP, [row])


@router.message()
async def any_message(message: Message) -> None:
    await show_menu(message)


@router.callback_query()
async def any_button(callback: CallbackQuery) -> None:
    await show_menu(callback)
