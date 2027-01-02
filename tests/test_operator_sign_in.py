"""Вход оператора по почте, восстановление пароля, смена почты (ЕК-3)."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from config.settings import get_settings
from db.models import Operator
from db.sign_in import claim_password_reset
from httpx import AsyncClient, Response
from services import operator_auth
from services.admin_auth import generate_admin_session
from services.notifier import register_operator_notifier, reset_operator_notifier
from services.operator_auth import OperatorAuthError, change_operator_email
from services.password import DECOY_HASH, hash_password, verify_password
from sqlalchemy import select

from tests._clients_db import Maker, database, with_api

_PASSWORD = "старый-длинный-пароль"
_NEW_PASSWORD = "новый-длинный-пароль"
_EMAIL = "operator@example.test"
_OTHER_OPERATOR = 556


@pytest.fixture(autouse=True)
def notices() -> Iterator[list[str]]:
    sent: list[str] = []

    async def sender(text: str, buttons: object = ()) -> None:
        sent.append(text)

    register_operator_notifier(sender)
    yield sent
    reset_operator_notifier()


@pytest.fixture(autouse=True)
def letters(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    sent: list[tuple[str, str]] = []

    async def send(email: str, link: str) -> None:
        sent.append((email, link))

    monkeypatch.setattr("core.api.v1.admin.send_password_reset_link", send)
    return sent


async def _add_operator(
    maker: Maker, telegram_id: int = 555, email: str | None = _EMAIL, *, account_id: int = 1
) -> None:
    async with maker() as session:
        session.add(
            Operator(
                account_id=account_id,
                telegram_id=telegram_id,
                email=email,
                password_hash=hash_password(_PASSWORD),
            )
        )
        await session.commit()


async def _operator(maker: Maker, telegram_id: int = 555) -> Operator:
    async with maker() as session:
        stmt = select(Operator).where(Operator.telegram_id == telegram_id)
        return (await session.execute(stmt)).scalar_one()


async def _login(http: AsyncClient, login: str, password: str = _PASSWORD) -> Response:
    return await http.post("/api/v1/admin/login", json={"login": login, "password": password})


async def _reset(http: AsyncClient, token: str, password: str = _NEW_PASSWORD) -> Response:
    return await http.post(
        "/api/v1/admin/reset-password", json={"token": token, "password": password}
    )


def _token(letters: list[tuple[str, str]]) -> str:
    return letters[-1][1].split("#reset=")[1]


@pytest.mark.parametrize("login", [_EMAIL, "  Operator@Example.TEST ", "555"])
def test_login_by_email_or_telegram_id(login: str) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _add_operator(maker)
        assert (await _login(http, login)).status_code == 200
        me = (await http.get("/api/v1/admin/me")).json()
        assert (me["operator_id"], me["email"], me["password_set"]) == (555, _EMAIL, True)

    asyncio.run(with_api(scenario))


def test_unknown_login_and_wrong_password_look_the_same(monkeypatch: pytest.MonkeyPatch) -> None:
    checked: list[str] = []

    def spy(password: str, hashed: str) -> bool:
        checked.append(hashed)
        return verify_password(password, hashed)

    monkeypatch.setattr(operator_auth, "verify_password", spy)

    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _add_operator(maker)
        wrong = await _login(http, _EMAIL, "не тот пароль")
        logins = ("nobody@example.test", "424242", "9" * 200, "", "просто текст")
        for login in logins:
            unknown = await _login(http, login)
            assert (unknown.status_code, unknown.json()) == (401, wrong.json())
            assert "set-cookie" not in unknown.headers
        # Хеш считается на каждой попытке: время ответа не выдаёт оператора.
        assert checked[1:] == [DECOY_HASH] * len(logins)

    asyncio.run(with_api(scenario))


def test_decoy_hash_costs_as_much_as_a_real_one() -> None:
    assert DECOY_HASH.split("$")[:2] == hash_password("x").split("$")[:2]
    assert not verify_password("", DECOY_HASH)


def test_login_requires_some_login() -> None:
    async def scenario(http: AsyncClient, _maker: Maker) -> int:
        return (await http.post("/api/v1/admin/login", json={"password": "x"})).status_code

    assert asyncio.run(with_api(scenario)) == 422


def test_removed_operator_cannot_sign_in_or_recover(
    monkeypatch: pytest.MonkeyPatch, letters: list[tuple[str, str]]
) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _add_operator(maker)
        await http.post("/api/v1/admin/request-link", json={"email": _EMAIL})
        monkeypatch.setattr(get_settings(), "operator_telegram_ids", frozenset())
        assert (await _login(http, _EMAIL)).status_code == 401
        assert (await _reset(http, _token(letters))).status_code == 401
        async with maker() as session:
            assert await operator_auth.issue_reset_link(session, 1, _EMAIL) is None

    asyncio.run(with_api(scenario))


def test_operator_of_another_account_is_unknown() -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> int:
        await _add_operator(maker, account_id=2)
        return (await _login(http, _EMAIL)).status_code

    assert asyncio.run(with_api(scenario)) == 401


# --- восстановление -----------------------------------------------------------


def test_recovery_link_sets_password_once_and_does_not_sign_in(
    letters: list[tuple[str, str]], notices: list[str]
) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _add_operator(maker)
        secret = get_settings().secret_key.get_secret_value()
        old_session = generate_admin_session(555, secret)
        await asyncio.sleep(1.1)  # отметки в токенах хранятся в секундах

        asked = await http.post("/api/v1/admin/request-link", json={"email": _EMAIL.upper()})
        assert asked.json() == {"ok": True}
        assert [email for email, _ in letters] == [_EMAIL]
        token = _token(letters)
        assert token not in str((await _operator(maker)).password_reset_hash)
        entered = await http.post("/api/v1/admin/authenticate", json={"token": token})
        assert entered.status_code == 401

        # Слабый пароль ссылку не тратит.
        assert (await _reset(http, token, "short")).status_code == 422
        done = await _reset(http, token)
        assert done.status_code == 200
        assert "set-cookie" not in done.headers
        assert len(notices) == 1

        again = await _reset(http, token, "третий-длинный-пароль")
        assert (again.status_code, again.json()["detail"]) == (401, "reset_link_invalid")
        http.cookies.set("admin_session", old_session)
        assert (await http.get("/api/v1/admin/me")).status_code == 401
        http.cookies.clear()
        assert (await _login(http, _EMAIL)).status_code == 401
        assert (await _login(http, _EMAIL, _NEW_PASSWORD)).status_code == 200

    asyncio.run(with_api(scenario))


def test_expired_recovery_link_is_rejected(letters: list[tuple[str, str]]) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> int:
        await _add_operator(maker)
        await http.post("/api/v1/admin/request-link", json={"email": _EMAIL})
        async with maker() as session:
            operator = (await session.execute(select(Operator))).scalar_one()
            operator.password_reset_expires_at = datetime.now(UTC) - timedelta(seconds=1)
            await session.commit()
        return (await _reset(http, _token(letters))).status_code

    assert asyncio.run(with_api(scenario)) == 401


def test_recovery_answers_the_same_and_sends_letters_with_a_pause(
    letters: list[tuple[str, str]],
) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _add_operator(maker)
        answers = []
        for email in (_EMAIL, _EMAIL, "nobody@example.test", "", "555"):
            resp = await http.post("/api/v1/admin/request-link", json={"email": email})
            answers.append((resp.status_code, resp.json()))
        assert answers == [(200, {"ok": True})] * 5
        assert len(letters) == 1
        # Повторный запрос не погасил первую ссылку.
        assert (await _reset(http, _token(letters))).status_code == 200
        limited = await http.post("/api/v1/admin/request-link", json={"email": _EMAIL})
        assert limited.status_code == 429

    asyncio.run(with_api(scenario))


def test_password_or_email_change_kills_recovery_link(letters: list[tuple[str, str]]) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _add_operator(maker)
        await http.post("/api/v1/admin/request-link", json={"email": _EMAIL})
        await http.post(
            "/api/v1/admin/password",
            json={"password": _NEW_PASSWORD, "current_password": _PASSWORD},
        )
        assert (await _reset(http, _token(letters))).status_code == 401

        await http.post("/api/v1/admin/request-link", json={"email": _EMAIL})
        assert len(letters) == 2
        changed = await http.put(
            "/api/v1/admin/email", json={"email": "new@example.test", "password": _NEW_PASSWORD}
        )
        assert changed.status_code == 200
        assert (await _reset(http, _token(letters))).status_code == 401

    asyncio.run(with_api(scenario, admin=True))


# --- почта --------------------------------------------------------------------


def test_panel_email_change_needs_current_password(notices: list[str]) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        async def change(email: str, password: str = _PASSWORD) -> tuple[int, object]:
            resp = await http.put(
                "/api/v1/admin/email", json={"email": email, "password": password}
            )
            return resp.status_code, resp.json().get("detail")

        assert await change("new@example.test") == (409, "password_not_set")
        await _add_operator(maker)
        await _add_operator(maker, _OTHER_OPERATOR, "busy@example.test")
        assert await change("new@example.test", "не тот") == (403, "wrong_password")
        assert await change("не почта") == (422, "invalid_email")
        assert await change("+79990000000") == (422, "invalid_email")
        assert await change("BUSY@example.test") == (409, "email_taken")
        assert notices == []
        assert await change(" New@Example.test ") == (200, None)
        assert (await _operator(maker)).email == "new@example.test"
        assert len(notices) == 1
        assert "new@example.test" not in notices[0]

        http.cookies.clear()
        assert (await change("x@example.test"))[0] == 401

    asyncio.run(with_api(scenario, admin=True))


def test_bot_email_change_works_only_after_the_button(
    notices: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        async def call(path: str, email: str, telegram_id: int = 555) -> Response:
            return await http.post(
                f"/api/v1/operator/{path}",
                json={"operator_telegram_id": telegram_id, "email": email},
            )

        first = await call("email", "First@example.test")
        assert first.json() == {"email_pending": "first@example.test"}
        assert (await _operator(maker)).email is None
        await call("email", "second@example.test")
        stale = await call("email/confirm", "first@example.test")
        assert (stale.status_code, stale.json()["detail"]) == (409, "email_not_pending")
        assert notices == []

        assert (await call("email/confirm", "second@example.test")).status_code == 200
        operator = await _operator(maker)
        assert (operator.email, operator.email_pending) == ("second@example.test", None)
        assert len(notices) == 1
        assert (await call("email/confirm", "second@example.test")).status_code == 409
        assert (await call("email", "x@example.test", 424242)).status_code == 403

        # Почту заняли, пока оператор думал над кнопкой.
        await call("email", "raced@example.test")
        await _add_operator(maker, _OTHER_OPERATOR, "raced@example.test")
        raced = await call("email/confirm", "raced@example.test")
        assert (raced.status_code, raced.json()["detail"]) == (409, "email_taken")
        assert (await _operator(maker)).email == "second@example.test"

    asyncio.run(with_api(scenario))


def test_email_taken_between_check_and_write(monkeypatch: pytest.MonkeyPatch) -> None:
    """Проверка ничего не нашла, но уникальный индекс не даёт записать чужую почту."""

    async def nobody(*_args: object) -> None:
        return None

    async def scenario() -> None:
        async with database() as maker:
            await _add_operator(maker)
            await _add_operator(maker, _OTHER_OPERATOR, "busy@example.test")
            monkeypatch.setattr(operator_auth, "find_operator_by_email", nobody)
            async with maker() as session:
                with pytest.raises(OperatorAuthError, match="email_taken"):
                    await change_operator_email(session, 1, 555, "busy@example.test", _PASSWORD)
                await session.commit()
            assert (await _operator(maker)).email == _EMAIL

    asyncio.run(scenario())


# --- правки после ревью -------------------------------------------------------


def test_panel_password_change_needs_current_password(notices: list[str]) -> None:
    """Украденной сессии мало, чтобы забрать вход себе."""

    async def scenario(http: AsyncClient, maker: Maker) -> None:
        async def change(**body: str) -> tuple[int, object]:
            resp = await http.post("/api/v1/admin/password", json=body)
            return resp.status_code, resp.json().get("detail")

        assert await change(password=_NEW_PASSWORD) == (409, "password_not_set")
        await _add_operator(maker)
        assert await change(password=_NEW_PASSWORD) == (403, "wrong_password")
        assert await change(password=_NEW_PASSWORD, current_password="не тот") == (
            403,
            "wrong_password",
        )
        assert (await change(password="short", current_password=_PASSWORD))[0] == 422
        assert notices == []
        assert await change(password=_NEW_PASSWORD, current_password=_PASSWORD) == (200, None)
        assert len(notices) == 1
        assert (await http.get("/api/v1/admin/me")).status_code == 200

    asyncio.run(with_api(scenario, admin=True))


def test_bot_sets_password_without_the_current_one(notices: list[str]) -> None:
    async def scenario(http: AsyncClient, _maker: Maker) -> None:
        async def put(telegram_id: int, password: str) -> Response:
            return await http.post(
                "/api/v1/operator/password",
                json={"operator_telegram_id": telegram_id, "password": password},
            )

        stranger = await put(424242, _PASSWORD)
        assert (stranger.status_code, stranger.json()["detail"]) == (403, "not_operator")
        assert (await put(555, "short")).status_code == 422
        for password in (_PASSWORD, _NEW_PASSWORD):
            done = await put(555, password)
            assert done.status_code == 200
            assert "set-cookie" not in done.headers
        assert len(notices) == 2
        assert (await _login(http, "555", _NEW_PASSWORD)).status_code == 200

    asyncio.run(with_api(scenario))


def test_recovery_link_is_not_issued_for_an_address_changed_meanwhile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        async with database() as maker:
            await _add_operator(maker)

            async def slow(*args: Any, **kwargs: Any) -> bool:
                async with maker() as other:
                    await change_operator_email(other, 1, 555, "new@example.test", _PASSWORD)
                    await other.commit()
                return await claim_password_reset(*args, **kwargs)

            monkeypatch.setattr(operator_auth, "claim_password_reset", slow)
            async with maker() as session:
                assert await operator_auth.issue_reset_link(session, 1, _EMAIL) is None
                await session.commit()
            assert (await _operator(maker)).password_reset_hash is None

    asyncio.run(scenario())


@pytest.mark.parametrize("change", ["email", "password"])
def test_change_drops_recovery_link_issued_after_the_row_was_read(change: str) -> None:
    async def scenario() -> None:
        async with database() as maker:
            await _add_operator(maker)
            async with maker() as session:
                stale = (await session.execute(select(Operator))).scalar_one()
                assert stale.password_reset_hash is None
                async with maker() as other:
                    assert await operator_auth.issue_reset_link(other, 1, _EMAIL) is not None
                    await other.commit()
                if change == "email":
                    await change_operator_email(session, 1, 555, "new@example.test", _PASSWORD)
                else:
                    await operator_auth.set_operator_password(session, 1, 555, _NEW_PASSWORD)
                await session.commit()
            assert (await _operator(maker)).password_reset_hash is None

    asyncio.run(scenario())


def test_control_characters_are_rejected_everywhere() -> None:
    bad = "a\x00@example.test"
    bodies: list[tuple[str, str, dict[str, object]]] = [
        ("POST", "/admin/login", {"login": bad, "password": "x"}),
        ("POST", "/admin/request-link", {"email": bad}),
        ("PUT", "/admin/email", {"email": bad, "password": "x"}),
        ("POST", "/operator/email", {"operator_telegram_id": 555, "email": bad}),
        ("POST", "/operator/email/confirm", {"operator_telegram_id": 555, "email": bad}),
        ("POST", "/cabinet/login", {"email": bad, "password": "x"}),
        ("POST", "/cabinet/request-link", {"email": bad}),
    ]

    async def scenario(http: AsyncClient, _maker: Maker) -> None:
        for method, path, body in bodies:
            resp = await http.request(method, f"/api/v1{path}", json=body)
            assert resp.status_code == 422, path

    asyncio.run(with_api(scenario, admin=True))
