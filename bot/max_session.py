"""MAX вместо Telegram под теми же хендлерами (spec 2027-01-02-max-bot, A1, A3).

Сессия aiogram: вызовы бота переводит в запросы MAX, события MAX — в `Update`.

Люди. Оператор MAX получает свой Telegram ID из `OPERATOR_MAX_IDS`: под ним его знает ядро.
Все остальные — отрицательный номер, поэтому чужой ID в MAX, случайно равный Telegram ID
оператора, доступа не даёт.

Сообщения. У MAX номер строковый (`mid`), у aiogram числовой: числом служит `seq`, порядковый
номер в чате, а `mid` сообщений бота лежит в хранилище диалогов. Чужих там нет, и удалить
сообщение человека бот даже не пробует: MAX этого не разрешает.

Файлы. `file_id` — вид и адрес (`img|https://…`), у видео вместо адреса токен.
"""

from __future__ import annotations

import io
import logging
from collections.abc import AsyncGenerator
from itertools import count
from typing import Any, Final
from urllib.parse import parse_qs, urlsplit

from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.client.telegram import TelegramAPIServer
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramNetworkError
from aiogram.fsm.storage.base import BaseStorage, StorageKey
from aiogram.methods import (
    AnswerCallbackQuery,
    DeleteMessage,
    EditMessageReplyMarkup,
    EditMessageText,
    GetFile,
    SendMessage,
    SetMyCommands,
    TelegramMethod,
)
from aiogram.types import File, InlineKeyboardButton, InlineKeyboardMarkup, Message, Update
from integrations.max_api import MaxApi, MaxApiError, callback_button, keyboard
from PIL import Image

logger = logging.getLogger(__name__)

# Тот же предел, что у Telegram: о нём говорят подсказки бота.
MAX_FILE_BYTES: Final = 20 * 1024 * 1024
# У события «бот запущен» нет сообщения, а экран нужен внизу чата.
_LAST: Final = 2**62
_MAX_ROWS: Final = 30
_VIDEO_SIZES: Final = ("mp4_1080", "mp4_720", "mp4_480", "mp4_360", "mp4_240", "mp4_144")


class FileTooLarge(Exception):
    """Файл больше `MAX_FILE_BYTES`."""


def _link_for(button: InlineKeyboardButton) -> str | None:
    """Адрес кнопки-ссылки. Мини-приложения в MAX нет: карточку клиента откроет панель."""
    if button.web_app is None:
        return button.url
    url = urlsplit(button.web_app.url)
    client = parse_qs(url.query).get("client")
    return f"{url.scheme}://{url.netloc}/admin.html#/clients/{client[0]}" if client else None


def _buttons(markup: InlineKeyboardMarkup | None) -> list[dict[str, Any]]:
    rows = []
    for row in markup.inline_keyboard if markup else []:
        line = []
        for button in row:
            if button.callback_data:
                line.append(callback_button(button.text, button.callback_data))
            elif link := _link_for(button):
                line.append({"type": "link", "text": button.text[:128], "url": link})
        if line:
            rows.append(line)
    # Длинный список: по несколько кнопок в ряд, иначе MAX отклонит всё сообщение.
    size = -(-len(rows) // _MAX_ROWS) or 1
    return keyboard([sum(rows[i : i + size], []) for i in range(0, len(rows), size)])


def _media(item: dict[str, Any]) -> dict[str, Any] | None:
    """Вложение MAX как поле сообщения aiogram; остальные виды бот не принимает."""
    payload = item.get("payload") or {}
    unique = str(payload.get("token") or payload.get("url"))
    size = {"width": item.get("width") or 0, "height": item.get("height") or 0}
    if item.get("type") == "image":
        # Размеров MAX не присылает: их по самой картинке узнает ядро.
        return {"photo": [{"file_id": f"img|{payload['url']}", "file_unique_id": unique, **size}]}
    if item.get("type") == "video":
        video = {"file_id": f"vid|{payload['token']}", "file_unique_id": unique, **size}
        return {"video": {**video, "duration": item.get("duration") or 0}}
    if item.get("type") == "file":
        return {
            "document": {
                "file_id": f"doc|{payload['url']}",
                "file_unique_id": unique,
                "file_name": item.get("filename"),
                "file_size": item.get("size"),
            }
        }
    return None


def _as_jpeg(raw: bytes) -> bytes:
    """Картинку, которую не примет VK (MAX отдаёт и WebP), перевести в JPEG."""
    try:
        with Image.open(io.BytesIO(raw), formats=("JPEG", "PNG", "WEBP")) as image:
            if image.format in ("JPEG", "PNG"):
                return raw
            out = io.BytesIO()
            image.convert("RGB").save(out, "JPEG", quality=95)
            return out.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError):
        return raw  # понятный отказ даст проверка в ядре


