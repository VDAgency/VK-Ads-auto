"""Запрос ключей кабинета у kotbot: `/keys` и кнопка в карточке брифа (spec 2026-12-22 §5).

Тонкий хендлер: состояния, сверка кабинета и работа с VK — в ядре
(`services/key_requests.py`). Сообщения с ключами удаляются из чата сразу после
приёма, в логи и состояние диалога ключи не попадают.
"""

from __future__ import annotations

import logging
from html import escape

from aiogram import Bot, F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from services.key_file_parser import MAX_FILE_BYTES

from bot import key_requests_client as client
from bot import screen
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
    "Пришлите номер рекламного кабинета клиента, как он показан в kotbot. Например:\n"
    "<code>a1b2c3d4e5@agency_client</code> или <code>12345678</code>\n\n"
    "Если кабинета ещё нет, откройте карточку клиента, «🔌 Подключение»: бот создаст его сам."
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
_CHECKING = "⏳ Проверяю ключ во ВКонтакте…"
_NO_CHATS = (
    "Ключ принят, но чатов у сообщества нет. Добавьте сообщество в беседу с kotbot, напишите "
    "там любое сообщение и подключите чат ещё раз."
)
_STATUS = {
    "creating": "⏳ создаём рекламный кабинет",
    "create_failed": "⚠️ не удалось создать, повторите в подключении клиента",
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
    connection = [_button("🔌 Подключение клиента", f"go:conn:{item.client_id}")]
    if item.status in ("creating", "create_failed"):
        # Кабинета ещё нет: принимать ключи и подтверждать нечего.
        return InlineKeyboardMarkup(inline_keyboard=[connection])
    if item.status == "done":
        if item.brief_id is not None:
            rows.append([_button("📄 Открыть анкету и запустить", f"brief:{item.brief_id}")])
        return InlineKeyboardMarkup(inline_keyboard=[*rows, connection])
    if item.status == "draft":
        if item.channel == "vk_chat":
            rows.append([_button("📨 Отправить в чат kotbot", f"keys:send:{item.id}")])
        rows.append([_button("✅ Я отправила", f"keys:sent:{item.id}")])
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
    rows.append(connection)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _render_request(item: KeyRequestItem) -> str:
    brief = f" · анкета №{item.brief_id}" if item.brief_id is not None else ""
    lines = [
        f"🔑 <b>Ключи кабинета {escape(item.cabinet_ref or 'без номера')}</b>",
        f"Клиент: {escape(item.client_name or 'без имени')}{brief}",
        f"Состояние: {_STATUS.get(item.status, 'в работе')}",
    ]
    if item.status == "draft":
        hint = (
            "Отправлю этот текст в чат kotbot:"
            if item.channel == "vk_chat"
            else "Скопируйте текст и отправьте kotbot в чат, потом нажмите кнопку:"
        )
        lines += ["", hint, f"<code>{escape(item.message_text)}</code>"]
    elif item.status == "sent":
        silence = "30 минут" if item.channel == "vk_personal" else "сутки"
        lines += ["", f"Если ответа не будет {silence}, напомню."]
    elif item.status == "review":
        lines += [
            "",
            f"Ключи открывают другой кабинет: «{escape(item.found_title or '')}», "
            f"№ {escape(item.found_external_id or '')}.",
            "Это точно рекламный кабинет этого клиента? Если нет, реклама уйдёт за чужой счёт.",
        ]
    elif item.status == "done":
        lines += [
            "",
            f"Рекламный кабинет «{escape(item.found_title or '')}» подключён и закреплён за "
            "клиентом. Можно создавать рекламу.",
        ]
    if item.last_error:
        lines += ["", f"⚠️ {escape(item.last_error)}"]
    return "\n".join(lines)


async def _show_request(message: Message, item: KeyRequestItem) -> None:
    if item.status == "cancelled":
        await screen.show(message, "✖ Запрос снят.", back="go:keys")
        return
    await screen.show(
        message,
        _render_request(item),
        _request_keyboard(item),
        parse_mode="HTML",
        here=f"go:key:{item.id}",
        back="go:keys",
        howto="kotbot_keys",
    )


def _render_list(items: list[KeyRequestItem], chat: ChatItem | None) -> str:
    lines = ["🔑 <b>Запросы ключей у kotbot</b>", ""]
    if items:
        lines += [
            f"• {escape(item.cabinet_ref or 'без номера')} — "
            f"{escape(item.client_name or 'без имени')}: {_STATUS.get(item.status, 'в работе')}"
            for item in items
        ]
    else:
        lines.append("Запросов нет. Новый создаётся в карточке клиента: «🔌 Подключение».")
    lines.append("")
    if chat is None or chat.peer_id is None:
        lines.append("Чат сообщества не подключён.")
    else:
        lines.append(f"Чат: «{escape(chat.peer_title or '')}» — отправляю и проверяю сам.")
        if chat.last_error:
            lines.append("⚠️ Чат сейчас не читается, подключите его заново.")
    return "\n".join(lines)


def _list_keyboard(items: list[KeyRequestItem], chat: ChatItem | None) -> InlineKeyboardMarkup:
    rows = [
        [
            _button(
                f"{item.client_name or 'без имени'} · {item.cabinet_ref or 'без номера'}"[:60],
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


@router.message(Command("keys"))
@router.callback_query(F.data == "go:keys")
async def keys_command(event: Message | CallbackQuery, state: FSMContext) -> None:
    """`/keys` — открытые запросы и состояние чата."""
    await state.clear()
    try:
        items, chat = await client.list_requests()
    except CoreUnavailable:
        await screen.show(event, _UNAVAILABLE, back="nav:clients")
        return
    await screen.show(
        event,
        _render_list(items, chat),
        _list_keyboard(items, chat),
        parse_mode="HTML",
        here="go:keys",
        back="nav:clients",
        howto="kotbot_keys",
    )


@router.callback_query(F.data == "keys:close")
async def close(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    if isinstance(callback.message, Message):
        await screen.show(callback.message, "Отменено.")
    await screen.ack(callback)


# --- запрос --------------------------------------------------------------------


@router.callback_query(F.data.startswith("keys:new:"))
async def start_request(callback: CallbackQuery, state: FSMContext) -> None:
    """Кнопка карточки брифа: спросить номер кабинета."""
    await state.set_state(KeyRequestFlow.entering_cabinet)
    brief_id = int((callback.data or "").rsplit(":", 1)[-1])
    await state.update_data(brief_id=brief_id)
    if isinstance(callback.message, Message):
        await screen.show(
            callback.message,
            _ASK_CABINET,
            _cancel_keyboard(),
            parse_mode="HTML",
            back=f"brief:{brief_id}",
        )
    await screen.ack(callback)


@router.message(StateFilter(KeyRequestFlow.entering_cabinet), F.text)
async def got_cabinet(message: Message, state: FSMContext) -> None:
    data = await state.get_data()
    await screen.busy(message)
    try:
        item = await client.create(int(data["brief_id"]), message.text or "-")
    except KeyRequestRefused as exc:
        # Состояние сохраняем: номер можно сразу прислать ещё раз.
        await screen.show(message, f"❌ {exc.reason}", reply_markup=_cancel_keyboard())
        return
    except CoreUnavailable:
        await screen.show(message, _UNAVAILABLE)
        return
    await state.clear()
    await _show_request(message, item)


@router.callback_query(F.data.startswith("keys:open:"))
async def open_request(callback: CallbackQuery) -> None:
    request_id = int((callback.data or "").rsplit(":", 1)[-1])
    await screen.ack(callback)
    if not isinstance(callback.message, Message):
        return
    try:
        items, _ = await client.list_requests()
    except CoreUnavailable:
        await screen.show(callback.message, _UNAVAILABLE)
        return
    item = next((row for row in items if row.id == request_id), None)
    if item is None:
        await screen.show(
            callback.message,
            "Этот запрос уже закрыт.",
            back="go:keys",
        )
        return
    await _show_request(callback.message, item)


@router.callback_query(F.data.regexp(r"^keys:((send|sent|reject|cancel):\d+|confirm:\d+:\w+)$"))
async def act(callback: CallbackQuery) -> None:
    """Действие над запросом: отправить, отметить, подтвердить, отклонить, снять."""
    _, action, request_id, *cabinet = (callback.data or "").split(":")
    if not isinstance(callback.message, Message):
        await screen.ack(callback)
        return
    await screen.busy(callback)  # ядро может ждать VK дольше, чем живёт нажатие
    try:
        if action == "confirm":
            item = await client.confirm(int(request_id), cabinet[0])
        else:
            item = await client.act(int(request_id), action)
    except KeyRequestRefused as exc:
        await screen.show(callback.message, f"❌ {exc.reason}")
        return
    except CoreUnavailable:
        await screen.show(callback.message, _UNAVAILABLE)
        return
    await _show_request(callback.message, item)


# --- ключи вручную --------------------------------------------------------------


@router.callback_query(F.data.startswith("keys:file:"))
async def ask_keys(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(KeyRequestFlow.entering_keys)
    await state.update_data(request_id=int((callback.data or "").rsplit(":", 1)[-1]))
    if isinstance(callback.message, Message):
        await screen.show(callback.message, _ASK_KEYS, _cancel_keyboard(), back="go:keys")
    await screen.ack(callback)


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
            await screen.delete_secret(message)
            await screen.show(
                message,
                "❌ Файл больше 2 МБ — это не похоже на ключи.",
                reply_markup=_cancel_keyboard(),
            )
            return
        try:
            buffer = await bot.download(document.file_id)
        except Exception as exc:  # noqa: BLE001 — сеть aiohttp бросает свои исключения
            logger.warning("key_requests: file download failed: %s", type(exc).__name__)
            await screen.delete_secret(message)
            await screen.show(message, "❌ Не смог скачать файл. Пришлите его ещё раз.")
            return
        data = buffer.read() if buffer is not None else None
    await screen.delete_secret(message)
    if data is None and not text:
        await screen.show(
            message,
            "❌ Здесь нет ни файла, ни текста. Картинку я не прочитаю — пришлите ключи текстом.",
            reply_markup=_cancel_keyboard(),
        )
        return
    await screen.busy(message, _CHECKING)
    try:
        item = await client.submit(request_id, text=text, data=data, filename=filename)
    except KeyRequestRefused as exc:
        await screen.show(message, f"❌ {exc.reason}", reply_markup=_cancel_keyboard())
        return
    except CoreUnavailable:
        await screen.show(message, _UNAVAILABLE)
        return
    await state.clear()
    await _show_request(message, item)


# --- чат ------------------------------------------------------------------------


@router.callback_query(F.data == "keys:chat")
async def ask_chat_token(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(KeyRequestFlow.entering_chat_token)
    if isinstance(callback.message, Message):
        await screen.show(
            callback.message,
            _ASK_CHAT_TOKEN,
            _cancel_keyboard(),
            parse_mode="HTML",
            back="go:keys",
        )
    await screen.ack(callback)


@router.message(StateFilter(KeyRequestFlow.entering_chat_token))
async def got_chat_token(message: Message, state: FSMContext) -> None:
    token = (message.text or "").strip()
    await screen.delete_secret(message)
    await screen.busy(message, _CHECKING)
    try:
        chats = await client.connect_chat(token)
    except KeyRequestRefused as exc:
        await screen.show(message, f"❌ {exc.reason}", reply_markup=_cancel_keyboard())
        return
    except CoreUnavailable:
        await screen.show(message, _UNAVAILABLE)
        return
    await state.clear()
    if not chats:
        await screen.show(message, _NO_CHATS)
        return
    rows = [[_button(title[:60], f"keys:peer:{peer_id}")] for peer_id, title in chats]
    await screen.show(
        message,
        "Ключ принят. В каком чате общаетесь с kotbot?",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
    )


@router.callback_query(F.data.startswith("keys:peer:"))
async def pick_chat(callback: CallbackQuery) -> None:
    await screen.ack(callback)
    if not isinstance(callback.message, Message):
        return
    await screen.busy(callback.message)
    try:
        chat = await client.choose_chat(int((callback.data or "").rsplit(":", 1)[-1]))
    except KeyRequestRefused as exc:
        await screen.show(callback.message, f"❌ {exc.reason}")
        return
    except CoreUnavailable:
        await screen.show(callback.message, _UNAVAILABLE)
        return
    await screen.show(
        callback.message,
        f"✅ Чат «{chat.peer_title}» подключён. Новые запросы отправляю и проверяю сам — "
        "раз в 10 минут.",
    )


@router.callback_query(F.data == "keys:chatoff")
async def turn_chat_off(callback: CallbackQuery) -> None:
    await screen.ack(callback)
    if not isinstance(callback.message, Message):
        return
    try:
        await client.disconnect_chat()
    except (KeyRequestRefused, CoreUnavailable):
        await screen.show(callback.message, _UNAVAILABLE)
        return
    await screen.show(callback.message, "🔌 Чат отключён, ключ сообщества стёрт.")
