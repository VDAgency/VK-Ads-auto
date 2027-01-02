"""Подключение Telegram к личному кабинету (ЕК-3, AC14)."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import re
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import pytest
from config.settings import Settings, get_settings
from db.models import Client
from httpx import AsyncClient, Response
from pydantic import SecretStr
from services import telegram_link
from services.admin_auth import generate_admin_session
from services.auth_magiclink import generate_email_token
from services.client_access import change_email, confirm_email_by_link
from services.session_token import generate_session
from services.telegram_link import TelegramLinkError, connect_telegram

from tests._clients_db import Maker, database, with_api

_LINK = "/api/v1/clients/telegram-link"


@pytest.fixture(autouse=True)
def _bot_username(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "bot_username", "fake_test_bot")


async def _add_client(maker: Maker, **fields: object) -> int:
    async with maker() as session:
        client = Client(**{"account_id": 1, **fields})
        session.add(client)
        await session.commit()
        return client.id


async def _get(maker: Maker, client_id: int) -> Client:
    async with maker() as session:
        client = await session.get(Client, client_id)
        assert client is not None
        return client


async def _set(maker: Maker, client_id: int, **fields: object) -> None:
    async with maker() as session:
        client = await session.get(Client, client_id)
        for name, value in fields.items():
            setattr(client, name, value)
        await session.commit()


def _enter(http: AsyncClient, client_id: int) -> None:
    http.cookies.clear()
    secret = get_settings().secret_key.get_secret_value()
    http.cookies.set("cabinet_session", generate_session(client_id, secret))


async def _payload(http: AsyncClient) -> str:
    resp = await http.post("/api/v1/cabinet/telegram/link")
    assert resp.status_code == 200
    url = str(resp.json()["url"])
    assert url.startswith("https://t.me/fake_test_bot?start=c_")
    return url.split("start=")[1]


async def _connect(http: AsyncClient, code: str, user_id: int = 777) -> Response:
    return await http.post(_LINK, json={"code": code, "telegram_user_id": user_id})


def test_connect_once_then_disconnect() -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        client_id = await _add_client(maker, full_name="Иван Тестовый", email="ivan@example.test")
        _enter(http, client_id)
        payload = await _payload(http)
        assert re.fullmatch(r"[A-Za-z0-9_-]{1,64}", payload)
        assert payload.removeprefix("c_") not in str((await _get(maker, client_id)).__dict__)

        for _ in range(2):  # просмотр код не тратит
            preview = await http.post(f"{_LINK}/preview", json={"code": payload})
            assert preview.json() == {"name": "Иван Т.", "email": "iv***@example.test"}
        assert (await _get(maker, client_id)).telegram_user_id is None

        assert (await _connect(http, payload.removeprefix("c_"))).status_code == 200
        assert (await http.get("/api/v1/cabinet/telegram")).json() == {"connected": True}
        again = await _connect(http, payload, 778)
        assert (again.status_code, again.json()["detail"]) == (404, "link_code_invalid")
        assert (await _get(maker, client_id)).telegram_user_id == 777

        unused = await _payload(http)
        assert (await http.delete("/api/v1/cabinet/telegram")).status_code == 200
        assert (await http.get("/api/v1/cabinet/telegram")).json() == {"connected": False}
        assert (await _connect(http, unused)).status_code == 404

    asyncio.run(with_api(scenario))


def test_new_code_replaces_the_old_one_and_codes_expire() -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        client_id = await _add_client(maker, full_name="Иван")
        _enter(http, client_id)
        old, new = await _payload(http), await _payload(http)
        assert (await _connect(http, old)).status_code == 404
        await _set(
            maker, client_id, telegram_link_expires_at=datetime.now(UTC) - timedelta(seconds=1)
        )
        assert (await _connect(http, new)).status_code == 404
        assert (await http.post(f"{_LINK}/preview", json={"code": new})).status_code == 404

    asyncio.run(with_api(scenario))


def test_code_dies_with_archive() -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        client_id = await _add_client(maker, full_name="Иван")
        _enter(http, client_id)
        code = await _payload(http)
        await _set(maker, client_id, archived_at=datetime.now(UTC))
        assert (await _connect(http, code)).status_code == 404
        assert (await http.post("/api/v1/cabinet/telegram/link")).status_code == 403

    asyncio.run(with_api(scenario))


def test_telegram_of_another_client_is_refused_and_code_survives() -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _add_client(maker, full_name="Первый", telegram_user_id=777)
        await _add_client(maker, account_id=2, telegram_user_id=778)
        client_id = await _add_client(maker, full_name="Второй")
        _enter(http, client_id)
        code = await _payload(http)
        taken = await _connect(http, code)
        assert (taken.status_code, taken.json()["detail"]) == (409, "telegram_taken")
        # Связь в другом тенанте не мешает.
        assert (await _connect(http, code, 778)).status_code == 200

    asyncio.run(with_api(scenario))


def test_telegram_taken_between_check_and_write(monkeypatch: pytest.MonkeyPatch) -> None:
    async def nobody(*_args: object) -> None:
        return None

    async def scenario() -> None:
        async with database() as maker:
            await _add_client(maker, telegram_user_id=777)
            client_id = await _add_client(maker)
            async with maker() as session:
                client = await session.get(Client, client_id)
                assert client is not None
                url = await telegram_link.create_link(session, client)
                await session.commit()
                monkeypatch.setattr(telegram_link, "find_client_by_telegram_user", nobody)
                with pytest.raises(TelegramLinkError, match="telegram_taken"):
                    await connect_telegram(session, 1, url.split("start=")[1], 777)
                await session.commit()
            client = await _get(maker, client_id)
            assert client.telegram_user_id is None
            assert client.telegram_link_hash is not None

    asyncio.run(scenario())


def test_link_needs_session_and_bot_username(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        client_id = await _add_client(maker, full_name="Иван")
        assert (await http.post("/api/v1/cabinet/telegram/link")).status_code == 401
        assert (await http.delete("/api/v1/cabinet/telegram")).status_code == 401
        _enter(http, client_id)
        monkeypatch.setattr(get_settings(), "bot_username", "")
        resp = await http.post("/api/v1/cabinet/telegram/link")
        assert (resp.status_code, resp.json()["detail"]) == (503, "bot_not_configured")

    asyncio.run(with_api(scenario))


def test_bot_username_accepts_leading_at() -> None:
    assert Settings(_env_file=None, bot_username=" @fake_test_bot ").bot_username == "fake_test_bot"


def _init_data(user_id: int) -> str:
    fields = {"auth_date": str(int(time.time())), "user": json.dumps({"id": user_id})}
    check = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
    secret = hmac.new(b"WebAppData", b"42:fake-token", hashlib.sha256).digest()
    digest = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode({**fields, "hash": digest})


async def _role(http: AsyncClient, user_id: int) -> object:
    resp = await http.post("/api/v1/miniapp/auth", json={"init_data": _init_data(user_id)})
    return resp.json().get("role")


@pytest.mark.parametrize("way", ["set_password", "operator_revokes"])
def test_foreign_telegram_does_not_survive_password_change_or_revocation(
    way: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "bot_token", SecretStr("42:fake-token"))

    async def scenario(http: AsyncClient, maker: Maker) -> None:
        secret = get_settings().secret_key.get_secret_value()
        client_id = await _add_client(
            maker, email="ivan@example.test", email_confirmed_at=datetime.now(UTC)
        )
        _enter(http, client_id)
        assert (await _connect(http, await _payload(http), 666)).status_code == 200
        unused = await _payload(http)
        assert await _role(http, 666) == "client"
        if way == "set_password":
            token = generate_email_token(client_id, secret)
            resp = await http.post(
                "/api/v1/cabinet/set-password", json={"token": token, "password": "owner-pass-1"}
            )
        else:
            http.cookies.set("admin_session", generate_admin_session(555, secret))
            resp = await http.post(f"/api/v1/admin/clients/{client_id}/revoke-access")
        assert resp.status_code == 200, resp.text
        assert await _role(http, 666) == "guest"
        client = await _get(maker, client_id)
        assert (client.telegram_link_hash, client.telegram_link_expires_at) == (None, None)
        assert (await _connect(http, unused, 666)).status_code == 404

    asyncio.run(with_api(scenario))


def test_ordinary_logout_keeps_telegram() -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        client_id = await _add_client(maker, telegram_user_id=777)
        _enter(http, client_id)
        assert (await http.post("/api/v1/cabinet/logout")).status_code == 200
        assert (await _get(maker, client_id)).telegram_user_id == 777

    asyncio.run(with_api(scenario))


def test_email_change_disconnects_telegram() -> None:
    client = Client(account_id=1, telegram_user_id=777, telegram_link_hash="x")
    change_email(client, "new@example.test", datetime.now(UTC))
    assert (client.telegram_user_id, client.telegram_link_hash) == (None, None)


def test_disconnect_ends_other_sessions_and_keeps_this_device() -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        client_id = await _add_client(maker, telegram_user_id=777)
        secret = get_settings().secret_key.get_secret_value()
        # Сессия открыта через Telegram в ту же секунду, что и отключение.
        foreign = generate_session(client_id, secret)
        _enter(http, client_id)
        http.cookies.clear()
        cookie = {"cookie": f"cabinet_session={foreign}"}
        resp = await http.delete("/api/v1/cabinet/telegram", headers=cookie)
        assert resp.status_code == 200
        assert (await http.get("/api/v1/cabinet")).status_code == 200
        # Новую ссылку можно взять и потратить сразу.
        assert (await _connect(http, await _payload(http), 778)).status_code == 200
        http.cookies.clear()
        assert (await http.get("/api/v1/cabinet", headers=cookie)).status_code == 401

    asyncio.run(with_api(scenario))


def test_disconnect_wins_over_a_connection_made_meanwhile() -> None:
    async def scenario() -> None:
        async with database() as maker:
            client_id = await _add_client(maker)
            async with maker() as session:
                stale = await session.get(Client, client_id)
                assert stale is not None
                await _set(maker, client_id, telegram_user_id=666)
                await telegram_link.disconnect_telegram(session, stale)
                await session.commit()
            assert (await _get(maker, client_id)).telegram_user_id is None

    asyncio.run(scenario())


@pytest.mark.parametrize("action", [telegram_link.create_link, telegram_link.disconnect_telegram])
def test_request_started_before_revocation_is_refused(action: Any) -> None:
    """Иначе похититель получил бы после отзыва новый код или новую cookie."""

    async def scenario() -> None:
        async with database() as maker:
            client_id = await _add_client(maker)
            async with maker() as session:
                stale = await session.get(Client, client_id)
                assert stale is not None
                await _set(maker, client_id, sessions_valid_from=datetime.now(UTC))
                with pytest.raises(TelegramLinkError, match="access_revoked"):
                    await action(session, stale)
            assert (await _get(maker, client_id)).telegram_link_hash is None

    asyncio.run(scenario())


def test_email_confirmation_drops_telegram_connected_meanwhile() -> None:
    """Посторонний подключил свой Telegram, пока владелец открывал письмо."""

    async def scenario() -> None:
        secret = get_settings().secret_key.get_secret_value()
        async with database() as maker:
            client_id = await _add_client(maker, email="ivan@example.test")
            async with maker() as session:
                stale = await session.get(Client, client_id)
                assert stale is not None
                await _set(maker, client_id, telegram_user_id=666, password_hash="x")
                token = generate_email_token(client_id, secret)
                await confirm_email_by_link(session, stale, token, has_session=False)
            client = await _get(maker, client_id)
            assert client.email_confirmed_at is not None
            assert (client.telegram_user_id, client.password_hash) == (None, None)

    asyncio.run(scenario())
