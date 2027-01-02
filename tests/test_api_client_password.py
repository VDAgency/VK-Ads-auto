"""Пароль оператора в `bot/api_client` (respx-моки): `POST /operator/password`.

Внутренний маршрут ядра, снаружи закрыт. 422 с уже человекочитаемой причиной ядра
должен дойти до оператора как есть, а не как машинный код.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest
import respx
from bot import api_client
from bot.api_client import CoreUnavailable, WeakPassword
from pydantic import SecretStr

_CORE = "http://api:8000"
_SECRET = "test-secret-key"


def _configure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "bot.api_client.get_settings",
        lambda: SimpleNamespace(core_base_url=_CORE, secret_key=SecretStr(_SECRET)),
    )


def test_set_operator_password_success(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure(monkeypatch)

    async def scenario() -> None:
        with respx.mock() as router:
            router.post(f"{_CORE}/api/v1/operator/password").mock(
                return_value=httpx.Response(200, json={"ok": True})
            )
            await api_client.set_operator_password(555, "a-strong-password")

    asyncio.run(scenario())


def test_set_operator_password_sends_password_in_body_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure(monkeypatch)

    async def scenario() -> None:
        with respx.mock() as router:
            route = router.post(f"{_CORE}/api/v1/operator/password").mock(
                return_value=httpx.Response(200, json={"ok": True})
            )
            await api_client.set_operator_password(555, "a-strong-password")
        assert route.calls.last.request.content == (
            b'{"operator_telegram_id":555,"password":"a-strong-password"}'
        )

    asyncio.run(scenario())


def test_set_operator_password_422_carries_the_core_human_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure(monkeypatch)

    async def scenario() -> None:
        with respx.mock() as router:
            reason = "Пароль короче десяти символов — так его слишком просто подобрать"
            router.post(f"{_CORE}/api/v1/operator/password").mock(
                return_value=httpx.Response(422, json={"detail": reason})
            )
            with pytest.raises(WeakPassword) as exc_info:
                await api_client.set_operator_password(555, "short")
        assert exc_info.value.reason == (
            "Пароль короче десяти символов — так его слишком просто подобрать"
        )

    asyncio.run(scenario())


def test_set_operator_password_422_without_json_body_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure(monkeypatch)

    async def scenario() -> None:
        with respx.mock() as router:
            router.post(f"{_CORE}/api/v1/operator/password").mock(
                return_value=httpx.Response(422, content=b"not json")
            )
            with pytest.raises(WeakPassword) as exc_info:
                await api_client.set_operator_password(555, "short")
        assert "10" in exc_info.value.reason

    asyncio.run(scenario())


def test_set_operator_password_500_maps_to_core_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure(monkeypatch)

    async def scenario() -> None:
        with respx.mock() as router:
            router.post(f"{_CORE}/api/v1/operator/password").mock(return_value=httpx.Response(500))
            with pytest.raises(CoreUnavailable):
                await api_client.set_operator_password(555, "a-strong-password")

    asyncio.run(scenario())


def test_set_operator_password_403_maps_to_core_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ядро не признало оператора — со стороны бота это тоже «сервис не сработал»,

    не забота вызывающего хендлера различать причину.
    """
    _configure(monkeypatch)

    async def scenario() -> None:
        with respx.mock() as router:
            router.post(f"{_CORE}/api/v1/operator/password").mock(return_value=httpx.Response(403))
            with pytest.raises(CoreUnavailable):
                await api_client.set_operator_password(555, "a-strong-password")

    asyncio.run(scenario())


def test_set_operator_password_transport_error_maps_to_core_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure(monkeypatch)

    async def scenario() -> None:
        with respx.mock() as router:
            router.post(f"{_CORE}/api/v1/operator/password").mock(
                side_effect=httpx.ConnectError("boom")
            )
            with pytest.raises(CoreUnavailable):
                await api_client.set_operator_password(555, "a-strong-password")

    asyncio.run(scenario())
