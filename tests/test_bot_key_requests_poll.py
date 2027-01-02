"""Бот: фоновый опрос ответов kotbot и запросы без анкеты."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from bot import api_client, key_requests_client, key_requests_poll, main
from bot.api_client import CoreUnavailable
from bot.handlers import key_requests as handler


def _transport(monkeypatch: pytest.MonkeyPatch, respond: Any) -> list[str]:
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(f"{request.method} {request.url.path}")
        return httpx.Response(200, json=respond)

    real = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: real(transport=httpx.MockTransport(handle), **kwargs),
    )
    return seen


def _payload(**extra: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "id": 3,
        "client_id": 5,
        "brief_id": None,
        "client_name": "Иван",
        "cabinet_ref": None,
        "status": "sent",
        "channel": "vk_personal",
        "message_text": "",
    }
    return values | extra


@pytest.mark.parametrize("status", ["creating", "create_failed", "draft", "sent", "review", "done"])
def test_request_without_a_brief_is_shown(monkeypatch: pytest.MonkeyPatch, status: str) -> None:
    _transport(monkeypatch, {"items": [_payload(status=status)], "chat": None})
    (item,), chat = asyncio.run(key_requests_client.list_requests())
    assert (item.brief_id, item.cabinet_ref) == (None, None)
    buttons = [
        button.callback_data or ""
        for markup in (handler._request_keyboard(item), handler._list_keyboard([item], chat))
        for row in markup.inline_keyboard
        for button in row
    ]
    shown = "".join([handler._render_request(item), handler._render_list([item], chat), *buttons])
    assert "None" not in shown.replace("keys:confirm:3:None", "")
    assert not any(data.startswith("brief:") for data in buttons)
    assert "go:conn:5" in buttons


def test_poll_calls_the_core(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _transport(monkeypatch, {"error": "busy"})
    assert asyncio.run(key_requests_client.poll()) == "busy"
    assert seen == ["POST /api/v1/key-requests/poll"]


def test_loop_survives_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    outcomes: list[Any] = [CoreUnavailable("x"), ValueError("x"), None]
    pauses: list[float] = []

    async def poll() -> None:
        outcome = outcomes.pop(0)
        if outcome is not None:
            raise outcome

    async def sleep(seconds: float) -> None:
        pauses.append(seconds)
        if not outcomes:
            raise asyncio.CancelledError

    monkeypatch.setattr(key_requests_client, "poll", poll)
    monkeypatch.setattr(key_requests_poll, "asyncio", SimpleNamespace(sleep=sleep))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(key_requests_poll.poll_forever())
    assert pauses == [120.0] * 3


@pytest.mark.parametrize("enabled", [False, True])
def test_poll_starts_only_with_the_flag(monkeypatch: pytest.MonkeyPatch, enabled: bool) -> None:
    started: list[bool] = []

    async def poll_forever() -> None:
        started.append(True)

    async def nothing(*args: Any, **kwargs: Any) -> None:
        await asyncio.sleep(0)

    settings = SimpleNamespace(
        bot_token=SimpleNamespace(get_secret_value=lambda: "1:fake"),
        redis_url="",
        kotbot_auto_enabled=enabled,
    )
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(main, "Bot", lambda token: None)
    monkeypatch.setattr(main, "setup_bot_commands", nothing)
    monkeypatch.setattr(main, "build_storage", nothing)
    monkeypatch.setattr(
        main, "build_dispatcher", lambda storage: SimpleNamespace(start_polling=nothing)
    )
    monkeypatch.setattr(api_client, "userbot_configured", lambda: False)
    monkeypatch.setattr(api_client, "kotbot_configured", lambda: False)
    monkeypatch.setattr(key_requests_poll, "poll_forever", poll_forever)
    asyncio.run(main.run())
    assert started == [True] * enabled
