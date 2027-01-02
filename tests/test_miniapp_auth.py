"""Вход в мини-приложение: подпись Telegram, роли, cookie (ЕК-3, AC13)."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import time
from datetime import UTC, datetime
from urllib.parse import urlencode

import pytest
from aiogram.utils.web_app import check_webapp_signature
from config.settings import get_settings
from db.models import Client, Operator
from httpx import AsyncClient, Response
from pydantic import SecretStr
from services.client_access import CLOSED_MESSAGE
from services.miniapp_auth import InitDataError, verify_init_data

from tests._clients_db import Maker, with_api

_BOT_TOKEN = "42:fake-token"
_NOW = 1_800_000_000


@pytest.fixture(autouse=True)
def _bot_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "bot_token", SecretStr(_BOT_TOKEN))


def _sign(fields: dict[str, str], token: str = _BOT_TOKEN) -> str:
    check = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    digest = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode({**fields, "hash": digest})


def _init(user_id: object = 777, auth_date: int | None = None, token: str = _BOT_TOKEN) -> str:
    fields = {
        "auth_date": str(int(time.time()) if auth_date is None else auth_date),
        "query_id": "AAA",
        "signature": "third-party-signature",
        "start_param": "app",
        "user": json.dumps({"id": user_id, "first_name": "Тест & Ко"}, ensure_ascii=False),
    }
    return _sign(fields, token)


def _code(init_data: str, token: str = _BOT_TOKEN) -> str:
    with pytest.raises(InitDataError) as caught:
        verify_init_data(init_data, token, now=_NOW)
    assert caught.value.__cause__ is None
    return caught.value.code


def test_valid_data_agrees_with_aiogram() -> None:
    init_data = _init(auth_date=_NOW)
    assert check_webapp_signature(_BOT_TOKEN, init_data)
    assert verify_init_data(init_data, _BOT_TOKEN, now=_NOW).user_id == 777


def test_forged_data_is_rejected() -> None:
    good = _init(auth_date=_NOW)
    assert _code(_init(auth_date=_NOW, token="43:other")) == "init_data_invalid"
    assert _code(good.replace("777", "778")) == "init_data_invalid"
    assert _code(good.replace(str(_NOW), str(_NOW + 1))) == "init_data_invalid"
    assert _code(good + "&extra=1") == "init_data_invalid"
    assert _code(good + "&user=%7B%22id%22%3A1%7D") == "init_data_invalid"
    assert _code(good.split("&hash=")[0]) == "init_data_invalid"
    assert _code(good.split("&hash=")[0] + "&hash=%D1%8F") == "init_data_invalid"
    for garbage in ("", "garbage", "&&&", "hash=", "a=1&hash=%FF"):
        assert _code(garbage) == "init_data_invalid"


def test_empty_bot_token_never_validates() -> None:
    assert _code(_init(auth_date=_NOW, token=""), token="") == "init_data_invalid"


def test_age_limits() -> None:
    assert verify_init_data(_init(auth_date=_NOW - 3600), _BOT_TOKEN, now=_NOW)
    assert verify_init_data(_init(auth_date=_NOW + 60), _BOT_TOKEN, now=_NOW)
    assert _code(_init(auth_date=_NOW - 3601)) == "init_data_expired"
    assert _code(_init(auth_date=_NOW + 61)) == "init_data_invalid"


def test_signed_data_without_a_proper_user_is_rejected() -> None:
    date = str(_NOW)
    assert _code(_sign({"auth_date": date})) == "init_data_invalid"
    assert _code(_sign({"user": '{"id": 777}'})) == "init_data_invalid"
    assert _code(_sign({"auth_date": "soon", "user": '{"id": 777}'})) == "init_data_invalid"
    for user in ("[]", "null", "not json", "{}", '"text"'):
        assert _code(_sign({"auth_date": date, "user": user})) == "init_data_invalid"
    for user_id in (True, "777", 0, -5, None, 1.5):
        assert _code(_init(user_id, auth_date=_NOW)) == "init_data_invalid"


# --- маршрут ------------------------------------------------------------------


async def _auth(http: AsyncClient, init_data: str) -> Response:
    return await http.post("/api/v1/miniapp/auth", json={"init_data": init_data})


def _cookies(resp: Response) -> dict[str, str]:
    """Имя cookie → `set` или `clear`."""
    result = {}
    for header in resp.headers.get_list("set-cookie"):
        name, value = header.split(";")[0].split("=", 1)
        result[name] = "clear" if value in ("", '""') else "set"
        if result[name] == "set":
            assert "HttpOnly" in header
            assert "samesite=lax" in header.lower()
    return result


async def _add_client(maker: Maker, **fields: object) -> int:
    async with maker() as session:
        client = Client(**{"account_id": 1, "full_name": "Тест", "telegram_user_id": 777, **fields})
        session.add(client)
        await session.commit()
        return client.id


def test_roles_set_own_cookie_and_clear_the_other() -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        guest = await _auth(http, _init())
        assert guest.json() == {"role": "guest"}
        assert _cookies(guest) == {"admin_session": "clear", "cabinet_session": "clear"}

        client_id = await _add_client(maker)
        client = await _auth(http, _init())
        assert client.json() == {"role": "client"}
        assert _cookies(client) == {"admin_session": "clear", "cabinet_session": "set"}
        assert (await http.get("/api/v1/cabinet")).json()["client_id"] == client_id

        operator = await _auth(http, _init(555))
        assert operator.json() == {"role": "operator"}
        assert _cookies(operator) == {"admin_session": "set", "cabinet_session": "clear"}
        assert (await http.get("/api/v1/admin/me")).status_code == 200
        assert (await http.get("/api/v1/cabinet")).status_code == 401

    asyncio.run(with_api(scenario))


def test_former_operator_is_a_guest(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario(http: AsyncClient, _maker: Maker) -> None:
        init_data = _init(555)
        assert (await _auth(http, init_data)).json() == {"role": "operator"}
        monkeypatch.setattr(get_settings(), "operator_telegram_ids", frozenset())
        assert (await http.get("/api/v1/admin/me")).status_code == 401
        former = await _auth(http, init_data)
        assert former.json() == {"role": "guest"}
        assert _cookies(former)["admin_session"] == "clear"

    asyncio.run(with_api(scenario))


def test_archived_client_sees_closed_message() -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _add_client(maker, archived_at=datetime.now(UTC))
        resp = await _auth(http, _init())
        assert (resp.status_code, resp.json()["detail"]) == (403, CLOSED_MESSAGE)
        assert _cookies(resp) == {"admin_session": "clear", "cabinet_session": "clear"}

    asyncio.run(with_api(scenario))


def test_client_of_another_account_is_a_guest() -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> object:
        await _add_client(maker, account_id=2)
        return (await _auth(http, _init())).json()

    assert asyncio.run(with_api(scenario)) == {"role": "guest"}


def test_data_issued_before_revocation_does_not_sign_in() -> None:
    """Иначе перехваченная строка вернула бы доступ после «выйти на всех устройствах»."""

    async def scenario(http: AsyncClient, maker: Maker) -> None:
        now = datetime.now(UTC)
        await _add_client(maker, sessions_valid_from=now)
        async with maker() as session:
            session.add(Operator(account_id=1, telegram_id=555, sessions_valid_from=now))
            await session.commit()
        before, after = int(now.timestamp()) - 60, int(now.timestamp()) + 1
        for user_id in (555, 777):
            old = await _auth(http, _init(user_id, auth_date=before))
            assert (old.status_code, old.json()["detail"]) == (401, "init_data_expired")
            assert (await _auth(http, _init(user_id, auth_date=after))).status_code == 200

    asyncio.run(with_api(scenario))


def test_route_rejects_bad_data_without_logging_it(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def scenario(http: AsyncClient, _maker: Maker) -> None:
        forged = await _auth(http, _init(555, token="43:other"))
        assert (forged.status_code, forged.json()["detail"]) == (401, "init_data_invalid")
        assert _cookies(forged) == {}
        huge = await _auth(http, "secret-part" * 1000)
        assert huge.status_code == 422
        assert "secret-part" not in huge.text
        await _auth(http, _init())
        monkeypatch.setattr(get_settings(), "bot_token", SecretStr(""))
        assert (await _auth(http, _init(555, token=""))).status_code == 503

    with caplog.at_level(logging.INFO):
        asyncio.run(with_api(scenario))
    for secret in ("secret-part", "query_id", "777", _BOT_TOKEN):
        assert secret not in caplog.text


def test_miniapp_has_its_own_rate_limit() -> None:
    """Открытия приложения не съедают попытки входа у всех, кто за тем же адресом."""

    async def scenario(http: AsyncClient, _maker: Maker) -> None:
        codes = [(await _auth(http, "garbage")).status_code for _ in range(40)]
        assert codes[:11] == [401] * 11
        assert codes[-1] == 429
        body = {"email": "nobody@example.test", "password": "x"}
        assert (await http.post("/api/v1/cabinet/login", json=body)).status_code == 401

    asyncio.run(with_api(scenario))
