"""Слой экранов: в чате с оператором одно рабочее сообщение (spec 2027-01-02 §8.1, §8.4).

Хендлеры не зовут `message.answer` и `edit_text`, а показывают экран:

    @router.message(Command("clients"))
    @router.callback_query(F.data == "go:clients")
    async def open_clients(event: Message | CallbackQuery) -> None:
        await screen.show(event, "👥 Клиенты", keyboard, back="nav:clients")

    @router.callback_query(F.data == "client:add")
    async def ask_name(callback: CallbackQuery, state: FSMContext) -> None:
        await state.set_state(AddClient.entering_name)
        await screen.show(callback, "Как зовут клиента?", back="go:clients", howto="add_client")

Правила:
- `here` — callback_data, по которой открывается сам этот экран. Такие экраны
  складываются в путь, и «Назад» ведёт на предыдущий из них, откуда бы ни пришли;
  `back` тогда нужен, только если путь пуст (экран открыли из уведомления). После `~`
  в callback_data идёт вид того же экрана (страница, период): `go:clients~active:2`.
- `back` — callback_data родительского экрана. Не задан: экран с `here`, с которого
  начали, иначе родитель текущего, поэтому шагам и ошибкам внутри сценария его указывать
  не нужно. Кнопки «⬅️ Назад» и «🏠 Главное меню» добавляются сами; обе прерывают ввод
  (`bot/dialog.py`).
- Префиксы `nav:` (разделы) и `go:` (вход в функцию) тоже прерывают ввод.
- `howto="ключ"` — кнопка «❔ Как это сделать», тексты в `bot/help_content.py: HOWTO`.
  Возврат перерисовывает тот же шаг, состояние диалога не меняется. На шаге диалога
  инструкция подставляется сама (`STEP_HOWTO`), `howto=""` её убирает.
- `private=True` — на экране секрет (код входа, ссылка со входом): текст не
  сохраняется в Redis. Чтобы на нём работала «❔ Как это сделать», нужен `restore`:
  callback_data, по которой хендлер нарисует этот экран заново.
- `note(event, "…")` — строка над следующим экраном этого же нажатия.
- Ответ оператора удаляет `bot/dialog.py` после обработки. Секрет, телефон и логин
  хендлер удаляет сам и сразу: `await screen.delete_secret(message)`.
- Если передан `CallbackQuery`, нажатие подтверждается само; если `callback.message`,
  хендлер зовёт `screen.ack(callback)`. Сырой `callback.answer()` не использовать: на
  просроченном нажатии он падает и обрывает хендлер.
- Перед запросом дольше пары секунд — `await screen.busy(event, "⏳ …")`: экран без
  кнопок, `back` сохраняется. Всё, что оператор нажал или написал до показа результата,
  `bot/dialog.py` отбросит. После `busy` хендлер обязан показать экран на любом исходе.
- Уведомления (фоновые сообщения) экранами не являются: их шлёт `bot.send_message`. Слой
  их не правит и не удаляет. Их кнопки работают, только если `callback_data` начинается
  с одного из `OPENING_PREFIXES`: действие (запуск, остановка, удаление) с такого
  сообщения не выполнится, кнопка должна открывать экран с подтверждением.
- Ядро недоступно: не сбрасывать состояние, а предложить «🔁 Повторить» (`BTN_RETRY`).
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections import defaultdict
from html import escape, unescape
from typing import Any, Final

from aiogram import Bot
from aiogram.enums import ContentType
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.fsm.storage.base import BaseStorage, StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    ReplyKeyboardMarkup,
)

from bot import channel
from bot.help_content import STEP_HOWTO

logger = logging.getLogger(__name__)

MENU_CD: Final = "nav:menu"
HOWTO_PREFIX: Final = "howto:"
RESUME_CD: Final = "screen:resume"
PAGE_PREFIX: Final = "screen:page:"

BTN_BACK: Final = "⬅️ Назад"
BTN_MENU: Final = "🏠 Главное меню"
BTN_HOWTO: Final = "❔ Как это сделать"
BTN_RETRY: Final = "🔁 Повторить"

# Кнопки, которые только открывают экран: их можно нажать и не на рабочем сообщении.
OPENING_PREFIXES: Final = (
    "nav:",
    "go:",
    "help:",
    "brief:",
    "keys:open:",
)
STALE: Final = "Экран устарел"

_BUSY = "⏳ Минутку, выполняю…"
_REPEATED = "🔁 Снова то же самое.\n\n"

# Сколько экранов назад помнит «Назад».
_TRAIL_LIMIT = 12

# Лимит MAX — 4000 знаков, Telegram — 4096 единиц UTF-16; запас нужен на строку с номером
# страницы.
_PAGE_LIMIT = 3900

_SECRET_NOT_DELETED = (
    "⚠️ Не смог удалить ваше сообщение с личными данными. Удалите его, пожалуйста, сами."
)

# Запись о рабочем сообщении чата лежит рядом с состоянием диалога, но под своим
# `destiny`: `state.clear()` её не трогает.
_storage: BaseStorage = MemoryStorage()
_locks: defaultdict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
_notes: dict[int, str] = {}
# Сколько экранов нарисовано в чате и занят ли он долгим запросом — по ним видно, что
# нажатие сделано до показа текущего экрана. Живёт в памяти: очередь нажатий тоже.
_versions: defaultdict[int, int] = defaultdict(int)
_busy: set[int] = set()


def configure(storage: BaseStorage) -> None:
    """Задать хранилище записей о рабочем сообщении (то же, что у FSM)."""
    global _storage
    _storage = storage
    _locks.clear()
    _notes.clear()
    _versions.clear()
    _busy.clear()


def _key(bot: Bot, chat_id: int) -> StorageKey:
    return StorageKey(bot_id=bot.id, chat_id=chat_id, user_id=chat_id, destiny="screen")


def _place(target: Message | CallbackQuery) -> tuple[Bot, int, int | None, bool]:
    """Бот, чат, номер сообщения и признак «это сообщение самого бота»."""
    bot = target.bot
    if bot is None:
        raise RuntimeError("событие не привязано к боту")
    if isinstance(target, CallbackQuery):
        if target.message is None:
            return bot, target.from_user.id, None, False
        return bot, target.message.chat.id, target.message.message_id, True
    own = target.from_user is not None and target.from_user.id == bot.id
    return bot, target.chat.id, target.message_id, own


# Кнопки под строкой ввода присылают свой текст: он работает как команда.
command_texts: Final[set[str]] = set()


def is_command(text: str | None) -> bool:
    """Команда `/имя` (в том числе неизвестная или с опечаткой) или кнопка под строкой ввода."""
    text = text or ""
    return text in command_texts or re.match(r"/[A-Za-z0-9_]{1,32}(@\w+)?(\s|$)", text) is not None


_FILES: Final = frozenset(
    {
        ContentType.PHOTO,
        ContentType.VIDEO,
        ContentType.DOCUMENT,
        ContentType.ANIMATION,
        ContentType.AUDIO,
        ContentType.VOICE,
        ContentType.VIDEO_NOTE,
    }
)


def has_file(message: Message) -> bool:
    """Файл или медиа: такие сообщения молча не удаляем."""
    return message.content_type in _FILES


def _goes_below(message: Message) -> bool:
    # Нижнюю кнопку нажимают из-под уведомлений, а в MAX ответ человека остаётся в чате.
    return channel.is_max() or is_command(message.text) or has_file(message)


def version(chat_id: int) -> int:
    """Номер последнего нарисованного в чате экрана."""
    return _versions[chat_id]


def is_busy(chat_id: int) -> bool:
    """Показан ли сейчас экран «⏳»."""
    return chat_id in _busy


def release(chat_id: int) -> None:
    """Обработка события закончена: даже после сбоя чат не должен остаться занятым."""
    _busy.discard(chat_id)


async def _load(bot: Bot, chat_id: int) -> dict[str, Any]:
    """Запись о рабочем сообщении. Хранилище отказало — показываем экран без неё:
    иначе пропал бы результат уже выполненного действия."""
    try:
        return dict(await _storage.get_data(_key(bot, chat_id)))
    except Exception:  # noqa: BLE001 — у каждого хранилища свои исключения
        logger.warning("screen: storage is unavailable, record was not read")
        return {}


async def _save(bot: Bot, chat_id: int, record: dict[str, Any]) -> None:
    try:
        await _storage.set_data(_key(bot, chat_id), record)
    except Exception:  # noqa: BLE001 — см. `_load`
        logger.warning("screen: storage is unavailable, record was not saved")


def _utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _paginate(text: str, parse_mode: str | None) -> tuple[list[str], str | None]:
    """Разбить длинный текст на страницы по строкам. Длинный HTML теряет разметку:
    разрез мог бы пройти внутри тега, и Telegram отклонил бы сообщение целиком."""
    if _utf16_len(text) <= _PAGE_LIMIT:
        return [text], parse_mode
    if parse_mode is not None:
        text = unescape(re.sub(r"</?[a-z][^>]*>", "", text))
    pages = [""]
    for line in text.splitlines(keepends=True):
        # Строка длиннее страницы режется жёстко; половина лимита — запас на эмодзи.
        step = _PAGE_LIMIT // 2 if _utf16_len(line) > _PAGE_LIMIT else len(line)
        for start in range(0, len(line), step):
            chunk = line[start : start + step]
            if _utf16_len(pages[-1] + chunk) > _PAGE_LIMIT:
                pages.append("")
            pages[-1] += chunk
    return [page for page in pages if page.strip()], None


def _button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def _nav_row(back: str) -> list[InlineKeyboardButton]:
    return [_button(BTN_BACK, back), _button(BTN_MENU, MENU_CD)]


def _page_view(view: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
    """Текст и клавиатура текущей страницы экрана."""
    rows = InlineKeyboardMarkup.model_validate(view["markup"]).inline_keyboard
    pages, page = view["pages"], view["page"]
    if len(pages) == 1:
        return pages[0], InlineKeyboardMarkup(inline_keyboard=rows)
    turn = []
    if page > 0:
        turn.append(_button("◀ Начало текста", f"{PAGE_PREFIX}{page - 1}"))
    if page + 1 < len(pages):
        turn.append(_button("Продолжение ▶", f"{PAGE_PREFIX}{page + 1}"))
    text = f"{pages[page].rstrip()}\n\nСтраница {page + 1} из {len(pages)}"
    return text, InlineKeyboardMarkup(inline_keyboard=[turn, *rows])


def _walk(trail: list[str], here: str) -> list[str]:
    """Путь с учётом нового экрана: возврат на пройденный экран обрезает путь до него."""
    if here == MENU_CD:
        return [here]
    if here.startswith("nav:"):
        return [MENU_CD, here]  # раздел открывают и нижней кнопкой, с любого экрана
    slots = [step.split("~")[0] for step in trail]
    slot = here.split("~")[0]
    if slot in slots:
        trail = trail[: slots.index(slot)]
    return [*trail, here][-_TRAIL_LIMIT:]


async def _step_howto(bot: Bot, chat_id: int) -> str | None:
    """Инструкция текущего шага диалога: в личном чате номер чата равен номеру человека."""
    try:
        state = await _storage.get_state(StorageKey(bot.id, chat_id, chat_id))
    except Exception:  # noqa: BLE001 — см. `_load`
        return None
    return STEP_HOWTO.get(state or "")


async def _render(
    target: Message | CallbackQuery,
    record: dict[str, Any],
    view: dict[str, Any],
    *,
    remark: str = "",
    busy: bool = False,
) -> None:
    """Нарисовать экран в рабочем сообщении и запомнить его. Вызывать под замком чата.

    `remark` — строка над экраном, которая с ним не запоминается.
    """
    bot, chat_id, message_id, is_screen = _place(target)
    working: int | None = record.get("message_id")
    # Записи нет — шлём новое: нажатое сообщение может быть уведомлением, его не трогаем.
    edit_id = working
    if (
        message_id is not None
        and working is not None
        and message_id > working
        and (is_screen or (isinstance(target, Message) and _goes_below(target)))
    ):
        # Нажато уведомление ниже рабочего сообщения, пришла команда или файл: экран нужен
        # внизу чата, правка старого сообщения осталась бы незамеченной.
        edit_id = None

    text, markup = _page_view(view)
    if remark:
        text = f"{escape(remark) if view['parse_mode'] else remark}\n\n{text}"
    if edit_id is not None:
        try:
            await bot.edit_message_text(
                text,
                chat_id=chat_id,
                message_id=edit_id,
                parse_mode=view["parse_mode"],
                reply_markup=markup,
            )
        except TelegramBadRequest as exc:
            if "not modified" in str(exc):
                if not is_screen:
                    # Тот же ответ на новое сообщение: без правки ошибка выглядит зависанием.
                    await bot.edit_message_text(
                        _REPEATED + text,
                        chat_id=chat_id,
                        message_id=edit_id,
                        parse_mode=view["parse_mode"],
                        reply_markup=markup,
                    )
            else:
                logger.info("screen: cannot edit the working message, sending a new one")
                working, edit_id = edit_id, None
    if edit_id is None:
        sent = await bot.send_message(
            chat_id, text, parse_mode=view["parse_mode"], reply_markup=markup
        )
        edit_id = sent.message_id

    saved = {**view, "pages": [], "markup": None} if view["private"] else view
    buttons = [b.callback_data for row in markup.inline_keyboard for b in row if b.callback_data]
    await _save(bot, chat_id, {**saved, "message_id": edit_id, "buttons": buttons})
    _versions[chat_id] += 1
    if busy:
        _busy.add(chat_id)
    else:
        _busy.discard(chat_id)
    if working is not None and working != edit_id:
        await _retire(bot, chat_id, working)


async def _retire(bot: Bot, chat_id: int, message_id: int) -> None:
    """Убрать прежнее рабочее сообщение."""
    if await _delete(bot, chat_id, message_id):
        return
    # Telegram не удаляет сообщения старше 48 часов: снимаем хотя бы кнопки.
    try:
        await bot.edit_message_reply_markup(
            chat_id=chat_id, message_id=message_id, reply_markup=None
        )
    except TelegramAPIError:
        logger.debug("screen: old keyboard was not removed")


async def pin_keyboard(
    target: Message | CallbackQuery, text: str, markup: ReplyKeyboardMarkup, *, renew: bool = False
) -> None:
    """Поставить кнопки под строку ввода, если их ещё нет (`renew` — поставить заново).

    Telegram показывает их, пока цело сообщение, с которым они пришли: оно своё, бот его не
    трогает. Рабочее сообщение убираем, следующий экран нарисуется под новым.
    """
    bot, chat_id, _, _ = _place(target)
    key = StorageKey(bot_id=bot.id, chat_id=chat_id, user_id=chat_id, destiny="keyboard")
    async with _locks[chat_id]:
        try:
            old = (await _storage.get_data(key)).get("message_id")
            if old is not None and not renew:
                await _storage.set_data(key, {"message_id": old})  # продлить срок хранения
                return
            sent = await bot.send_message(chat_id, text, reply_markup=markup)
            await _storage.set_data(key, {"message_id": sent.message_id})
        except TelegramAPIError:
            raise
        except Exception:  # noqa: BLE001 — см. `_load`
            logger.warning("screen: storage is unavailable, keyboard state is unknown")
            return
        if old is not None:
            await _delete(bot, chat_id, old)
        working = (await _load(bot, chat_id)).get("message_id")
        if working is not None:
            await _retire(bot, chat_id, working)
            await _save(bot, chat_id, {})


async def busy(target: Message | CallbackQuery, text: str = _BUSY) -> None:
    """Показать «⏳» без кнопок на время долгого запроса. Дальше нужен `show`."""
    bot, chat_id, _, _ = _place(target)
    async with _locks[chat_id]:
        record = await _load(bot, chat_id)
        view: dict[str, Any] = {
            "pages": [text],
            "page": 0,
            "parse_mode": None,
            "markup": {"inline_keyboard": []},
            "back": record.get("back"),
            "here": record.get("here"),
            "trail": record.get("trail"),
            "private": False,
        }
        await _render(target, record, view, busy=True)
    if isinstance(target, CallbackQuery):
        await ack(target)


async def show(
    target: Message | CallbackQuery,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
    *,
    parse_mode: str | None = None,
    here: str | None = None,
    back: str | None = None,
    howto: str | None = None,
    private: bool = False,
    restore: str | None = None,
    nav: bool = True,
) -> None:
    """Показать экран в рабочем сообщении чата. Правила — в докстринге модуля.

    `nav=False` — без общих кнопок: главное меню и справка, у которой они свои.
    """
    if private and howto and not restore:
        raise ValueError("экран с секретом не сохраняется, вернуться из инструкции некуда")
    bot, chat_id, _, _ = _place(target)
    async with _locks[chat_id]:
        record = await _load(bot, chat_id)
        trail = list(record.get("trail") or [])
        if here:
            trail = _walk(trail, here)
            back = trail[-2] if len(trail) > 1 else back or MENU_CD
        else:
            back = back or record.get("here") or record.get("back") or MENU_CD
        if howto is None and nav and (restore or not private):
            howto = await _step_howto(bot, chat_id)
        rows = list(reply_markup.inline_keyboard) if reply_markup else []
        if howto:
            rows.append([_button(BTN_HOWTO, HOWTO_PREFIX + howto)])
        if nav:
            rows.append(_nav_row(back))
        if remark := _notes.pop(chat_id, None):
            text = f"{escape(remark) if parse_mode else remark}\n\n{text}"
        pages, parse_mode = _paginate(text, parse_mode)
        await _render(
            target,
            record,
            {
                "pages": pages,
                "page": 0,
                "parse_mode": parse_mode,
                "markup": InlineKeyboardMarkup(inline_keyboard=rows).model_dump(exclude_none=True),
                "back": back if nav else None,
                "here": here,
                "trail": trail,
                "private": private,
                "restore": restore,
            },
        )
    if isinstance(target, CallbackQuery):
        await ack(target)


async def current(target: Message | CallbackQuery) -> dict[str, Any]:
    """Запись о рабочем сообщении чата: `message_id`, `buttons`, `back`. Пусто — записи нет."""
    bot, chat_id, _, _ = _place(target)
    return await _load(bot, chat_id)


async def redraw(
    target: Message | CallbackQuery,
    *,
    page: int | None = None,
    resume: bool = False,
    remark: str = "",
) -> bool:
    """Перерисовать сохранённый экран: тот же, другую его страницу или шаг до инструкции.

    `remark` — разовая строка над ним (обычный текст).

    `False` — рисовать нечего (экран с секретом или запись потеряна).
    """
    bot, chat_id, _, _ = _place(target)
    async with _locks[chat_id]:
        record = await _load(bot, chat_id)
        view = record.get("resume") if resume else record
        if not view or not view.get("pages"):
            return False
        if page is not None:
            view["page"] = max(0, min(page, len(view["pages"]) - 1))
        await _render(target, record, view, remark=remark)
    return True


async def open_howto(callback: CallbackQuery, text: str) -> None:
    """Открыть инструкцию поверх шага. «Назад» вернёт шаг, введённое не теряется."""
    bot, chat_id, _, _ = _place(callback)
    async with _locks[chat_id]:
        record = await _load(bot, chat_id)
        pages, parse_mode = _paginate(text, "HTML")
        # Инструкцию могли открыть дважды: путь к самому экрану тогда лежит в ней же.
        restore = record.get("restore")
        markup = InlineKeyboardMarkup(inline_keyboard=[_nav_row(restore or RESUME_CD)])
        await _render(
            callback,
            record,
            {
                "pages": pages,
                "page": 0,
                "parse_mode": parse_mode,
                "markup": markup.model_dump(exclude_none=True),
                "back": record.get("back"),
                "here": record.get("here"),
                "trail": record.get("trail"),
                "private": False,
                "restore": restore,
                "resume": record,
            },
        )
    await ack(callback)


def note(target: Message | CallbackQuery, text: str) -> None:
    """Добавить строку (обычный текст, без HTML) над следующим экраном."""
    chat_id = _place(target)[1]
    _notes[chat_id] = f"{_notes[chat_id]}\n\n{text}" if chat_id in _notes else text


def is_stranded(record: dict[str, Any]) -> bool:
    """В записи остался «⏳» без кнопок: бот перезапустился посреди долгого запроса.

    Вызывать, когда очередь дошла до события: свой `busy` к этому моменту уже снят.
    """
    return record.get("message_id") is not None and not record["buttons"]


def drop_note(target: Message | CallbackQuery) -> None:
    """Забыть непоказанную строку прошлого нажатия."""
    _notes.pop(_place(target)[1], None)


async def ack(
    callback: CallbackQuery, text: str | None = None, *, show_alert: bool = False
) -> None:
    """Погасить «часики» на кнопке. Просроченное нажатие — не ошибка.

    Окно (`show_alert`) — единственный ответ оператору, поэтому если Telegram его не
    принял, тот же текст показываем экраном.
    """
    try:
        await callback.answer(text, show_alert=show_alert)
    except TelegramAPIError:
        logger.debug("screen: callback answer failed")
        if show_alert and text:
            await show(callback, text)


async def _delete(bot: Bot, chat_id: int, message_id: int) -> bool:
    try:
        await bot.delete_message(chat_id, message_id)
    except TelegramAPIError as exc:
        if "message to delete not found" in str(exc):
            return True
        logger.debug("screen: message was not deleted")
        return False
    return True


async def delete_reply(message: Message) -> bool:
    """Удалить ответ оператора. Отказ Telegram — не ошибка, вернётся `False`."""
    try:
        await message.delete()
    except TelegramAPIError as exc:
        if "message to delete not found" in str(exc):
            return True  # уже удалено
        logger.debug("screen: reply was not deleted")
        return False
    return True


async def delete_secret(message: Message) -> None:
    """Удалить секрет, телефон или логин. Не вышло — просим оператора: данные остались в чате."""
    if not await delete_reply(message):
        logger.warning("screen: message with private data was not deleted")
        await message.answer(_SECRET_NOT_DELETED)
