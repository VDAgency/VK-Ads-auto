"""Бот в MAX: те же хендлеры через `MaxSession` (spec 2027-01-02-max-bot).

Вместо MAX — `_Server`: принимает запросы бота, как описано в его API, и помнит чат.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable, Iterator
from typing import Any

import httpx
import pytest
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiohttp.test_utils import TestClient, TestServer
from bot import channel, max_main, screen
from bot.max_main import WEBHOOK_PATH, build_app, webhook_secret
from bot.max_session import MAX_FILE_BYTES, FileTooLarge, MaxSession
from bot.menu import setup_bot_commands
from config.settings import get_settings
from db.models import Brief, Campaign, Client
from integrations.max_api import BASE_URL, MaxApi, MaxApiError
from PIL import Image
from pydantic import SecretStr
from sqlalchemy import select

from tests import test_bot_real_core as real_core
from tests.test_bot_real_core import _CoreEnv, _photo, core  # noqa: F401 — фикстура
from tests.test_bot_screen import _BOT_ID, _OPERATOR, _detach_routers, _Env, run  # noqa: F401
from tests.test_launch_reliability import _PAYLOAD, FakeVk, _fake_vk  # noqa: F401 — фикстура

REAL_SCREEN = True

_MAX_OPERATOR = 9001
_SEND = ("POST", "/messages")
_NOW_MS = 1_798_848_000_000
_TAG = re.compile(r"</?\w+>")


@pytest.fixture(autouse=True)
def _max_channel() -> Iterator[None]:
    channel.use_max()
    yield
    channel.use_max(False)


class _Server:
    """Личный чат в MAX глазами его API."""

    def __init__(self) -> None:
        self.messages: dict[int, dict[str, Any]] = {}
        self.calls: list[tuple[str, str, dict[str, Any], dict[str, Any] | None]] = []
        self.texts: list[str] = []
        self.labels: set[str] = set()
        self.toasts: list[str] = []
        self.last = 1000

    def add(self, text: str, own: bool = False, buttons: Any = None) -> int:
        self.last += 7  # номера идут по возрастанию, но не подряд
        self.messages[self.last] = {"text": text, "buttons": buttons or [], "own": own}
        return self.last

    def message(self, seq: int, sender: dict[str, Any]) -> dict[str, Any]:
        return {
            "sender": sender,
            "recipient": {"chat_id": 5, "chat_type": "dialog", "user_id": 1},
            "timestamp": _NOW_MS,
            "body": {"mid": f"mid.{seq:x}", "seq": seq, "text": self.messages[seq]["text"]},
        }

    def _check(self, body: dict[str, Any]) -> list[list[dict[str, Any]]]:
        assert 0 < len(body["text"]) <= 4000
        if body.get("format") == "html":
            assert "<" not in _TAG.sub("", body["text"])
        self.texts.append(body["text"])
        rows: list[list[dict[str, Any]]] = []
        for item in body["attachments"]:
            assert item["type"] == "inline_keyboard"
            rows = item["payload"]["buttons"]
            assert 0 < len(rows) <= 30
        for row in rows:
            links = [button for button in row if button["type"] == "link"]
            assert 0 < len(row) <= (3 if links else 7)
            for button in row:
                assert 0 < len(button["text"]) <= 128
                assert button.get("payload") or button["url"].startswith("https://")
                self.labels.add(button["text"])
        return rows

    def _own(self, params: dict[str, Any]) -> int:
        seq = int(str(params["message_id"]).removeprefix("mid."), 16)
        if not self.messages.get(seq, {}).get("own"):
            raise MaxApiError(200, "not.found")
        return seq

    async def call(
        self, method: str, path: str, *, params: Any = None, json: Any = None
    ) -> dict[str, Any]:
        self.calls.append((method, path, params or {}, json))
        if (method, path) == ("POST", "/messages"):
            seq = self.add(json["text"], own=True, buttons=self._check(json))
            return {"message": self.message(seq, {"user_id": _BOT_ID, "is_bot": True})}
        if (method, path) == ("PUT", "/messages"):
            seq = self._own(params)
            if "text" in json:
                self.messages[seq].update(text=json["text"], buttons=self._check(json))
            else:
                self.messages[seq]["buttons"] = []
            return {"success": True}
        if (method, path) == ("DELETE", "/messages"):
            del self.messages[self._own(params)]
            return {"success": True}
        if path == "/answers":
            self.toasts.append(json["notification"])
            return {"success": True}
        if path.startswith("/videos/"):
            return {"urls": {"mp4_1080": None, "mp4_720": "https://cdn.test/720.mp4"}}
        if path == "/me":
            return {"user_id": _BOT_ID}
        if path in ("/me/commands", "/subscriptions"):
            return {}
        raise AssertionError((method, path))


def _user(number: int = _MAX_OPERATOR) -> dict[str, Any]:
    return {"user_id": number, "first_name": "Имя", "is_bot": False}


class _MaxEnv(_CoreEnv):
    """Тот же человек за клавиатурой, но события приходят в формате MAX."""

    def __init__(self, maker: Any = None) -> None:
        _Env.__init__(self, MemoryStorage())
        self.maker = maker
        self.server = _Server()
        self.chat = self.server  # type: ignore[assignment]
        self.session = MaxSession(
            self.server,  # type: ignore[arg-type]
            {_MAX_OPERATOR: _OPERATOR},
            self.storage,
        )
        self.bot = Bot(f"{_BOT_ID}:max", session=self.session)

    async def event(self, **event: Any) -> None:
        for update in await self.session.updates(self.bot, {"timestamp": _NOW_MS, **event}):
            await self.dispatcher.feed_update(self.bot, update)

    async def write(  # type: ignore[override]
        self,
        text: str | None,
        user_id: int = _MAX_OPERATOR,
        attachments: list[dict[str, Any]] | None = None,
        **_: Any,
    ) -> int:
        seq = self.server.add(text or "")
        message = self.server.message(seq, _user(user_id))
        message["body"]["attachments"] = attachments
        await self.event(update_type="message_created", message=message)
        return seq

    async def press(  # type: ignore[override]
        self, data: str, message_id: int | None = None, *, user_id: int = _MAX_OPERATOR
    ) -> None:
        seq = message_id or self.screen_id
        await self.event(
            update_type="message_callback",
            callback={"callback_id": "cb", "payload": data, "user": _user(user_id)},
            message=self.server.message(seq, {"user_id": _BOT_ID, "is_bot": True}),
        )

    @property
    def screen_id(self) -> int:
        """Экран — нижнее сообщение чата и единственное с кнопками."""
        (seq,) = [n for n, message in self.server.messages.items() if message["buttons"]]
        assert seq == max(self.server.messages)
        return seq

    @property
    def text(self) -> str:
        return str(self.server.messages[self.screen_id]["text"])

    @property
    def buttons(self) -> list[str]:
        rows = self.server.messages[self.screen_id]["buttons"]
        return [button["payload"] for row in rows for button in row if "payload" in button]

    @property
    def links(self) -> list[str]:
        rows = self.server.messages[self.screen_id]["buttons"]
        return [button["url"] for row in rows for button in row if "url" in button]


Scenario = Callable[[_MaxEnv], Awaitable[None]]


def _run(scenario: Scenario) -> None:
    async def main() -> None:
        _detach_routers()
        await scenario(_MaxEnv())

    asyncio.run(main())
    _detach_routers()


# --- экраны -----------------------------------------------------------------------


def test_started_bot_shows_sections_under_the_message() -> None:
    async def scenario(env: _MaxEnv) -> None:
        await env.event(update_type="bot_started", chat_id=5, user=_user(), payload=None)
        assert "Главное меню" in env.text
        assert env.buttons[:2] == ["nav:clients", "nav:ads"] and len(env.buttons) == 7
        first = env.screen_id
        await env.press("nav:ads")
        assert env.screen_id == first, "нажатие правит то же сообщение"
        await env.press(screen.MENU_CD)
        assert "nav:clients" in env.buttons

    _run(scenario)


def test_screen_moves_below_every_answer() -> None:
    """Сообщение человека удалить нельзя: экран уходит вниз, прежний исчезает."""

    async def scenario(env: _MaxEnv) -> None:
        await env.write("/menu")
        answer = await env.write("что там?")
        assert env.screen_id > answer
        assert [m["text"] for m in env.server.messages.values() if not m["own"]] == [
            "/menu",
            "что там?",
        ]

    _run(scenario)


def test_password_left_in_chat_is_reported() -> None:
    async def scenario(env: _MaxEnv) -> None:
        await env.write("/set_password")
        await env.write("короткий")
        texts = [message["text"] for message in env.server.messages.values()]
        assert any("Удалите его, пожалуйста, сами" in text for text in texts)

    _run(scenario)


def test_stranger_with_operator_telegram_number_gets_client_menu() -> None:
    """ID в MAX случайно равен Telegram ID оператора: это всё равно чужой человек."""

    async def scenario(env: _MaxEnv) -> None:
        await env.write("/menu", user_id=_OPERATOR)
        assert "Здесь можно заказать рекламу" in env.text
        assert all(data.startswith("guest:") for data in env.buttons)
        assert env.links and not any(link.endswith("/app") for link in env.links)
        await env.press("nav:clients", user_id=_OPERATOR)
        assert "Здесь можно заказать рекламу" in env.text
        await env.write("/start c_code", user_id=_OPERATOR)
        assert "Здесь можно заказать рекламу" in env.text, "привязки в MAX нет"
        await env.press("guest:help", user_id=_OPERATOR)
        assert "Telegram" not in env.text
        sent = [params for _, path, params, _ in env.server.calls if path == "/messages"]
        assert sent[0] == {"user_id": _OPERATOR}

    _run(scenario)


def test_groups_and_bots_are_ignored() -> None:
    async def scenario(env: _MaxEnv) -> None:
        seq = env.server.add("/menu")
        message = env.server.message(seq, _user())
        message["recipient"]["chat_type"] = "chat"
        await env.event(update_type="message_created", message=message)
        bot_message = env.server.message(seq, {**_user(), "is_bot": True})
        await env.event(update_type="message_created", message=bot_message)
        await env.event(update_type="dialog_removed", chat_id=5, user=_user())
        assert env.server.calls == []

    _run(scenario)


def test_refused_edit_sends_a_new_message_and_old_record_is_not_needed() -> None:
    async def scenario(env: _MaxEnv) -> None:
        await env.write("/menu")
        del env.server.messages[env.screen_id]  # человек очистил переписку
        number = env.server.add("старое", own=True, buttons=[[{"payload": "nav:ads"}]])
        await env.press("nav:ads", number)
        newest = max(env.server.messages)
        assert newest > number and "Реклама" in env.server.messages[newest]["text"]

    _run(scenario)


def test_notice_to_operator_without_max_is_refused_quietly() -> None:
    async def scenario(env: _MaxEnv) -> None:
        await env.bot.send_message(_OPERATOR, "связь потеряна")
        assert env.server.calls[0][2] == {"user_id": _MAX_OPERATOR}
        with pytest.raises(TelegramBadRequest):
            await env.bot.send_message(777, "связь потеряна")
        await setup_bot_commands(env.bot)
        _, path, _, body = env.server.calls[-1]
        assert path == "/me/commands" and body is not None
        assert [command["name"] for command in body["commands"]] == ["menu", "help", "cancel"]

    _run(scenario)


def test_long_list_fits_thirty_rows() -> None:
    async def scenario(env: _MaxEnv) -> None:
        rows = [[InlineKeyboardButton(text=str(n), callback_data=f"brief:{n}")] for n in range(45)]
        markup = InlineKeyboardMarkup(inline_keyboard=rows)
        await env.bot.send_message(_OPERATOR, "Анкеты", reply_markup=markup)
        assert env.buttons == [f"brief:{n}" for n in range(45)]

    _run(scenario)


def test_answer_goes_to_the_account_that_wrote() -> None:
    async def scenario(env: _MaxEnv) -> None:
        env.session._operators[9100] = _OPERATOR  # второй аккаунт того же оператора
        for account in (9100, _MAX_OPERATOR):
            env.server.calls.clear()
            await env.write("/menu", user_id=account)
            sent = [p["user_id"] for m, path, p, _ in env.server.calls if (m, path) == _SEND]
            assert sent and set(sent) == {account}

    _run(scenario)


def test_failed_command_is_not_called_private_data(monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr("bot.handlers.menu.show_main_menu", broken)

    async def scenario(env: _MaxEnv) -> None:
        await env.write("/menu")
        assert env.server.texts and not any("личными данными" in t for t in env.server.texts)

    _run(scenario)


def test_start_up_subscribes_with_the_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    server, prefixes = _Server(), []
    settings = get_settings()
    monkeypatch.setattr(settings, "max_bot_token", SecretStr("token"))
    monkeypatch.setattr(settings, "operator_max_ids", {_MAX_OPERATOR: _OPERATOR})
    monkeypatch.setattr(settings, "public_base_url", "https://site.test/")
    monkeypatch.setattr(settings, "userbot_base_url", "")
    monkeypatch.setattr(settings, "kotbot_base_url", "")

    async def storage(_url: str, *, prefix: str) -> MemoryStorage:
        prefixes.append(prefix)
        return MemoryStorage()

    async def close() -> None: ...

    server.close = close  # type: ignore[attr-defined]
    monkeypatch.setattr(max_main, "build_storage", storage)
    monkeypatch.setattr(max_main, "MaxApi", lambda _token: server)
    monkeypatch.setattr(max_main, "_PORT", 0)

    async def main() -> None:
        _detach_routers()
        task = asyncio.create_task(max_main.run())
        for _ in range(200):
            if server.calls and server.calls[-1][1] == "/subscriptions":
                break
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(main())
    _detach_routers()
    assert prefixes == ["max"], "ключи Redis не должны совпасть с ботом Telegram"
    assert [call[1] for call in server.calls] == ["/me", "/me/commands", "/subscriptions"]
    assert server.calls[-1][3] == {
        "url": "https://site.test/max/webhook",
        "update_types": ["message_created", "message_callback", "bot_started"],
        "secret": webhook_secret("token"),
    }


# --- файлы ------------------------------------------------------------------------


def _updates(**message: Any) -> list[Any]:
    async def main() -> list[Any]:
        env = _MaxEnv()
        full = env.server.message(env.server.add(""), _user())
        full["body"].update(message.pop("body", {}))
        event = {"update_type": "message_created", "timestamp": _NOW_MS, "message": full | message}
        return [update.message for update in await env.session.updates(env.bot, event)]

    try:
        return asyncio.run(main())
    finally:
        _detach_routers()


_IMAGE = {"type": "image", "payload": {"photo_id": 1, "token": "t", "url": "https://cdn.test/1"}}


def test_album_becomes_separate_messages_with_one_caption() -> None:
    first, second = _updates(body={"text": "Подпись", "attachments": [_IMAGE, _IMAGE]})
    assert first.photo[0].file_id == "img|https://cdn.test/1" and first.caption == "Подпись"
    assert second.photo and second.caption is None


def test_forwarded_file_is_taken_from_the_original() -> None:
    file = {
        "type": "file",
        "payload": {"token": "t", "url": "https://cdn.test/k"},
        "filename": "ключи.xlsx",
        "size": 10,
    }
    link = {"type": "forward", "message": {"mid": "m", "seq": 1, "attachments": [file]}}
    (message,) = _updates(body={"text": None}, link=link)
    assert (message.document.file_name, message.document.file_size) == ("ключи.xlsx", 10)


def test_forward_without_own_body_is_not_lost() -> None:
    link = {"type": "forward", "message": {"mid": "m", "seq": 1, "text": "ключи"}}
    full = {"recipient": {"chat_type": "dialog"}, "timestamp": _NOW_MS, "sender": _user()}
    event = {"update_type": "message_created", "message": {**full, "body": None, "link": link}}

    async def main() -> Any:
        env = _MaxEnv()
        return (await env.session.updates(env.bot, event))[0].message

    assert asyncio.run(main()).text == "ключи"
    _detach_routers()


def test_sticker_is_a_message_without_text() -> None:
    (message,) = _updates(body={"attachments": [{"type": "sticker", "payload": {}}]})
    assert message.text is None and not message.photo


def _download(file_id: str, content: bytes, seen: list[httpx.Request]) -> bytes:
    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.startswith("/videos/"):
            return httpx.Response(200, json={"urls": {"mp4_720": "https://cdn.test/720.mp4"}})
        return httpx.Response(200, content=content)

    async def main() -> bytes:
        api = MaxApi("secret-token")
        await api.http.aclose()
        api.http = httpx.AsyncClient(transport=httpx.MockTransport(answer))
        bot = Bot("42:max", session=MaxSession(api, {}, MemoryStorage()))
        try:
            buffer = await bot.download(file_id)
            assert buffer is not None
            return buffer.read()
        finally:
            await bot.session.close()

    return asyncio.run(main())


def test_file_is_downloaded_without_the_token() -> None:
    seen: list[httpx.Request] = []
    assert _download("doc|https://cdn.test/k", b"keys", seen) == b"keys"
    assert "authorization" not in seen[0].headers and "secret-token" not in str(seen[0].url)


def test_video_address_is_asked_by_token() -> None:
    seen: list[httpx.Request] = []
    assert _download("vid|tok", b"mp4", seen) == b"mp4"
    assert [str(r.url) for r in seen] == [f"{BASE_URL}/videos/tok", "https://cdn.test/720.mp4"]
    assert "authorization" in seen[0].headers and "authorization" not in seen[1].headers


def test_webp_becomes_jpeg_and_jpeg_is_untouched() -> None:
    import io

    out = io.BytesIO()
    Image.new("RGBA", (700, 700), (10, 20, 30, 255)).save(out, format="WEBP")
    converted = _download("img|https://cdn.test/1", out.getvalue(), [])
    with Image.open(io.BytesIO(converted)) as image:
        assert (image.format, image.size) == ("JPEG", (700, 700))
    assert _download("img|https://cdn.test/1", _photo(), []) == _photo()


def test_huge_and_plain_http_files_are_refused() -> None:
    with pytest.raises(FileTooLarge):
        _download("doc|https://cdn.test/k", b"0" * (MAX_FILE_BYTES + 1), [])
    with pytest.raises(ValueError):
        _download("doc|http://10.0.0.1/k", b"", [])


# --- webhook ----------------------------------------------------------------------


def test_webhook_needs_the_secret_and_answers_before_the_work_is_done() -> None:
    async def scenario(env: _MaxEnv) -> None:
        secret = webhook_secret("token")
        app = build_app(env.bot, env.session, env.dispatcher, secret)
        event = {"update_type": "bot_started", "timestamp": _NOW_MS, "chat_id": 5, "user": _user()}
        async with TestClient(TestServer(app)) as client:
            for headers in ({}, {"X-Max-Bot-Api-Secret": "чужой".encode().hex()}):
                refused = await client.post(WEBHOOK_PATH, json=event, headers=headers)
                assert refused.status == 403
            assert env.server.calls == []
            headers = {"X-Max-Bot-Api-Secret": secret}
            assert (await client.post(WEBHOOK_PATH, json=event, headers=headers)).status == 200
            for _ in range(50):
                if env.server.messages:
                    break
                await asyncio.sleep(0.01)
            assert "Главное меню" in env.text
            # Незнакомый формат не повторяют: MAX слал бы его 8 часов и отписал бота.
            for body in ("{", "[]", '{"update_type": "message_created", "timestamp": 1}'):
                odd = await client.post(WEBHOOK_PATH, data=body, headers=headers)
                assert odd.status == 200

    _run(scenario)


def test_webhook_secret_does_not_reveal_the_token() -> None:
    secret = webhook_secret("max-token")
    assert re.fullmatch(r"[0-9a-f]{64}", secret) and secret != webhook_secret("other")


# --- с настоящим ядром ------------------------------------------------------------


@pytest.fixture
def max_core(core: Any, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    monkeypatch.setattr(real_core, "_CoreEnv", _MaxEnv)
    return core


def test_every_reachable_button_opens_a_living_screen_in_max(max_core: Any) -> None:
    real_core.test_every_reachable_button_opens_a_living_screen(max_core)


def test_client_keys_photo_and_campaign_in_max(max_core: Any) -> None:
    """Клиент, ключи, фото из MAX без размеров и созданная кампания."""

    async def scenario(env: _MaxEnv) -> None:
        photo = [_IMAGE]

        async def stream(*args: Any, **kwargs: Any) -> Any:
            yield _photo()

        env.session.stream_content = stream  # type: ignore[method-assign]
        await env.open("nav:clients", "go:addclient")
        await env.write("Мария")
        await env.write("maria@example.com")
        await env.press("cl:create")
        async with env.maker() as session:
            number = (await session.scalars(select(Client))).one().id
            brief = Brief(
                id=1, account_id=1, client_id=number, variant="individual", payload=_PAYLOAD
            )
            session.add(brief)
            await session.commit()
        await env.press(f"go:cinv:{number}")
        assert env.links == [f"https://site.test/admin.html#/clients/{number}"]
        await env.open("nav:clients", "go:clients", f"go:client:{number}", f"go:conn:{number}")
        await env.press(f"conn:keys:{number}")
        await env.write(real_core._KEYS[0])
        await env.write(real_core._KEYS[1])
        assert "подключён" in env.text
        await env.press(f"go:newad:{number}")
        await _launch(env, photo)
        async with env.maker() as session:
            assert (await session.scalars(select(Campaign))).one().status == "prepared"

    max_core(scenario, seed=False)


async def _launch(env: _MaxEnv, photo: list[dict[str, Any]]) -> None:
    """Пройти мастер запуска, нажимая первую подходящую кнопку каждого шага."""
    sent = False
    for _ in range(12):
        if "создана" in env.text:
            return
        state = (await env.state())[0] or ""
        if state.endswith("waiting_media") and not sent:
            sent = True
            await env.write(None, attachments=photo)
        elif state.endswith("waiting_description"):
            await env.write("Заголовок\nТекст объявления")
        else:
            forward = [b for b in env.buttons if not b.startswith(("nav:", "howto:", "edit:"))]
            await env.press(forward[0])
    raise AssertionError((env.text, env.buttons))