class MaxSession(BaseSession):
    """Транспорт бота MAX."""

    def __init__(self, api: MaxApi, operators: dict[int, int], storage: BaseStorage) -> None:
        super().__init__(api=TelegramAPIServer(base="", file="{path}"))
        self.max = api
        self._operators = operators
        self._max_ids = {person: max_id for max_id, person in operators.items()}
        self._storage = storage
        self._updates = count(1)

    # --- люди и номера сообщений -------------------------------------------------

    def _person(self, max_id: int) -> int:
        return self._operators.get(max_id, -abs(max_id))

    def _max_id(self, method: TelegramMethod[Any], person: int) -> int:
        if person in self._max_ids:
            return self._max_ids[person]
        if person < 0:
            return -person
        raise TelegramBadRequest(method=method, message="this operator has no MAX account")

    def _mid_key(self, bot: Bot, person: int, number: int) -> StorageKey:
        return StorageKey(bot_id=bot.id, chat_id=person, user_id=number, destiny="max")

    async def _mid(self, bot: Bot, method: EditMessageText | EditMessageReplyMarkup) -> str:
        key = self._mid_key(bot, int(method.chat_id or 0), int(method.message_id or 0))
        mid = (await self._storage.get_data(key)).get("mid")
        if mid is None:
            raise TelegramBadRequest(method=method, message="message to edit not found")
        return str(mid)

    # --- бот → MAX ---------------------------------------------------------------

    async def make_request(
        self,
        bot: Bot,
        method: TelegramMethod[Any],
        timeout: int | None = None,  # noqa: ASYNC109 — сигнатура aiogram
    ) -> Any:
        try:
            return await self._request(bot, method)
        except MaxApiError as exc:
            if exc.status == 0:
                raise TelegramNetworkError(method=method, message=str(exc)) from exc
            # Отказ по существу: экран на него отвечает новым сообщением.
            refused = exc.status < 500 and exc.status not in (401, 403, 429)
            error = TelegramBadRequest if refused else TelegramAPIError
            raise error(method=method, message=str(exc)) from exc

    async def _request(self, bot: Bot, method: TelegramMethod[Any]) -> Any:
        if isinstance(method, SendMessage):
            person = int(method.chat_id)
            reply = await self.max.call(
                "POST",
                "/messages",
                params={"user_id": self._max_id(method, person)},
                json=self._body(method.text, method.parse_mode, method.reply_markup),
            )
            sent = reply["message"]
            await self._remember(bot, person, sent)
            return self._message(bot, person, sent)
        if isinstance(method, EditMessageText):
            await self.max.call(
                "PUT",
                "/messages",
                params={"message_id": await self._mid(bot, method)},
                json=self._body(method.text or "", method.parse_mode, method.reply_markup),
            )
            return True
        if isinstance(method, EditMessageReplyMarkup):
            await self.max.call(
                "PUT",
                "/messages",
                params={"message_id": await self._mid(bot, method)},
                json={"attachments": _buttons(method.reply_markup)},
            )
            return True
        if isinstance(method, DeleteMessage):
            key = self._mid_key(bot, int(method.chat_id), method.message_id)
            mid = (await self._storage.get_data(key)).get("mid")
            if mid is None:
                raise TelegramBadRequest(method=method, message="message can't be deleted")
            await self.max.call("DELETE", "/messages", params={"message_id": mid})
            return True
        if isinstance(method, AnswerCallbackQuery):
            if method.text:
                await self.max.call(
                    "POST",
                    "/answers",
                    params={"callback_id": method.callback_query_id},
                    json={"notification": method.text},
                )
            return True
        if isinstance(method, SetMyCommands):
            commands = [{"name": c.command, "description": c.description} for c in method.commands]
            await self.max.call("PATCH", "/me/commands", json={"commands": commands})
            return True
        if isinstance(method, GetFile):
            return File(
                file_id=method.file_id,
                file_unique_id=method.file_id,
                file_path=await self._file_path(method),
            )
        raise TelegramBadRequest(method=method, message="not supported in MAX")

    @staticmethod
    def _body(text: str, parse_mode: Any, markup: Any) -> dict[str, Any]:
        inline = markup if isinstance(markup, InlineKeyboardMarkup) else None
        body: dict[str, Any] = {"text": text, "attachments": _buttons(inline)}
        if parse_mode == "HTML":
            body["format"] = "html"
        return body

    async def _file_path(self, method: GetFile) -> str:
        kind, _, value = method.file_id.partition("|")
        if kind != "vid":
            return method.file_id
        urls = (await self.max.call("GET", f"/videos/{value}")).get("urls") or {}
        url = next((urls[size] for size in _VIDEO_SIZES if urls.get(size)), None)
        if url is None:
            raise TelegramBadRequest(method=method, message="video is not available")
        return f"vid|{url}"

    async def stream_content(
        self,
        url: str,
        headers: dict[str, Any] | None = None,
        timeout: int = 30,  # noqa: ASYNC109 — сигнатура aiogram
        chunk_size: int = 65536,
        raise_for_status: bool = True,
    ) -> AsyncGenerator[bytes, None]:
        """Скачать файл целиком. Токен бота на адрес файла не уходит."""
        kind, _, address = url.partition("|")
        if urlsplit(address).scheme != "https":
            raise ValueError("file address is not https")
        raw = bytearray()
        async with self.max.http.stream("GET", address, follow_redirects=True) as response:
            response.raise_for_status()
            async for chunk in response.aiter_bytes(chunk_size):
                raw += chunk
                if len(raw) > MAX_FILE_BYTES:
                    raise FileTooLarge
        yield _as_jpeg(bytes(raw)) if kind == "img" else bytes(raw)

    async def close(self) -> None:
        await self.max.close()

    # --- MAX → бот ---------------------------------------------------------------

    async def updates(self, bot: Bot, event: dict[str, Any]) -> list[Update]:
        """События aiogram для одного события MAX. Чужое и непонятное — пустой список."""
        kind = event.get("update_type")
        if kind == "bot_started":
            user = event["user"]
            text = f"/start {event.get('payload') or ''}".strip()
            body = {"timestamp": event["timestamp"], "body": {"seq": _LAST, "text": text}}
            return [self._update(bot, message=self._incoming(user, body, {"text": text}))]
        if kind == "message_created":
            message = event["message"]
            user = message.get("sender")
            dialog = message["recipient"].get("chat_type") == "dialog"
            if user is None or user.get("is_bot") or not dialog:
                return []
            return [
                self._update(bot, message=self._incoming(user, message, content))
                for content in _contents(message)
            ]
        if kind == "message_callback":
            return [self._update(bot, callback_query=await self._pressed(bot, event))]
        return []

    def _update(self, bot: Bot, **event: Any) -> Update:
        data = {"update_id": next(self._updates), **event}
        return Update.model_validate(data, context={"bot": bot})

    def _user(self, user: dict[str, Any]) -> dict[str, Any]:
        person = self._person(int(user["user_id"]))
        if person > 0:
            self._max_ids[person] = int(user["user_id"])  # два аккаунта: отвечаем туда, где пишут
        else:
            # По этой строке владелец узнаёт номер для `OPERATOR_MAX_IDS`.
            logger.info("max: user %s is not an operator", user["user_id"])
        return {"id": person, "is_bot": False, "first_name": user.get("first_name") or "-"}

    def _incoming(
        self, user: dict[str, Any], message: dict[str, Any], content: dict[str, Any]
    ) -> dict[str, Any]:
        sender = self._user(user)
        return {
            "message_id": (message.get("body") or {}).get("seq", _LAST),
            "date": message["timestamp"] // 1000,
            "chat": {"id": sender["id"], "type": "private"},
            "from": sender,
            **content,
        }

    async def _pressed(self, bot: Bot, event: dict[str, Any]) -> dict[str, Any]:
        callback, message = event["callback"], event.get("message")
        sender = self._user(callback["user"])
        pressed = {
            "id": callback["callback_id"],
            "from": sender,
            "chat_instance": "max",
            "data": callback.get("payload") or "",
        }
        if message and message.get("body"):
            await self._remember(bot, sender["id"], message)
            pressed["message"] = self._message(bot, sender["id"], message)
        return pressed

    async def _remember(self, bot: Bot, person: int, message: dict[str, Any]) -> None:
        body = message["body"]
        await self._storage.set_data(self._mid_key(bot, person, body["seq"]), {"mid": body["mid"]})

    @staticmethod
    def _message(bot: Bot, person: int, message: dict[str, Any]) -> Message:
        """Сообщение самого бота."""
        return Message.model_validate(
            {
                "message_id": message["body"]["seq"],
                "date": message["timestamp"] // 1000,
                "chat": {"id": person, "type": "private"},
                "from": {"id": bot.id, "is_bot": True, "first_name": "bot"},
                "text": message["body"].get("text") or "",
            },
            context={"bot": bot},
        )


def _contents(message: dict[str, Any]) -> list[dict[str, Any]]:
    """Содержимое сообщения. Несколько файлов — несколько сообщений, как альбом в Telegram."""
    body = message.get("body") or {}
    link = message.get("link") or {}
    if not body.get("text") and not body.get("attachments") and link.get("type") == "forward":
        body = link.get("message") or {}  # переслали без своих слов
    text = body.get("text") or ""
    files = [found for item in body.get("attachments") or [] if (found := _media(item))]
    if not files:
        return [{"text": text} if text else {}]
    if text:
        files[0]["caption"] = text
    return files
