"""Запрос ключей кабинета у kotbot: `/keys` и кнопка в карточке брифа (spec 2026-12-22 §5).

Тонкий хендлер: состояния, сверка кабинета и работа с VK — в ядре
(`services/key_requests.py`). Сообщения с ключами удаляются из чата сразу после
приёма, в логи и состояние диалога ключи не попадают.
"""

from __future__ import annotations

import logging
from html import escape

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from services.key_file_parser import MAX_FILE_BYTES

from bot import key_requests_client as client
from bot.access import OperatorOnly
from bot.api_client import CoreUnavailable
from bot.key_requests_client import ChatItem, KeyRequestItem, KeyRequestRefused
from bot.states import KeyRequestFlow

logger = logging.getLogger(__name__)

router = Router(name="key_requests")
router.message.filter(OperatorOnly())
router.callback_query.filter(OperatorOnly())

_UNAVAILABLE = "Сервис временно недоступен, попробуйте позже."
_ASK_CABINET = (
    "🔑 Запрос ключей у kotbot\n\n"
    "Пришлите номер кабинета клиента — так, как он показан в kotbot. Например:\n"
    "<code>a1b2c3d4e5@agency_client</code> или <code>12345678</code>\n\n"
    "Если кабинета ещё нет, сначала создайте его в kotbot."
)
_ASK_KEYS = (
    "Пришлите ключи от kotbot: файл (.docx, .txt, .json) или текст с client_id и client_secret.\n\n"
    "Сообщение я сразу удалю из чата."
)
_ASK_CHAT_TOKEN = (
    "<b>Подключение чата с kotbot</b>\n\n"
    "Писать от вашей личной страницы ВКонтакте не разрешает, поэтому пишет бот вашего "
    "сообщества.\n\n"
    "1. В сообществе: «Управление» → «Сообщения» — включите. Там же «Настройки для бота» — "
    "включите возможности бота и «Разрешать добавлять сообщество в чаты».\n"
    "2. Добавьте сообщество в беседу с kotbot и дайте ему доступ ко всей переписке.\n"
    "3. «Управление» → «Работа с API» → создайте ключ с правом на сообщения.\n\n"
    "Пришлите этот ключ сообщением — я сразу удалю его из чата."
)
_NO_CHATS = (
    "Ключ принят, но чатов у сообщества нет. Добавьте сообщество в беседу с kotbot, напишите "
    "там любое сообщение и подключите чат ещё раз."
)
_STATUS = {
    "draft": "📝 не отправлен",
    "sent": "⏳ ждём ответ kotbot",
    "review": "❓ нужно ваше решение",
    "done": "✅ ключи получены",
    "cancelled": "✖ снят",
}


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def _request_keyboard(item: KeyRequestItem) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if item.status == "done":
        return InlineKeyboardMarkup(
            inline_keyboard=[[_button("📄 Открыть бриф и запустить", f"brief:{item.brief_id}")]]
        )
    if item.status == "draft":
        if item.channel == "vk_chat":
            rows.append([_button("📨 Отправить в чат kotbot", f"keys:send:{item.id}")])
        rows.append([_button("✅ Я отправил(а) сам(а)", f"keys:sent:{item.id}")])
    if item.status == "review":
        rows.append(
            [
                _button("✅ Да, это он", f"keys:confirm:{item.id}:{item.found_external_id}"),
                _button("❌ Не тот", f"keys:reject:{item.id}"),
            ]
        )
    else:
        rows.append([_button("📎 Прислать полученные ключи", f"keys:file:{item.id}")])
    rows.append([_button("✖ Снять запрос", f"keys:cancel:{item.id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _render_request(item: KeyRequestItem) -> str:
    lines = [
        f"🔑 <b>Ключи кабинета {escape(item.cabinet_ref)}</b>",
        f"Клиент: {escape(item.client_name or 'без имени')} · бриф №{item.brief_id}",
        f"Состояние: {_STATUS.get(item.status, item.status)}",
    ]
    if item.status == "draft":
        hint = (
            "Отправлю этот текст в чат kotbot:"
            if item.channel == "vk_chat"
            else "Скопируйте текст и отправьте kotbot в чат, потом нажмите кнопку:"
        )
        lines += ["", hint, f"<code>{escape(item.message_text)}</code>"]
    elif item.status == "sent":
        lines += ["", "Если ответа не будет сутки, напомню."]
    elif item.status == "review":
        lines += [
            "",
            f"Ключи открывают другой кабинет: «{escape(item.found_title or '')}», "
            f"№ {escape(item.found_external_id or '')}.",
            "Это точно кабинет этого клиента? Если нет, реклама уйдёт за чужой счёт.",
        ]
    elif item.status == "done":
        lines += [
            "",
            f"Кабинет «{escape(item.found_title or '')}» подключён и закреплён за клиентом. "
            "Проверьте бриф, загрузите креатив и запускайте.",
        ]
    if item.last_error:
        lines += ["", f"⚠️ {escape(item.last_error)}"]
    return "\n".join(lines)


async def _show_request(message: Message, item: KeyRequestItem) -> None:
    if item.status == "cancelled":
        await message.answer("✖ Запрос снят.")
        return
    await message.answer(
        _render_request(item), parse_mode="HTML", reply_markup=_request_keyboard(item)
    )


def _render_list(items: list[KeyRequestItem], chat: ChatItem | None) -> str:
    lines = ["🔑 <b>Запросы ключей у kotbot</b>", ""]
    if items:
        lines += [
            f"• {escape(item.cabinet_ref)} — {escape(item.client_name or 'без имени')}: "
            f"{_STATUS.get(item.status, item.status)}"
            for item in items
        ]
    else:
        lines.append("Запросов нет. Новый — из карточки брифа: /pending.")
    lines.append("")
    if chat is None or chat.peer_id is None:
        lines.append("Чат: не подключён — тексты отправляете вы, файлы присылаете сюда.")
    else:
        lines.append(f"Чат: «{escape(chat.peer_title or '')}» — отправляю и проверяю сам.")
        if chat.last_error:
            lines.append("⚠️ Чат сейчас не читается, подключите его заново.")
    return "\n".join(lines)


def _list_keyboard(items: list[KeyRequestItem], chat: ChatItem | None) -> InlineKeyboardMarkup:
    rows = [
        [
            _button(
                f"{item.client_name or 'без имени'} · {item.cabinet_ref}"[:60],
                f"keys:open:{item.id}",
            )
        ]
        for item in items
    ]
    rows.append([_button("💬 Подключить чат kotbot", "keys:chat")])
    if chat is not None:
        rows.append([_button("🔌 Отключить чат", "keys:chatoff")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _cancel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[_button("✖ Отмена", "keys:close")]])


async def _delete_secret(message: Message) -> None:
    """Стереть сообщение с ключами. Не вышло — просим оператора: ключи остались в чате."""
    try:
        await message.delete()
    except TelegramAPIError:
        logger.warning("key_requests: message with credentials was not deleted")
        await message.answer(
            "⚠️ Не смог удалить сообщение с ключами — удалите его, пожалуйста, сами."
        )


@router.message(Command("keys"))
async def keys_command(message: Message, state: FSMContext) -> None:
    """`/keys` — открытые запросы и состояние чата."""
    await state.clear()
    try:
        items, chat = await client.list_requests()
    except CoreUnavailable:
        await message.answer(_UNAVAILABLE)
        return
    await message.answer(
        _render_list(items, chat), parse_mode="HTML", reply_markup=_list_keyboard(items, chat)
    )


@router.callback_query(F.data == "keys:close")
async def close(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    if isinstance(callback.message, Message):
        await callback.message.answer("Отменено.")
    await callback.answer()


# --- запрос --------------------------------------------------------------------


@router.callback_query(F.data.startswith("keys:new:"))
async def start_request(callback: CallbackQuery, state: FSMContext) -> None:
    """Кнопка карточки брифа: спросить номер кабинета."""
    await state.set_state(KeyRequestFlow.entering_cabinet)
    await state.update_data(brief_id=int((callback.data or "").rsplit(":", 1)[-1]))
    if isinstance(callback.message, Message):
        await callback.message.answer(
            _ASK_CABINET, parse_mode="HTML", reply_markup=_cancel_keyboard()
        )
    await callback.answer()


@router.message(StateFilter(KeyRequestFlow.entering_cabinet))
async def got_cabinet(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    try:
        item = await client.create(int(data["brief_id"]), message.text or "-")
    except KeyRequestRefused as exc:
        # Состояние сохраняем: номер можно сразу прислать ещё раз.
        await message.answer(f"❌ {exc.reason}", reply_markup=_cancel_keyboard())
        return
    except CoreUnavailable:
        await message.answer(_UNAVAILABLE)
        return
    await state.clear()
    await _show_request(message, item)


@router.callback_query(F.data.startswith("keys:open:"))
async def open_request(callback: CallbackQuery) -> None:
    request_id = int((callback.data or "").rsplit(":", 1)[-1])
    await callback.answer()
    if not isinstance(callback.message, Message):
        return
    try:
        items, _ = await client.list_requests()
    except CoreUnavailable:
        await callback.message.answer(_UNAVAILABLE)
        return
    item = next((row for row in items if row.id == request_id), None)
    if item is None:
        await callback.message.answer("Этот запрос уже закрыт. Список: /keys.")
        return
    await _show_request(callback.message, item)


@router.callback_query(F.data.regexp(r"^keys:((send|sent|reject|cancel):\d+|confirm:\d+:\w+)$"))
async def act(callback: CallbackQuery) -> None:
    """Действие над запросом: отправить, отметить, подтвердить, отклонить, снять."""
    _, action, request_id, *cabinet = (callback.data or "").split(":")
    await callback.answer()  # сразу: ядро может ждать VK дольше, чем живёт нажатие
    if not isinstance(callback.message, Message):
        return
    try:
        if action == "confirm":
            item = await client.confirm(int(request_id), cabinet[0])
        else:
            item = await client.act(int(request_id), action)
    except KeyRequestRefused as exc:
        await callback.message.answer(f"❌ {exc.reason}")
        return
    except CoreUnavailable:
        await callback.message.answer(_UNAVAILABLE)
        return
    await _show_request(callback.message, item)


# --- ключи вручную --------------------------------------------------------------


@router.callback_query(F.data.startswith("keys:file:"))
async def ask_keys(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(KeyRequestFlow.entering_keys)
    await state.update_data(request_id=int((callback.data or "").rsplit(":", 1)[-1]))
    if isinstance(callback.message, Message):
        await callback.message.answer(_ASK_KEYS, reply_markup=_cancel_keyboard())
    await callback.answer()


@router.message(StateFilter(KeyRequestFlow.entering_keys))
async def got_keys(message: Message, state: FSMContext, bot: Bot) -> None:
    """Принять файл или текст с ключами, стереть сообщение и передать в ядро."""
    request_id = int((await state.get_data())["request_id"])
    text = message.text or message.caption or ""
    data: bytes | None = None
    filename = ""
    document = message.document
    if document is not None:
        filename = document.file_name or ""
        if (document.file_size or 0) > MAX_FILE_BYTES:
            await _delete_secret(message)
            await message.answer(
                "❌ Файл больше 2 МБ — это не похоже на ключи.", reply_markup=_cancel_keyboard()
            )
            return
        try:
            buffer = await bot.download(document.file_id)
        except Exception as exc:  # noqa: BLE001 — сеть aiohttp бросает свои исключения
            logger.warning("key_requests: file download failed: %s", type(exc).__name__)
            await _delete_secret(message)
            await message.answer("❌ Не смог скачать файл. Пришлите его ещё раз.")
            return
        data = buffer.read() if buffer is not None else None
    await _delete_secret(message)
    if data is None and not text:
        await message.answer(
            "❌ Здесь нет ни файла, ни текста. Картинку я не прочитаю — пришлите ключи текстом.",
            reply_markup=_cancel_keyboard(),
        )
        return
    try:
        item = await client.submit(request_id, text=text, data=data, filename=filename)
    except KeyRequestRefused as exc:
        await message.answer(f"❌ {exc.reason}", reply_markup=_cancel_keyboard())
        return
    except CoreUnavailable:
        await message.answer(_UNAVAILABLE)
        return
    await state.clear()
    await _show_request(message, item)


# --- чат ------------------------------------------------------------------------


@router.callback_query(F.data == "keys:chat")
async def ask_chat_token(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(KeyRequestFlow.entering_chat_token)
    if isinstance(callback.message, Message):
        await callback.message.answer(
            _ASK_CHAT_TOKEN, parse_mode="HTML", reply_markup=_cancel_keyboard()
        )
    await callback.answer()


@router.message(StateFilter(KeyRequestFlow.entering_chat_token))
async def got_chat_token(message: Message, state: FSMContext) -> None:
    token = (message.text or "").strip()
    await _delete_secret(message)
    try:
        chats = await client.connect_chat(token)
    except KeyRequestRefused as exc:
        await message.answer(f"❌ {exc.reason}", reply_markup=_cancel_keyboard())
        return
    except CoreUnavailable:
        await message.answer(_UNAVAILABLE)
        return
    await state.clear()
    if not chats:
        await message.answer(_NO_CHATS)
        return
    rows = [[_button(title[:60], f"keys:peer:{peer_id}")] for peer_id, title in chats]
    await message.answer(
        "Ключ принят. В каком чате общаетесь с kotbot?",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )


@router.callback_query(F.data.startswith("keys:peer:"))
async def pick_chat(callback: CallbackQuery) -> None:
    await callback.answer()
    if not isinstance(callback.message, Message):
        return
    try:
        chat = await client.choose_chat(int((callback.data or "").rsplit(":", 1)[-1]))
    except KeyRequestRefused as exc:
        await callback.message.answer(f"❌ {exc.reason}")
        return
    except CoreUnavailable:
        await callback.message.answer(_UNAVAILABLE)
        return
    await callback.message.answer(
        f"✅ Чат «{chat.peer_title}» подключён. Новые запросы отправляю и проверяю сам — "
        "раз в 10 минут."
    )


@router.callback_query(F.data == "keys:chatoff")
async def turn_chat_off(callback: CallbackQuery) -> None:
    await callback.answer()
    if not isinstance(callback.message, Message):
        return
    try:
        await client.disconnect_chat()
    except (KeyRequestRefused, CoreUnavailable):
        await callback.message.answer(_UNAVAILABLE)
        return
    await callback.message.answer("🔌 Чат отключён, ключ сообщества стёрт.")
