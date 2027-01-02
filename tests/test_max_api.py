"""Клиент API MAX и уведомления оператору в MAX."""

from __future__ import annotations

import asyncio
import json
import logging
import ssl
from collections.abc import Awaitable, Callable, Iterator
from typing import Any

import httpx
import pytest
import respx
from config.settings import Settings
from integrations import max_api
from integrations.max_api import BASE_URL, MaxApi, MaxApiError
from pydantic import SecretStr
from services import notifier
from services.notifier import NotifyButton
from services.notifier_max import build_max_sender, register_max_notifier

_TOKEN = "max-token-never-in-logs"


@pytest.fixture(autouse=True)
def _quick(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(max_api, "_PAUSE", 0)
    yield
    notifier.reset_operator_notifier()


def _call(action: Callable[[MaxApi], Awaitable[Any]]) -> Any:
    async def main() -> Any:
        api = MaxApi(_TOKEN)
        try:
            return await action(api)
        finally:
            await api.close()

    return asyncio.run(main())


@respx.mock
def test_token_goes_in_header_only() -> None:
    route = respx.get(f"{BASE_URL}/me").respond(json={"user_id": 7})
    assert _call(lambda api: api.call("GET", "/me")) == {"user_id": 7}
    request = route.calls[0].request
    assert request.headers["Authorization"] == _TOKEN
    assert _TOKEN not in str(request.url)


@pytest.mark.parametrize(
    ("response", "status"),
    [
        (httpx.Response(200, json={"success": False, "code": "not.found"}), 200),
        (httpx.Response(401, json={"code": "verify.token", "message": "Invalid token"}), 401),
        (httpx.Response(502, text="<html>"), 502),
        (httpx.ConnectError("boom"), 0),
    ],
)
@respx.mock
def test_every_kind_of_refusal_is_an_error(response: Any, status: int) -> None:
    respx.put(f"{BASE_URL}/messages").mock(side_effect=[response])
    with pytest.raises(MaxApiError) as caught:
        _call(lambda api: api.call("PUT", "/messages", json={}))
    assert caught.value.status == status
    assert _TOKEN not in str(caught.value)


@respx.mock
def test_rate_limit_is_waited_out() -> None:
    route = respx.post(f"{BASE_URL}/messages").mock(
        side_effect=[httpx.Response(429), httpx.Response(200, json={"message": {}})]
    )
    assert _call(lambda api: api.call("POST", "/messages", json={})) == {"message": {}}
    assert route.call_count == 2


def test_certificates_include_the_ministry_root_and_usual_ones() -> None:
    names = [str(ca["subject"]) for ca in max_api.ssl_context().get_ca_certs()]
    assert any("Russian Trusted Root CA" in name for name in names)
    assert len(names) > 50
    context = max_api.ssl_context()
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname


@respx.mock
def test_notice_reaches_every_operator_with_buttons(caplog: pytest.LogCaptureFixture) -> None:
    route = respx.post(f"{BASE_URL}/messages").mock(
        side_effect=[httpx.Response(403, json={"message": "blocked"}), httpx.Response(200, json={})]
    )
    with caplog.at_level(logging.DEBUG, logger="services"):
        send = build_max_sender(_TOKEN, [9002, 9001])
        _call(lambda _api: send("Пришла анкета", [NotifyButton("📄", "brief", 3)]))
    assert [call.request.url.params["user_id"] for call in route.calls] == ["9001", "9002"]
    body = json.loads(route.calls[1].request.content)
    assert body["text"] == "Пришла анкета"
    button = body["attachments"][0]["payload"]["buttons"][0][0]
    assert button == {"type": "callback", "text": "📄", "payload": "go:brief:3"}
    assert _TOKEN not in caplog.text and "9001" not in caplog.text


def _settings(token: str, operators: str) -> Settings:
    return Settings(
        _env_file=None,
        max_bot_token=SecretStr(token),
        operator_max_ids=operators,
        operator_telegram_ids="555",
    )


@respx.mock
def test_notice_goes_to_both_messengers_even_if_one_fails() -> None:
    route = respx.post(f"{BASE_URL}/messages").respond(json={})
    seen: list[str] = []

    async def telegram(text: str, buttons: Any = ()) -> None:
        seen.append(text)
        raise RuntimeError("telegram is down")

    notifier.register_operator_notifier(telegram)
    register_max_notifier(_settings(_TOKEN, "9001:555"))
    asyncio.run(notifier.notify_operator("Кампания создана"))
    assert seen == ["Кампания создана"] and route.call_count == 1


@pytest.mark.parametrize(("token", "operators"), [("", "9001:555"), (_TOKEN, "")])
def test_max_is_off_until_configured(token: str, operators: str) -> None:
    register_max_notifier(_settings(token, operators))
    assert notifier._sender is None


def test_operator_pairs_are_parsed() -> None:
    assert _settings("", "9001:555, 9002:777").operator_max_ids == {9001: 555, 9002: 777}
    # Опечатка не должна остановить ядро и бота в Telegram: настройки у них общие.
    assert _settings("", "9001, 9002:777").operator_max_ids == {9002: 777}


@respx.mock
def test_former_operator_gets_no_notices() -> None:
    route = respx.post(f"{BASE_URL}/messages").respond(json={})
    register_max_notifier(_settings(_TOKEN, "9001:555,9002:777"))
    asyncio.run(notifier.notify_operator("Анкета от клиента"))
    assert [call.request.url.params["user_id"] for call in route.calls] == ["9001"]
