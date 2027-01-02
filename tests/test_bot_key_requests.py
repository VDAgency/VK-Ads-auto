"""Бот: запрос ключей у kotbot — экраны, удаление секретов, ошибки."""

from __future__ import annotations

import asyncio
import io
import json
import logging
from dataclasses import asdict
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from aiogram.exceptions import TelegramBadRequest
from bot import key_requests_client
from bot.access import OperatorOnly
from bot.api_client import CoreUnavailable
from bot.handlers import key_requests as handler
from bot.key_requests_client import ChatItem, KeyRequestItem, KeyRequestRefused
from bot.main import routers
from bot.states import KeyRequestFlow

SECRET = "S3cretFake" * 5


def _item(status: str = "draft", channel: str = "manual", **extra: Any) -> KeyRequestItem:
    values: dict[str, Any] = {
        "id": 3,
        "client_id": 5,
        "brief_id": 7,
        "client_name": "Иван <b>",
        "cabinet_ref": "aaa1@agency_client",
        "message_text": "Просим ключи",
        "found_external_id": None,
        "found_title": None,
        "last_error": None,
    }
    return KeyRequestItem(status=status, channel=channel, **(values | extra))


class _State:
    def __init__(self, **data: Any) -> None:
        self.state: Any = "set"
        self.data = data

    async def set_state(self, state: Any) -> None:
        self.state = state

    async def update_data(self, **kwargs: Any) -> None:
        self.data.update(kwargs)

    async def get_data(self) -> dict[str, Any]:
        return self.data

    async def clear(self) -> None:
        self.state, self.data = None, {}


class _Message:
    def __init__(self, text: str | None = None, document: Any = None, locked: bool = False) -> None:
        self.text, self.caption, self.document = text, None, document
        self.locked = locked
        self.deleted = False
        self.answers: list[str] = []
        self.buttons: list[str] = []

    async def answer(self, text: str, **kwargs: Any) -> None:
        self.answers.append(text)
        markup = kwargs.get("reply_markup")
        if markup is not None:
            self.buttons = [b.callback_data for row in markup.inline_keyboard for b in row]

    async def delete(self) -> None:
        if self.locked:
            raise TelegramBadRequest(method=None, message="can't delete")  # type: ignore[arg-type]
        self.deleted = True


class _Bot:
    async def download(self, file_id: str) -> io.BytesIO:
        return io.BytesIO(b"file-bytes")


def _callback(data: str, message: _Message) -> Any:
    async def answer(*_: Any, **__: Any) -> None:
        return None

    return SimpleNamespace(data=data, message=message, answer=answer)


@pytest.fixture(autouse=True)
def _types(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(handler, "Message", _Message)


def _answer(monkeypatch: pytest.MonkeyPatch, name: str, result: Any) -> list[Any]:
    calls: list[Any] = []

    async def fake(*args: Any, **kwargs: Any) -> Any:
        calls.append((args, kwargs))
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(key_requests_client, name, fake)
    return calls


def test_draft_offers_sending_only_when_chat_is_connected() -> None:
    manual, chat = _Message(), _Message()
    asyncio.run(handler._show_request(manual, _item()))  # type: ignore[arg-type]
    asyncio.run(handler._show_request(chat, _item(channel="vk_chat")))  # type: ignore[arg-type]
    assert "keys:send:3" not in manual.buttons and "keys:sent:3" in manual.buttons
    assert "keys:send:3" in chat.buttons
    assert "Просим ключи" in manual.answers[0]
    assert "Иван &lt;b&gt;" in manual.answers[0]


def test_done_leads_to_the_brief() -> None:
    message = _Message()
    asyncio.run(handler._show_request(message, _item("done", found_title="Каб")))  # type: ignore[arg-type]
    assert message.buttons == ["brief:7", "go:conn:5"]


def test_review_shows_found_cabinet() -> None:
    message = _Message()
    item = _item("review", found_title="Чужой", found_external_id="999")
    asyncio.run(handler._show_request(message, item))  # type: ignore[arg-type]
    assert "Чужой" in message.answers[0] and "999" in message.answers[0]
    assert {"keys:confirm:3:999", "keys:reject:3"} <= set(message.buttons)


def test_confirmation_names_the_cabinet_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[httpx.Request] = []
    item = {**asdict(_item("done", found_title="Чужой"))}

    def reply(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json=item)

    real = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **_: real(transport=httpx.MockTransport(reply))
    )
    asyncio.run(handler.act(_callback("keys:confirm:3:999", _Message())))
    assert sent[0].url.path.endswith("/key-requests/3/confirm")
    assert json.loads(sent[0].content) == {"external_id": "999"}


