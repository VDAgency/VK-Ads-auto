"""Маршруты клиентов и настроек: панель (`/admin`) и внутренние близнецы бота."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from config.settings import Settings, get_settings
from db.models import AdAccount, BriefInvite, Client, KeyRequest
from httpx import AsyncClient
from pydantic import SecretStr
from services.auth_magiclink import generate_token

from tests._clients_db import Maker, with_api
from tests.test_brief_intake import VALID_INDIVIDUAL

PREFIXES = ["/api/v1/admin", "/api/v1"]


@pytest.fixture(autouse=True)
def _offline(monkeypatch: pytest.MonkeyPatch) -> None:
    async def no_letters(*_args: Any, **_kwargs: Any) -> bool:
        raise AssertionError("operator actions must not send login links")

    monkeypatch.setattr("services.client_access.send_login_link", no_letters)
    monkeypatch.setattr("services.delivery.factory.get_settings", lambda: Settings(_env_file=None))
    for name in ("vk_agency_confirmed", "vk_oauth_code_enabled"):
        monkeypatch.setattr(get_settings(), name, False)


def _error(response: Any) -> tuple[int, Any]:
    return response.status_code, response.json()["detail"]


@pytest.mark.parametrize("base", PREFIXES)
def test_client_lifecycle(base: str) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        url = f"{base}/clients"
        created = await http.post(url, json={"full_name": "Иван", "contact": "A@example.com"})
        assert created.status_code == 201, created.text
        card = created.json()
        assert (card["email"], card["connection"]["state"]) == ("a@example.com", "not_started")
        assert card["connection"]["method_is_default"] is True
        one = f"{url}/{card['id']}"

        again = await http.post(url, json={"full_name": "X", "contact": "a@example.com"})
        assert _error(again) == (409, {"code": "client_exists", "client_id": card["id"]})
        bad = await http.post(url, json={"full_name": "X", "contact": "??"})
        assert _error(bad) == (422, "invalid_contact")

        patched = await http.patch(one, json={"tax_id": "7707000000"})
        assert (patched.json()["tax_id"], patched.json()["full_name"]) == ("7707000000", "Иван")

        brief = await http.post(
            f"{one}/briefs", json={"variant": "individual", "payload": VALID_INDIVIDUAL}
        )
        assert brief.status_code == 201, brief.text
        assert (brief.json()["client_id"], brief.json()["cabinet_url"]) == (card["id"], None)
        missing = await http.post(f"{one}/briefs", json={"variant": "individual", "payload": {}})
        assert missing.status_code == 422 and "missing" in missing.json()["detail"]

        listing = (await http.get(url, params={"q": "иван"[1:], "per_page": 1})).json()
        assert (listing["total"], listing["pages"], listing["items"][0]["brief_count"]) == (1, 1, 1)

        dup = await http.post(url, json={"full_name": "Пётр", "contact": "+79990000001"})
        assert dup.json()["possible_duplicate_of"]["id"] == card["id"]
        dup_id = dup.json()["id"]
        cleared = await http.post(f"{url}/{dup_id}/not-duplicate")
        assert cleared.json()["possible_duplicate_of"] is None
        merged = await http.post(f"{one}/merge", json={"duplicate_id": dup_id})
        assert merged.status_code == 200 and merged.json()["id"] == card["id"]
        assert _error(await http.get(f"{url}/{dup_id}")) == (404, "client_not_found")

        confirm: dict[str, Any] = (
            {"json": {"confirm_name": "Иван"}}
            if "admin" in base
            else {"params": {"confirmed": "true"}}
        )
        assert _error(await http.request("DELETE", one, **confirm)) == (409, "client_not_archived")
        assert (await http.post(f"{one}/archive")).json()["archived_at"]
        assert (await http.get(url)).json()["items"] == []
        refused = await http.post(
            f"{one}/briefs", json={"variant": "individual", "payload": VALID_INDIVIDUAL}
        )
        assert _error(refused) == (409, "client_archived")
        assert (await http.request("DELETE", one)).status_code == 422  # без подтверждения
        assert (await http.post(f"{one}/restore")).json()["archived_at"] is None
        await http.post(f"{one}/archive")
        assert (await http.request("DELETE", one, **confirm)).status_code == 200
        assert (await http.get(one)).status_code == 404

    asyncio.run(with_api(scenario, admin="admin" in base))


def test_admin_delete_requires_exact_name() -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        async with maker() as session:
            session.add(Client(id=1, account_id=1, full_name="Иван"))
            await session.commit()
        await http.post("/api/v1/admin/clients/1/archive")
        wrong = await http.request(
            "DELETE", "/api/v1/admin/clients/1", json={"confirm_name": "Пётр"}
        )
        assert _error(wrong) == (422, "confirmation_mismatch")
        # Два пробела в имени на экране выглядят как один.
        async with maker() as session:
            session.add(Client(id=2, account_id=1, full_name="Иван  Пробел"))
            await session.commit()
        await http.post("/api/v1/admin/clients/2/archive")
        same = await http.request(
            "DELETE", "/api/v1/admin/clients/2", json={"confirm_name": " иван Пробел "}
        )
        assert same.status_code == 200

    asyncio.run(with_api(scenario, admin=True))


def test_method_stays_changeable_while_kotbot_is_off() -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        async with maker() as session:
            session.add(Client(id=1, account_id=1, connection_method="kotbot"))
            await session.commit()
        url = "/api/v1/admin/clients/1/connection"
        view = (await http.get(url)).json()
        assert (view["method"], view["method_is_default"]) == ("kotbot", False)
        changed = await http.patch(url, json={"method": "client_keys"})
        assert changed.json()["method"] == "client_keys"
        settings = await http.patch(
            "/api/v1/admin/settings", json={"default_connection_method": "client_keys"}
        )
        assert settings.json()["default_connection_method"] == "client_keys"

    asyncio.run(with_api(scenario, admin=True))


def test_operator_marks_a_handed_over_request_as_sent() -> None:
    def request(row_id: int, account_id: int, **extra: Any) -> KeyRequest:
        return KeyRequest(
            id=row_id, account_id=account_id, client_id=row_id, message_text="t", random_id=row_id,
            cabinet_ref=f"a{row_id}@agency_client", channel="manual", **extra,
        )  # fmt: skip

    async def scenario(http: AsyncClient, maker: Maker) -> None:
        async with maker() as session:
            session.add_all([Client(id=1, account_id=1), Client(id=2, account_id=2)])
            session.add(Client(id=3, account_id=1))
            await session.flush()
            session.add(request(1, 1, status="draft", cabinet_title="auto", last_error="сами"))
            session.add(request(2, 2, status="draft"))
            session.add(request(3, 1, status="creating", cabinet_title="auto"))
            await session.commit()
        card = "/api/v1/admin/clients/1/connection"
        view = (await http.get(card)).json()
        assert (view["state"], view["state_title"]) == (
            "waiting_keys",
            "Нужно отправить запрос ключей",
        )
        sent = await http.post("/api/v1/admin/key-requests/1/sent")
        assert sent.status_code == 200 and sent.json()["status"] == "sent"
        view = (await http.get(card)).json()
        assert view["state_title"] == "Ждём ключи"
        assert view["request"]["sent_at"] and view["request"]["last_error"] is None
        first = view["request"]["sent_at"]
        # Повторное нажатие не сдвигает срок ожидания.
        assert (await http.post("/api/v1/admin/key-requests/1/sent")).status_code == 200
        assert (await http.get(card)).json()["request"]["sent_at"] == first

        assert (await http.post("/api/v1/admin/key-requests/2/sent")).status_code == 404
        # Автомат ещё работает над запросом: отметка вручную сбила бы его.
        assert (await http.post("/api/v1/admin/key-requests/3/sent")).status_code == 409

    asyncio.run(with_api(scenario, admin=True))


def test_admin_routes_require_session() -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        for method, path in (
            ("GET", "/clients"),
            ("POST", "/clients"),
            ("PATCH", "/clients/1/connection"),
            ("DELETE", "/clients/1"),
            ("GET", "/settings"),
            ("POST", "/key-requests/1/sent"),
            ("POST", "/tours/main"),
        ):
            response = await http.request(method, f"/api/v1/admin{path}", json={})
            assert response.status_code == 401, path

    asyncio.run(with_api(scenario))


@pytest.mark.parametrize("base", PREFIXES)
def test_connection_method_and_settings(base: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        async with maker() as session:
            session.add_all([Client(id=1, account_id=1), Client(id=9, account_id=2)])
            await session.flush()
            session.add(
                KeyRequest(
                    id=1,
                    account_id=1,
                    client_id=1,
                    status="sent",
                    cabinet_ref="5",
                    message_text="t",
                    random_id=1,
                )
            )
            await session.commit()
        url = f"{base}/clients/1/connection"
        # Автомат выключен: способ по умолчанию читается, но выбрать его нельзя.
        view = (await http.get(url)).json()
        assert (view["state"], view["method"]) == ("waiting_keys", "kotbot")
        kotbot = next(item for item in view["methods"] if item["method"] == "kotbot")
        assert not kotbot["available"] and "выключено" in kotbot["reason"]
        code, detail = _error(await http.patch(url, json={"method": "kotbot"}))
        assert (code, detail["code"]) == (409, "method_unavailable")
        monkeypatch.setattr(get_settings(), "kotbot_auto_enabled", True)

        # Закрепили способ, который и так действует: запрос жив.
        view = (await http.patch(url, json={"method": "kotbot"})).json()
        assert (view["attempt"], view["method_is_default"]) == (1, False)
        assert view["request"]["id"] == 1
        # Повторное нажатие ничего не меняет.
        assert (await http.patch(url, json={"method": "kotbot"})).json()["attempt"] == 1

        view = (await http.patch(url, json={"method": "client_keys"})).json()
        assert (view["attempt"], view["request"], view["state"]) == (2, None, "waiting_keys")
        async with maker() as session:
            request = await session.get(KeyRequest, 1)
            assert request is not None and request.status == "cancelled"

        for method in ("agency", "oauth"):
            code, detail = _error(await http.patch(url, json={"method": method}))
            assert (code, detail["code"]) == (409, "method_unavailable") and detail["reason"]
        assert _error(await http.patch(url, json={"method": "magic"})) == (422, "unknown_method")
        assert (await http.get(f"{base}/clients/9/connection")).status_code == 404

        settings = (await http.get(f"{base}/settings")).json()
        assert settings["default_connection_method"] == "kotbot"
        assert {m["method"]: m["available"] for m in settings["methods"]} == {
            "kotbot": True,
            "client_keys": True,
            "agency": False,
            "oauth": False,
        }
        denied = await http.patch(f"{base}/settings", json={"default_connection_method": "agency"})
        assert denied.status_code == 409
        monkeypatch.setattr(get_settings(), "vk_agency_confirmed", True)
        monkeypatch.setattr(get_settings(), "vk_ads_client_id", SecretStr("id"))
        monkeypatch.setattr(get_settings(), "vk_ads_client_secret", SecretStr("secret"))
        changed = await http.patch(f"{base}/settings", json={"default_connection_method": "agency"})
        assert changed.status_code == 200
        assert "secret" not in changed.text
        assert (await http.patch(url, json={"method": None})).json()["method"] == "agency"
        assert (await http.get(f"{base}/settings")).json()["default_connection_method"] == "agency"

    asyncio.run(with_api(scenario, admin="admin" in base))


@pytest.mark.parametrize("base", PREFIXES)
def test_invite_is_bound_to_client(base: str) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        async with maker() as session:
            session.add_all(
                [
                    Client(id=1, account_id=1, phone="+79990000001"),
                    Client(id=2, account_id=1, telegram="@someone", email="a@example.com"),
                ]
            )
            await session.commit()
        extra = {} if "admin" in base else {"operator_telegram_id": 555}
        body = {"variant": "individual", **extra}
        sent = await http.post(f"{base}/clients/1/invites", json=body)
        assert sent.status_code == 201, sent.text
        assert (sent.json()["channel"], sent.json()["fallback_email"]) == ("manual", None)
        async with maker() as session:
            invite = await session.get(BriefInvite, sent.json()["invite_id"])
            assert invite is not None
            assert (invite.client_id, invite.contact_value) == (1, "+79990000001")
        # Telegram не сработал: подсказываем почту именно этого клиента.
        failed = (await http.post(f"{base}/clients/2/invites", json=body)).json()
        assert (failed["status"], failed["fallback_email"]) == ("failed", "a@example.com")

    asyncio.run(with_api(scenario, admin="admin" in base))


def test_tours_are_remembered() -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        async with maker() as session:
            session.add(Client(id=1, account_id=1))
            await session.commit()
        for _ in range(2):
            response = await http.post("/api/v1/admin/tours/overview")
            assert response.json() == {"tours_seen": ["overview"]}
        assert (await http.get("/api/v1/admin/me")).json()["tours_seen"] == ["overview"]
        assert (await http.post("/api/v1/admin/tours/BAD!")).status_code == 422

        token = generate_token(1, get_settings().secret_key.get_secret_value())
        response = await http.post("/api/v1/cabinet/tours/start", params={"token": token})
        assert response.json() == {"tours_seen": ["start"]}
        view = await http.get("/api/v1/cabinet", params={"token": token})
        assert view.json()["tours_seen"] == ["start"]
        assert (await http.post("/api/v1/cabinet/tours/start")).status_code == 401

    asyncio.run(with_api(scenario, admin=True))


@pytest.mark.parametrize(
    ("health", "requests", "state"),
    [
        (["healthy"], ["review"], "connected"),
        (["error"], [], "connected"),
        (["unauthorized", "unknown"], [], "connected"),
        (["unauthorized"], ["sent", "review"], "review"),
        (["unauthorized"], ["sent", "creating"], "creating"),
        ([], ["create_failed"], "creating"),
        (["unauthorized"], ["draft"], "waiting_keys"),
        (["unauthorized"], ["done", "cancelled"], "attention"),
        ([], ["done"], "not_started"),
    ],
)
def test_connection_state_order(health: list[str], requests: list[str], state: str) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        async with maker() as session:
            session.add(Client(id=1, account_id=1))
            await session.flush()
            # Общий кабинет оператора клиента подключённым не делает.
            session.add(AdAccount(account_id=1, title="общий", external_id="0"))
            for number, value in enumerate(health, start=1):
                session.add(
                    AdAccount(
                        account_id=1,
                        title="t",
                        external_id=str(number),
                        client_id=1,
                        health=value,
                        token_encrypted="enc-secret",
                    )
                )
            for number, value in enumerate(requests, start=1):
                session.add(
                    KeyRequest(
                        account_id=1,
                        client_id=1,
                        status=value,
                        message_text="t",
                        random_id=number,
                    )
                )
            await session.commit()
        response = await http.get("/api/v1/clients/1/connection")
        assert response.json()["state"] == state
        assert "enc-secret" not in response.text
        if "create_failed" in requests:
            assert response.json()["state_title"] == "Не получилось создать рекламный кабинет"

    asyncio.run(with_api(scenario))
