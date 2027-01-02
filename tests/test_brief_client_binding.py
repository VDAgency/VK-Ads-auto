"""Кому достаётся анкета и кого она пускает в личный кабинет (spec §5, У2, У11–У13).

AC02, AC41: чужой контакт в анкете не открывает чужих данных.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
from config.settings import get_settings
from db.models import Brief, BriefInvite, Client, Discount, Operator
from httpx import AsyncClient
from services.auth_magiclink import generate_email_token, generate_token, verify_token
from services.notifier import register_operator_notifier, reset_operator_notifier
from services.password import hash_password
from services.referral import generate_ref_code
from sqlalchemy import select

from tests._clients_db import Maker, letter_token, with_api
from tests.test_brief_intake import VALID_INDIVIDUAL

_SECRET = get_settings().secret_key.get_secret_value()
_OWNER = {**VALID_INDIVIDUAL, "email": "owner@example.com", "phone": "+79990000001"}


@pytest.fixture
def letters(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    sent: list[tuple[str, str]] = []

    async def fake_send(email: str, link: str, **_: Any) -> bool:
        sent.append((email, parse_qs(urlparse(link).query)["token"][0]))
        return True

    async def fake_letter(email: str, _subject: str, body: str) -> bool:
        sent.append((email, letter_token(body)))
        return True

    monkeypatch.setattr("services.client_access.send_login_link", fake_send)
    monkeypatch.setattr("services.client_notify.send_letter", fake_letter)
    return sent


@pytest.fixture
def notices() -> Any:
    texts: list[str] = []

    async def sender(text: str, buttons: Any = ()) -> None:
        texts.append(text)

    register_operator_notifier(sender)
    yield texts
    reset_operator_notifier()


async def _send(http: AsyncClient, payload: dict[str, str], **extra: Any) -> dict[str, Any]:
    response = await http.post(
        "/api/v1/briefs", json={"variant": "individual", "payload": payload, **extra}
    )
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


async def _add(maker: Maker, *rows: Any) -> None:
    async with maker() as session:
        for row in rows:
            session.add(row)
            await session.flush()
        await session.commit()


async def _get(maker: Maker, client_id: int) -> Client:
    async with maker() as session:
        client = await session.get(Client, client_id)
        assert client is not None
        return client


def _invite(client_id: int | None) -> BriefInvite:
    return BriefInvite(
        id=1,
        account_id=1,
        token="tok",
        variant="individual",
        contact_type="telegram",
        contact_value="@someone",
        channel="telegram",
        status="sent",
        operator_id=1,
        client_id=client_id,
    )


def _operator() -> Operator:
    return Operator(id=1, account_id=1, telegram_id=555)


def test_same_phone_makes_new_client_marked_as_duplicate(
    letters: list[tuple[str, str]], notices: list[str]
) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        owner = await _send(http, _OWNER)
        other = await _send(http, {**_OWNER, "email": "stranger@example.com", "full_name": "Пётр"})
        assert other["client_id"] != owner["client_id"]
        client = await _get(maker, other["client_id"])
        assert client.possible_duplicate_of_id == owner["client_id"]
        # Ссылка открывает только новую карточку, владельцу телефона ничего не уходит.
        token = parse_qs(urlparse(other["cabinet_url"]).query)["token"][0]
        view = (await http.get("/api/v1/cabinet", params={"token": token})).json()
        assert view["email"] == "stranger@example.com"
        assert len(view["briefs"]) == 1

    asyncio.run(with_api(scenario))
    # Каждому своё письмо, владельцу телефона о чужой анкете ничего не уходит.
    assert [email for email, _ in letters] == ["owner@example.com", "stranger@example.com"]
    assert any("Возможный дубль" in text for text in notices)


def test_referral_discount_is_not_given_for_a_possible_duplicate(
    letters: list[tuple[str, str]],
) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        owner = await _send(http, _OWNER)
        code = generate_ref_code(owner["client_id"], _SECRET)
        await _send(http, {**_OWNER, "email": "second@example.com"}, ref_code=code)
        async with maker() as session:
            assert (await session.execute(select(Discount))).first() is None

    asyncio.run(with_api(scenario))


def test_invited_client_gets_brief_and_contacts(letters: list[tuple[str, str]]) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        card = Client(id=7, account_id=1, full_name="Из карточки", telegram="@someone")
        await _add(maker, _operator(), card, _invite(7))
        body = await _send(http, _OWNER, token="tok")
        assert body["client_id"] == 7
        assert body["cabinet_url"]  # до анкеты не было ни почты, ни пароля
        client = await _get(maker, 7)
        assert (client.full_name, client.email) == ("Из карточки", "owner@example.com")
        assert (client.phone, client.tax_id) == ("+79990000001", "770700000000")
        assert client.email_confirmed_at is None

    asyncio.run(with_api(scenario))
    assert [email for email, _ in letters] == ["owner@example.com"]


def test_invited_client_with_taken_email_keeps_card_without_it(
    letters: list[tuple[str, str]], notices: list[str]
) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _add(
            maker,
            _operator(),
            Client(id=3, account_id=1, full_name="Владелец", email="owner@example.com"),
            Client(id=7, account_id=1, full_name="Гость", telegram="@someone"),
            _invite(7),
        )
        body = await _send(http, _OWNER, token="tok")
        assert body["client_id"] == 7
        guest = await _get(maker, 7)
        assert (guest.email, guest.possible_duplicate_of_id) == (None, 3)
        assert (await _get(maker, 3)).sessions_valid_from is None

    asyncio.run(with_api(scenario))
    assert letters == []
    assert any("Возможный дубль" in text for text in notices)


def test_invited_client_with_email_gets_link_only_by_letter(
    letters: list[tuple[str, str]],
) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _add(
            maker,
            _operator(),
            Client(id=7, account_id=1, email="card@example.com"),
            _invite(7),
        )
        body = await _send(http, _OWNER, token="tok")
        assert (body["client_id"], body["cabinet_url"]) == (7, None)
        assert (await _get(maker, 7)).email == "card@example.com"

    asyncio.run(with_api(scenario))
    assert [email for email, _ in letters] == ["card@example.com"]


def test_email_squatter_loses_access_when_owner_sends_brief(
    letters: list[tuple[str, str]],
) -> None:
    """AC41: посторонний заранее вписал чужую почту, поставил пароль и привязал Telegram."""

    async def scenario(http: AsyncClient, maker: Maker) -> None:
        past = datetime.now(UTC) - timedelta(hours=1)
        await _add(
            maker,
            Client(
                id=5,
                account_id=1,
                email="owner@example.com",
                password_hash=hash_password("squatter-pass"),
                telegram_user_id=666,
                created_at=past,
            ),
        )
        login = {"email": "owner@example.com", "password": "squatter-pass"}
        assert (await http.post("/api/v1/cabinet/login", json=login)).status_code == 200
        await asyncio.sleep(1.1)  # отметки выпуска токенов считаются в секундах

        body = await _send(http, _OWNER)
        assert (body["client_id"], body["cabinet_url"]) == (5, None)
        assert (await http.get("/api/v1/cabinet")).status_code == 401
        assert (await http.post("/api/v1/cabinet/login", json=login)).status_code == 401
        client = await _get(maker, 5)
        assert client.password_hash is None and client.telegram_user_id is None

        # Письмо пришло настоящему владельцу и подтверждает почту.
        http.cookies.clear()
        letter = letters[0][1]
        view = await http.get("/api/v1/cabinet", params={"token": letter})
        assert view.status_code == 200 and view.json()["email_confirmed"] is True
        password = {"token": letter, "password": "owner-pass"}
        assert (await http.post("/api/v1/cabinet/set-password", json=password)).status_code == 200

        # Почта подтверждена: новая анкета пароль уже не трогает.
        await _send(http, _OWNER)
        assert (await _get(maker, 5)).password_hash is not None

    asyncio.run(with_api(scenario))


def test_repeated_briefs_do_not_kill_the_letter_link(letters: list[tuple[str, str]]) -> None:
    """Не чаще письма в 10 минут, и чужие повторы не гасят уже отправленную ссылку."""

    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _add(maker, Client(id=5, account_id=1, email="owner@example.com"))
        await _send(http, _OWNER)
        await asyncio.sleep(1.1)
        await _send(http, _OWNER)
        await http.post("/api/v1/cabinet/request-link", json={"email": "owner@example.com"})
        assert len(letters) == 1
        view = await http.get("/api/v1/cabinet", params={"token": letters[0][1]})
        assert view.status_code == 200

    asyncio.run(with_api(scenario))


def test_failed_letter_does_not_block_the_next_one(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts: list[str] = []

    async def failing(email: str, _link: str, **_: Any) -> bool:
        attempts.append(email)
        return False

    monkeypatch.setattr("services.client_access.send_login_link", failing)

    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _add(maker, Client(id=5, account_id=1, email="owner@example.com"))
        for _ in range(2):
            await http.post("/api/v1/cabinet/request-link", json={"email": "Owner@example.com"})

    asyncio.run(with_api(scenario))
    assert len(attempts) == 2


def test_form_link_does_not_confirm_email(letters: list[tuple[str, str]]) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        body = await _send(http, _OWNER)
        token = parse_qs(urlparse(body["cabinet_url"]).query)["token"][0]
        view = await http.get("/api/v1/cabinet", params={"token": token})
        assert view.json()["email_confirmed"] is False
        await http.post(
            "/api/v1/cabinet/set-password", json={"token": token, "password": "long-pass"}
        )
        assert (await _get(maker, body["client_id"])).email_confirmed_at is None

        # Вошедший клиент подтверждает почту по письму: его пароль остаётся.
        letter = generate_email_token(body["client_id"], _SECRET)
        view = await http.get("/api/v1/cabinet", params={"token": letter})
        assert view.json()["email_confirmed"] is True
        assert view.json()["password_set"] is True

    asyncio.run(with_api(scenario))


def test_letter_opened_without_session_drops_foreign_password(
    letters: list[tuple[str, str]],
) -> None:
    """Владелец почты просит ссылку сам: пароль того, кто занял почту, не выживает."""

    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _add(
            maker,
            Client(
                id=5,
                account_id=1,
                email="owner@example.com",
                password_hash=hash_password("squatter-pass"),
                telegram_user_id=666,
            ),
        )
        await http.post("/api/v1/cabinet/request-link", json={"email": "owner@example.com"})
        view = await http.get("/api/v1/cabinet", params={"token": letters[0][1]})
        assert view.status_code == 200 and view.json()["password_set"] is False
        client = await _get(maker, 5)
        assert client.password_hash is None and client.telegram_user_id is None

    asyncio.run(with_api(scenario))


def test_letter_token_of_another_client_confirms_nothing() -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _add(
            maker,
            Client(
                id=1,
                account_id=1,
                email="a@example.com",
                password_hash=hash_password("long-pass"),
            ),
            Client(id=2, account_id=1, email="b@example.com"),
        )
        await http.post(
            "/api/v1/cabinet/login", json={"email": "A@example.com ", "password": "long-pass"}
        )
        foreign = generate_email_token(2, _SECRET)
        view = await http.get("/api/v1/cabinet", params={"token": foreign})
        # Ссылка открывает личный кабинет своего владельца, а вошедшему ничего не подтверждает.
        assert (view.json()["client_id"], view.json()["email_confirmed"]) == (2, True)
        async with maker() as session:
            signed_in = await session.get(Client, 1)
            assert signed_in is not None
            assert signed_in.email_confirmed_at is None
            assert signed_in.password_hash is not None

    asyncio.run(with_api(scenario))


def test_request_link_ignores_phone_and_telegram(letters: list[tuple[str, str]]) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _add(
            maker,
            Client(
                id=1,
                account_id=1,
                email="a@example.com",
                phone="+79990000001",
                telegram="@owner",
            ),
        )
        for body in ({"phone": "+79990000001"}, {"telegram": "@owner"}, {"email": " "}):
            response = await http.post("/api/v1/cabinet/request-link", json=body)
            assert response.json() == {"ok": True}

    asyncio.run(with_api(scenario))
    assert letters == []


def test_archived_client_cannot_log_in_but_brief_is_accepted(
    letters: list[tuple[str, str]], notices: list[str]
) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        now = datetime.now(UTC)
        await _add(
            maker,
            Client(
                id=5,
                account_id=1,
                full_name="Архивный",
                email="owner@example.com",
                email_confirmed_at=now,
                password_hash=hash_password("long-pass"),
                archived_at=now,
            ),
        )
        login = {"email": "owner@example.com", "password": "long-pass"}
        closed = await http.post("/api/v1/cabinet/login", json=login)
        assert closed.status_code == 403 and "закрыт" in closed.json()["detail"]
        # Без верного пароля об архиве не узнать.
        wrong = await http.post("/api/v1/cabinet/login", json={**login, "password": "nope-nope"})
        assert wrong.status_code == 401
        token = generate_token(5, _SECRET)
        view = await http.get("/api/v1/cabinet", params={"token": token})
        assert view.status_code == 403
        reset = {"token": token, "password": "another-pass"}
        assert (await http.post("/api/v1/cabinet/set-password", json=reset)).status_code == 403
        await http.post("/api/v1/cabinet/request-link", json={"email": "owner@example.com"})

        body = await _send(http, _OWNER)
        assert (body["client_id"], body["cabinet_url"]) == (5, None)
        assert (await _get(maker, 5)).archived_at is not None
        async with maker() as session:
            assert len((await session.execute(select(Brief))).scalars().all()) == 1

    asyncio.run(with_api(scenario))
    assert letters == []
    assert any("из архива" in text for text in notices)


def test_email_token_is_accepted_as_a_login_link() -> None:
    assert verify_token(generate_email_token(4, _SECRET), _SECRET) == 4
    assert verify_token(generate_email_token(4, _SECRET), "other") is None


def test_double_submit_leaves_one_letter_with_a_working_link(
    letters: list[tuple[str, str]],
) -> None:
    """Вторая отправка гасит ссылку из первого ответа, но письмо впускает."""

    async def scenario(http: AsyncClient, maker: Maker) -> None:
        first = await _send(http, _OWNER)
        await asyncio.sleep(1.1)  # отметки выпуска токенов считаются в секундах
        second = await _send(http, _OWNER)
        assert (second["client_id"], second["cabinet_url"]) == (first["client_id"], None)
        assert [email for email, _ in letters] == ["owner@example.com"]
        token = parse_qs(urlparse(first["cabinet_url"]).query)["token"][0]
        assert (await http.get("/api/v1/cabinet", params={"token": token})).status_code == 401
        view = await http.get("/api/v1/cabinet", params={"token": letters[0][1]})
        assert view.status_code == 200 and view.json()["email_confirmed"] is True

    asyncio.run(with_api(scenario))