def test_wrong_cabinet_number_can_be_sent_again(monkeypatch: pytest.MonkeyPatch) -> None:
    _answer(monkeypatch, "create", KeyRequestRefused("не похоже"))
    state, message = _State(brief_id=7), _Message("ерунда")
    asyncio.run(handler.got_cabinet(message, state))
    assert state.state == "set"
    assert "не похоже" in message.answers[0]


@pytest.mark.parametrize("as_file", [True, False])
def test_keys_message_is_deleted_and_not_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, as_file: bool
) -> None:
    calls = _answer(monkeypatch, "submit", _item("done"))
    document = SimpleNamespace(file_id="f", file_name="k.docx", file_size=10) if as_file else None
    message, state = _Message(None if as_file else SECRET, document), _State(request_id=3)
    with caplog.at_level(logging.DEBUG):
        asyncio.run(handler.got_keys(message, state, _Bot()))
    assert message.deleted and state.state is None
    assert SECRET not in caplog.text + "".join(message.answers)
    ((args, kwargs),) = calls
    assert args == (3,)
    assert kwargs["data"] == (b"file-bytes" if as_file else None)


def test_undeleted_secret_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    _answer(monkeypatch, "submit", _item("done"))
    message = _Message(SECRET, locked=True)
    asyncio.run(handler.got_keys(message, _State(request_id=3), _Bot()))
    assert "Удалите его" in message.answers[0]


def test_bad_keys_leave_the_step_open(monkeypatch: pytest.MonkeyPatch) -> None:
    _answer(monkeypatch, "submit", KeyRequestRefused("VK не принял"))
    message, state = _Message(SECRET), _State(request_id=3)
    asyncio.run(handler.got_keys(message, state, _Bot()))
    assert state.state == "set" and message.deleted


def test_photo_and_huge_file_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _answer(monkeypatch, "submit", _item("done"))
    huge = SimpleNamespace(file_id="f", file_name="k.docx", file_size=10**8)
    for message in (_Message(), _Message(document=huge)):
        asyncio.run(handler.got_keys(message, _State(request_id=3), _Bot()))
        assert message.answers
    assert calls == []


def test_chat_token_is_deleted_and_chats_offered(monkeypatch: pytest.MonkeyPatch) -> None:
    _answer(monkeypatch, "connect_chat", [(2000000007, "kotbot")])
    message = _Message("community-token")
    asyncio.run(handler.got_chat_token(message, _State()))
    assert message.deleted
    assert message.buttons == ["keys:peer:2000000007"]


def test_list_shows_requests_and_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    _answer(monkeypatch, "list_requests", ([_item("sent")], ChatItem("С", 7, "kotbot", None)))
    message = _Message()
    asyncio.run(handler.keys_command(message, _State()))
    assert "ждём ответ" in message.answers[0] and "kotbot" in message.answers[0]
    assert message.buttons == ["keys:open:3", "keys:chat", "keys:chatoff"]


def test_card_button_starts_the_flow() -> None:
    state, message = _State(), _Message()
    asyncio.run(handler.start_request(_callback("keys:new:7", message), state))
    assert state.state == KeyRequestFlow.entering_cabinet and state.data == {"brief_id": 7}


def test_action_reports_unavailable_core(monkeypatch: pytest.MonkeyPatch) -> None:
    _answer(monkeypatch, "act", CoreUnavailable("x"))
    message = _Message()
    asyncio.run(handler.act(_callback("keys:send:3", message)))
    assert "недоступен" in message.answers[0]


def test_router_is_private_and_does_not_shadow_commands() -> None:
    for observer in (handler.router.message, handler.router.callback_query):
        assert any(isinstance(f.callback, OperatorOnly) for f in observer._handler.filters or [])
    names = [router.name for router in routers()]
    for name in ("ad_accounts", "pending", "senler", "surfaces"):
        assert names.index(name) < names.index("key_requests") < names.index("guest")


@pytest.mark.parametrize(
    ("status", "detail", "expected"),
    [
        (422, "bad_keys", KeyRequestRefused),
        (503, "vk_unavailable", KeyRequestRefused),
        (422, [{"loc": "x"}], KeyRequestRefused),
        (500, "Internal", CoreUnavailable),
    ],
)
def test_client_maps_core_refusals(
    monkeypatch: pytest.MonkeyPatch, status: int, detail: Any, expected: type[Exception]
) -> None:
    transport = httpx.MockTransport(lambda _: httpx.Response(status, json={"detail": detail}))
    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **_: real(transport=transport))
    with pytest.raises(expected):
        asyncio.run(key_requests_client.submit(3, text="x"))
