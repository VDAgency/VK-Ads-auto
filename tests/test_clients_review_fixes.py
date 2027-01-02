"""Дефекты, найденные ревью ЕК-1: смешанные пропуска, гонки анкет, следы после удаления."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
import services.briefs as briefs_service
import services.clients as clients_service
from config.settings import get_settings
from cryptography.fernet import Fernet
from db.models import (
    AdAccount,
    Brief,
    BriefInvite,
    Client,
    CommunityToken,
    Discount,
    KeyRequest,
    Operator,
    Referral,
)
from httpx import AsyncClient, Response
from pydantic import SecretStr
from services import ad_accounts
from services.auth_magiclink import generate_email_token
from services.client_errors import ClientError
from services.password import hash_password
from services.session_token import generate_session
from services.vk_identity import VkIdentity
from sqlalchemy import select

from tests._clients_db import Maker, database, letter_token, with_api
from tests.test_brief_client_binding import _OWNER, _add, _get, _send

_SECRET = get_settings().secret_key.get_secret_value()
_EMAIL = "owner@example.com"


@pytest.fixture(autouse=True)
def letters(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    tokens: list[str] = []

    async def fake_send(_email: str, link: str, **_: Any) -> bool:
        tokens.append(parse_qs(urlparse(link).query)["token"][0])
        return True

    async def fake_letter(_email: str, _subject: str, body: str) -> bool:
        tokens.append(letter_token(body))
        return True

    monkeypatch.setattr("services.client_access.send_login_link", fake_send)
    monkeypatch.setattr("services.client_notify.send_letter", fake_letter)
    return tokens


async def _post(http: AsyncClient, payload: dict[str, str], **extra: Any) -> Response:
    return await http.post(
        "/api/v1/briefs", json={"variant": "individual", "payload": payload, **extra}
    )


def _invite(**fields: Any) -> BriefInvite:
    values: dict[str, Any] = {
        "account_id": 1,
        "token": "tok",
        "variant": "individual",
        "contact_type": "telegram",
        "contact_value": "@someone",
        "channel": "telegram",
        "status": "sent",
        "operator_id": 1,
    }
    return BriefInvite(**{**values, **fields})


def _operator() -> Operator:
    return Operator(id=1, account_id=1, telegram_id=555)


# --- вход ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", ""), ("GET", "/bank-details"), ("POST", "/tours/start")],
)
def test_revoked_session_with_foreign_link_opens_only_the_link_owner(
    method: str, path: str
) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        cookie = generate_session(1, _SECRET)
        await asyncio.sleep(1.1)
        await _add(
            maker,
            Client(id=1, account_id=1, full_name="Жертва", sessions_valid_from=datetime.now(UTC)),
            Client(id=2, account_id=1, full_name="Чужой", email="evil@example.com"),
        )
        http.cookies.set("cabinet_session", cookie)
        token = generate_email_token(2, _SECRET)
        response = await http.request(method, f"/api/v1/cabinet{path}", params={"token": token})
        assert response.status_code == 200
        assert (await _get(maker, 1)).tours_seen == []
        assert (await _get(maker, 2)).email_confirmed_at is not None
        if not path:
            assert response.json()["client_id"] == 2

    asyncio.run(with_api(scenario))


def test_login_after_the_letter_was_sent_dies_on_confirmation(letters: list[str]) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _add(
            maker,
            Client(id=5, account_id=1, email=_EMAIL, password_hash=hash_password("squatter-pass")),
        )
        await http.post("/api/v1/cabinet/request-link", json={"email": _EMAIL})
        await asyncio.sleep(1.1)
        login = await http.post(
            "/api/v1/cabinet/login", json={"email": _EMAIL, "password": "squatter-pass"}
        )
        stolen = login.cookies["cabinet_session"]
        await asyncio.sleep(1.1)
        http.cookies.clear()
        link = {"token": letters[0]}
        assert (await http.get("/api/v1/cabinet", params=link)).json()["password_set"] is False
        http.cookies.set("cabinet_session", stolen)
        assert (await http.get("/api/v1/cabinet")).status_code == 401

        # Сама ссылка из письма остаётся рабочей: по ней ещё ставить пароль.
        http.cookies.clear()
        assert (await http.get("/api/v1/cabinet", params=link)).status_code == 200
        reset = {**link, "password": "owner-pass"}
        assert (await http.post("/api/v1/cabinet/set-password", json=reset)).status_code == 200

    asyncio.run(with_api(scenario))


def test_brief_after_requested_letter_keeps_that_letter_working(letters: list[str]) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        form = await _send(http, _OWNER)
        form_token = parse_qs(urlparse(form["cabinet_url"]).query)["token"][0]
        await http.post("/api/v1/cabinet/request-link", json={"email": _EMAIL})
        await asyncio.sleep(1.1)
        for _ in range(2):
            assert (await _send(http, _OWNER))["cabinet_url"] is None
        assert len(letters) == 1
        stale = await http.get("/api/v1/cabinet", params={"token": form_token})
        assert stale.status_code == 401
        view = await http.get("/api/v1/cabinet", params={"token": letters[0]})
        assert view.status_code == 200

    asyncio.run(with_api(scenario))


def test_changed_email_gets_its_own_letter_at_once(letters: list[str]) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _add(maker, Client(id=5, account_id=1, email=_EMAIL))
        await http.post("/api/v1/cabinet/request-link", json={"email": _EMAIL})
        await asyncio.sleep(1.1)
        await http.patch("/api/v1/clients/5", json={"email": "new@example.com"})
        old = await http.get("/api/v1/cabinet", params={"token": letters[0]})
        assert old.status_code == 401
        await http.post("/api/v1/cabinet/request-link", json={"email": "new@example.com"})
        assert len(letters) == 2

    asyncio.run(with_api(scenario))


# --- приём анкеты -------------------------------------------------------------


def _lose_the_race(monkeypatch: pytest.MonkeyPatch, module: Any) -> None:
    """Первый поиск по почте «не видит» клиента: его записал параллельный запрос."""
    real = module.find_client_by_email
    calls = 0

    async def find(*args: Any) -> Client | None:
        nonlocal calls
        calls += 1
        found: Client | None = None if calls == 1 else await real(*args)
        return found

    monkeypatch.setattr(module, "find_client_by_email", find)


def test_parallel_brief_with_the_same_new_email_is_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _add(maker, Client(id=5, account_id=1, email=_EMAIL))
        _lose_the_race(monkeypatch, briefs_service)
        body = await _send(http, _OWNER)
        assert (body["client_id"], body["cabinet_url"]) == (5, None)

    asyncio.run(with_api(scenario))


def test_invited_client_losing_the_email_race_keeps_the_brief(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _add(
            maker,
            _operator(),
            Client(id=5, account_id=1, email=_EMAIL),
            Client(id=7, account_id=1, telegram="@someone"),
            _invite(client_id=7),
        )
        _lose_the_race(monkeypatch, briefs_service)
        assert (await _send(http, _OWNER, token="tok"))["client_id"] == 7
        guest = await _get(maker, 7)
        assert (guest.email, guest.possible_duplicate_of_id) == (None, 5)
        assert guest.phone == "+79990000001"

    asyncio.run(with_api(scenario))


def test_patch_losing_the_email_race_is_a_conflict(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _add(
            maker,
            Client(id=5, account_id=1, email=_EMAIL),
            Client(id=7, account_id=1, telegram="@someone"),
        )
        _lose_the_race(monkeypatch, clients_service)
        response = await http.patch("/api/v1/clients/7", json={"email": _EMAIL})
        assert response.status_code == 409
        assert response.json()["detail"] == {"code": "client_exists", "client_id": 5}

    asyncio.run(with_api(scenario))


@pytest.mark.parametrize("status", ["sent", "failed"])
def test_invite_accepts_exactly_one_brief(status: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _add(maker, _operator(), _invite(status=status))
        assert (await _post(http, _OWNER, token="tok")).status_code == 201
        assert (await _post(http, _OWNER, token="tok")).status_code == 409

        # Параллельная отправка прочитала приглашение ещё до того, как его приняли.
        async def stale(*_: Any) -> BriefInvite:
            return _invite(id=1)

        monkeypatch.setattr(briefs_service, "find_brief_invite_by_token", stale)
        assert (await _post(http, _OWNER, token="tok")).status_code == 409
        async with maker() as session:
            assert len((await session.execute(select(Brief))).scalars().all()) == 1

    asyncio.run(with_api(scenario))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("full_name", "я" * 256),
        ("email", "a" * 250 + "@example.com"),
        ("telegram", "@" + "a" * 64),
    ],
    ids=["name", "email", "telegram"],
)
def test_too_long_contact_is_rejected(field: str, value: str) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        response = await _post(http, {**_OWNER, field: value})
        assert response.status_code == 422
        assert response.json()["detail"] == {"missing": [field], "too_long": [field]}

    asyncio.run(with_api(scenario))


# --- объединение и удаление ---------------------------------------------------


def _brief(client_id: int, url: str) -> Brief:
    return Brief(
        account_id=1, client_id=client_id, variant="community", payload={"object_url": url}
    )


def _community(number: str, name: str) -> CommunityToken:
    return CommunityToken(
        account_id=1,
        community_id=number,
        screen_name=name,
        community_name=name,
        token_encrypted="enc",
        status="active",
    )


def test_delete_removes_invites_in_any_case_and_own_community_keys() -> None:
    async def scenario() -> None:
        async with database() as maker:
            await _add(
                maker,
                _operator(),
                Client(id=1, account_id=1, telegram="@MixCase"),
                Client(id=2, account_id=1, telegram="@other"),
                _invite(contact_value="@mixcase"),
                _invite(token="other", contact_value="@other"),
                _brief(1, "https://vk.ru/OnlyMine"),
                _brief(1, "vk.com/club222"),
                _brief(1, "https://vk.ru/shared"),
                _brief(1, "https://vk.ru/id444"),
                _brief(2, "https://vk.com/shared"),
                _community("111", "onlymine"),
                _community("222", "renamed"),
                _community("333", "shared"),
                _community("444", "unrelated"),
            )
            async with maker() as session:
                await clients_service.archive_client(session, 1, 1)
                await session.commit()
                await clients_service.delete_client(session, 1, 1)
            async with maker() as session:
                invites = (await session.execute(select(BriefInvite.token))).scalars().all()
                assert list(invites) == ["other"]
                left = (await session.execute(select(CommunityToken.community_id))).scalars()
                assert set(left) == {"333", "444"}

    asyncio.run(scenario())


def test_merge_binds_invites_and_drops_only_the_unearned_discount() -> None:
    async def scenario() -> None:
        earlier = datetime(2026, 12, 1, tzinfo=UTC)
        later = datetime(2026, 12, 2, tzinfo=UTC)
        async with database() as maker:
            await _add(
                maker,
                _operator(),
                Client(id=1, account_id=1, email="a@example.com", telegram="@main"),
                Client(id=2, account_id=1, email="B@example.com"),
                Client(id=3, account_id=1),
                _invite(contact_type="email", contact_value="b@example.com"),
                Referral(
                    account_id=1, referrer_client_id=1, referred_client_id=2, created_at=earlier
                ),
                Referral(
                    account_id=1, referrer_client_id=1, referred_client_id=3, created_at=later
                ),
                Discount(id=1, account_id=1, client_id=1, month="2026-12", created_at=earlier),
                Discount(id=2, account_id=1, client_id=1, month="2026-12", created_at=later),
                Discount(
                    id=3,
                    account_id=1,
                    client_id=1,
                    month="2026-12",
                    status="applied",
                    created_at=earlier,
                ),
            )
            async with maker() as session:
                await clients_service.merge_clients(session, 1, 1, 2)
                await session.commit()
            async with maker() as session:
                owner = (await session.execute(select(BriefInvite.client_id))).scalar_one()
                assert owner == 1
                discounts = (await session.execute(select(Discount.id))).scalars()
                assert set(discounts) == {2, 3}

    asyncio.run(scenario())


# --- подключение --------------------------------------------------------------


@pytest.mark.parametrize("way", ["manual", "keys", "binding"])
def test_connected_account_closes_open_requests(monkeypatch: pytest.MonkeyPatch, way: str) -> None:
    identity = VkIdentity(external_id="77", title="Кабинет", username="u", status="active")

    async def fetch_identity(_token: str) -> VkIdentity:
        return identity

    async def fetch_balance(_token: str) -> None:
        return None

    monkeypatch.setattr(ad_accounts, "fetch_identity", fetch_identity)
    monkeypatch.setattr(ad_accounts, "fetch_balance", fetch_balance)
    key = Fernet.generate_key().decode()
    monkeypatch.setattr(get_settings(), "vk_ads_secret_key", SecretStr(key))

    def request(number: int, client_id: int, status: str) -> KeyRequest:
        return KeyRequest(
            id=number,
            account_id=1,
            client_id=client_id,
            status=status,
            message_text="t",
            random_id=number,
            credentials_encrypted="enc",
        )

    async def scenario() -> None:
        async with database() as maker:
            await _add(
                maker,
                Client(id=1, account_id=1),
                Client(id=2, account_id=1),
                request(1, 1, "sent"),
                request(2, 1, "creating"),
                request(3, 2, "sent"),
                AdAccount(
                    id=9,
                    account_id=1,
                    title="общий",
                    external_id="5",
                    token_encrypted="enc",
                    health="healthy",
                ),
            )
            async with maker() as session:
                if way == "manual":
                    await ad_accounts.add_account(session, 1, "token", client_id=1)
                elif way == "keys":
                    await ad_accounts.connect_account(
                        session, 1, identity=identity, access_token=SecretStr("token"), client_id=1
                    )
                else:
                    await ad_accounts.set_account_client(session, 1, 9, 1)
                await session.commit()
            async with maker() as session:
                rows = (await session.execute(select(KeyRequest).order_by(KeyRequest.id))).scalars()
                found = [(row.status, row.credentials_encrypted) for row in rows]
                assert found == [("cancelled", None), ("cancelled", None), ("sent", "enc")]

    asyncio.run(scenario())


def test_update_to_taken_email_still_reports_the_owner() -> None:
    async def scenario() -> None:
        async with database() as maker, maker() as session:
            session.add_all([Client(id=1, account_id=1, email=_EMAIL), Client(id=2, account_id=1)])
            await session.commit()
            with pytest.raises(ClientError, match="client_exists"):
                await clients_service.update_client(session, 1, 2, {"email": _EMAIL})

    asyncio.run(scenario())


@pytest.mark.parametrize("closed_by", ["letter", "brief"])
def test_session_of_the_same_second_does_not_survive(letters: list[str], closed_by: str) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _add(maker, Client(id=5, account_id=1, email=_EMAIL))
        await http.post("/api/v1/cabinet/request-link", json={"email": _EMAIL})
        # Отметка выпуска хранится в секундах: берём самый поздний вход до закрытия.
        stolen = generate_session(5, _SECRET)
        if closed_by == "letter":
            await http.get("/api/v1/cabinet", params={"token": letters[0]})
        else:
            await _send(http, _OWNER)
        http.cookies.set("cabinet_session", stolen)
        assert (await http.get("/api/v1/cabinet")).status_code == 401

    asyncio.run(with_api(scenario))
