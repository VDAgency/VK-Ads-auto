"""Контракт У4 целиком: клиент ядра → приложение kotbot → поддельные сервисы."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient
from integrations.kotbot_http import (
    KotbotAdapter,
    KotbotAdvertiser,
    KotbotAutoDisabled,
    KotbotChatDocument,
    KotbotChatMessage,
    KotbotConfirmCabinet,
    KotbotDocumentUnavailable,
    KotbotFlowFailed,
    KotbotNotStarted,
    KotbotRateLimited,
    KotbotReauthRequired,
    KotbotRequestError,
)
from kotbot.adsvk_flow import FlowError
from kotbot.advertisers import Advertiser, ConfirmCabinet
from kotbot.api.auto import AutoServices
from kotbot.config import KotbotSettings
from kotbot.main import create_app
from kotbot.service import ReauthRequired
from kotbot.store import NotConfiguredError
from kotbot.vkchat import Document, Message, RequestRefused

TAX_ID = "000000000000"


class FakeServices:
    """Оба сервиса сразу: отдаёт заготовки или бросает `error`."""

    def __init__(self) -> None:
        self.error: Exception | None = None
        self.calls: list[tuple[Any, ...]] = []
        self.found: Advertiser | None = Advertiser("#a1@agency_client", "Клиент1")

    def _call(self, *args: Any) -> None:
        self.calls.append(args)
        if self.error is not None:
            raise self.error

    async def create(
        self,
        name: str,
        tax_id: str,
        cabinet_name: str,
        confirm_ref: str | None = None,
        reject_refs: Sequence[str] = (),
    ) -> Advertiser:
        self._call("create", name, tax_id, cabinet_name, confirm_ref, list(reject_refs))
        return Advertiser("#a1@agency_client", cabinet_name)

    async def find(self, cabinet_name: str) -> Advertiser | None:
        self._call("find", cabinet_name)
        return self.found

    async def send(self, peer_id: int, text: str) -> int:
        self._call("send", peer_id, text)
        return 7

    async def read(self, peer_id: int, after_cmid: int = 0) -> list[Message]:
        self._call("read", peer_id, after_cmid)
        return [Message(8, False, "файл", 7, (Document("1_2", "api.json", "https://x"),), None)]

    async def document(self, document_id: str) -> bytes:
        self._call("document", document_id)
        return b"\x00data"

    async def authorized(self) -> bool:
        self._call("authorized")
        return False


def _app(services: FakeServices | None) -> FastAPI:
    app = create_app()
    if services is not None:
        app.state.auto = AutoServices(cast(Any, services), cast(Any, services))
    return app


def _run(services: FakeServices | None, action: Callable[[KotbotAdapter], Awaitable[Any]]) -> Any:
    """Вызвать клиент ядра против приложения в памяти."""

    async def scenario() -> Any:
        transport = httpx.ASGITransport(app=_app(services))
        async with httpx.AsyncClient(transport=transport) as client:
            return await action(KotbotAdapter("http://kotbot:8002", client=client))

    return asyncio.run(scenario())


ACTIONS: dict[str, Callable[[KotbotAdapter], Awaitable[Any]]] = {
    "create": lambda api: api.create_advertiser("Тестов Тест", TAX_ID, "Клиент1"),
    "find": lambda api: api.find_advertiser("Клиент1"),
    "send": lambda api: api.send_chat_message(-5, "Привет"),
    "read": lambda api: api.read_chat_messages(-5, 7),
    "document": lambda api: api.download_chat_document("1_2"),
    "health": lambda api: api.chat_health(),
}


@pytest.mark.parametrize(
    ("action", "result", "call"),
    [
        (
            "create",
            KotbotAdvertiser("#a1@agency_client", "Клиент1"),
            ("create", "Тестов Тест", TAX_ID, "Клиент1", None, []),
        ),
        ("find", KotbotAdvertiser("#a1@agency_client", "Клиент1"), ("find", "Клиент1")),
        ("send", 7, ("send", -5, "Привет")),
        (
            "read",
            [KotbotChatMessage(8, False, "файл", 7, (KotbotChatDocument("1_2", "api.json"),))],
            ("read", -5, 7),
        ),
        ("document", b"\x00data", ("document", "1_2")),
        ("health", False, ("authorized",)),
    ],
)
def test_contract_round_trip(action: str, result: object, call: tuple[Any, ...]) -> None:
    services = FakeServices()
    assert _run(services, ACTIONS[action]) == result
    assert services.calls == [call]


@pytest.mark.parametrize("action", ACTIONS)
def test_everything_is_off_without_the_flag(action: str) -> None:
    with pytest.raises(KotbotAutoDisabled):
        _run(None, ACTIONS[action])


def test_flag_defaults_to_off(monkeypatch: pytest.MonkeyPatch) -> None:
    # Compose передаёт незаданные переменные пустыми строками.
    monkeypatch.setenv("KOTBOT_AUTO_ENABLED", "")
    monkeypatch.setenv("KOTBOT_VK_PEER_ID", "")
    settings = KotbotSettings()
    assert settings.auto_enabled is False
    assert settings.vk_peer_id is None


@pytest.mark.parametrize("action", ACTIONS)
def test_lost_session_is_never_a_success(action: str) -> None:
    services = FakeServices()
    services.error = ReauthRequired("reauth_required")
    with pytest.raises(KotbotReauthRequired):
        _run(services, ACTIONS[action])


def test_operator_choice_round_trip() -> None:
    services = FakeServices()
    services.error = ConfirmCabinet((Advertiser("#a2@agency_client", "Кабинет #0101/2"),))
    with pytest.raises(KotbotConfirmCabinet) as error:
        _run(services, ACTIONS["create"])
    assert error.value.candidates == (KotbotAdvertiser("#a2@agency_client", "Кабинет #0101/2"),)

    services.error = None
    _run(
        services,
        lambda api: api.create_advertiser(
            "Тестов Тест",
            TAX_ID,
            "Клиент1",
            confirm_ref="a2@agency_client",
            reject_refs=["#vkads_1@vk@2"],
        ),
    )
    assert services.calls[-1][-2:] == ("a2@agency_client", ["#vkads_1@vk@2"])


@pytest.mark.parametrize("ref", ["", "#", " ", "Кабинет обновляется", "#123"])
def test_malformed_ref_is_refused(ref: str) -> None:
    services = FakeServices()
    for refs in ({"confirm_ref": ref}, {"reject_refs": [ref]}):
        response = TestClient(_app(services)).post(
            "/advertisers",
            json={"name": "Тестов Тест", "tax_id": TAX_ID, "cabinet_name": "Клиент1", **refs},
        )
        assert response.status_code == 422
    assert services.calls == []


def test_failed_step_reaches_the_core() -> None:
    services = FakeServices()
    services.error = FlowError("rename_cabinet")
    with pytest.raises(KotbotFlowFailed) as error:
        _run(services, ACTIONS["create"])
    assert error.value.step == "rename_cabinet"


@pytest.mark.parametrize(
    ("action", "error", "expected"),
    [
        ("send", RequestRefused(403, "peer_not_allowed"), KotbotNotStarted),
        ("send", RequestRefused(429, "rate_limited", retry_after=41), KotbotRateLimited),
        ("document", RequestRefused(413, "document_too_large"), KotbotDocumentUnavailable),
        ("document", RequestRefused(404, "document_not_found"), KotbotDocumentUnavailable),
        ("create", NotConfiguredError("x"), KotbotNotStarted),
    ],
)
def test_refusals_are_typed(action: str, error: Exception, expected: type[Exception]) -> None:
    services = FakeServices()
    services.error = error
    with pytest.raises(expected) as caught:
        _run(services, ACTIONS[action])
    assert type(caught.value) is expected
    if isinstance(caught.value, KotbotRateLimited):
        assert caught.value.retry_after == 41


def test_missing_cabinet_is_none_but_unknown_route_is_an_error() -> None:
    services = FakeServices()
    services.found = None
    assert _run(services, ACTIONS["find"]) is None

    async def old_service() -> None:
        transport = httpx.ASGITransport(app=FastAPI())
        async with httpx.AsyncClient(transport=transport) as client:
            await KotbotAdapter("http://kotbot:8002", client=client).find_advertiser("Клиент1")

    with pytest.raises(KotbotRequestError):
        asyncio.run(old_service())


@pytest.mark.parametrize("cabinet", ["с пробелом", "знак-минус", ""])
def test_bad_cabinet_name_is_refused_without_echoing_tax_id(cabinet: str) -> None:
    services = FakeServices()
    with pytest.raises(KotbotRequestError) as error:
        _run(services, lambda api: api.create_advertiser("Тестов Тест", TAX_ID, cabinet))
    assert TAX_ID not in str(error.value)
    assert services.calls == []


@pytest.mark.parametrize("enabled", [True, False])
def test_services_exist_only_with_the_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, enabled: bool
) -> None:
    settings = KotbotSettings(
        secret_key=Fernet.generate_key().decode(), secrets_dir=str(tmp_path), auto_enabled=enabled
    )
    monkeypatch.setattr("kotbot.main.get_settings", lambda: settings)
    with TestClient(create_app()) as client:
        # Сессии нет: включённый сервис честно просит вход, ничего не запуская.
        assert client.get("/advertisers", params={"name": "a1"}).status_code == (
            409 if enabled else 503
        )
