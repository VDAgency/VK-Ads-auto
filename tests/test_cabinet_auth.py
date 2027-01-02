"""Тесты авторизации кабинета (C3): установка пароля, вход, session-cookie."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any, TypeVar

import pytest
from config.settings import get_settings
from core.app import create_app
from db.base import Base
from db.models import Account, Client
from db.session import get_session
from httpx import ASGITransport, AsyncClient
from services.auth_magiclink import generate_token
from services.password import DECOY_HASH, hash_password
from services.session_token import generate_session
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from tests._clients_db import Maker, database, with_api

T = TypeVar("T")

_SECRET = get_settings().secret_key.get_secret_value()


async def _with_client(
    scenario: Callable[[AsyncClient], Awaitable[T]],
    *,
    password_hash: str | None = None,
    sessions_valid_from: datetime | None = None,
) -> T:
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as session:
        session.add(Account(id=1, name="default"))
        session.add(
            Client(
                id=1,
                account_id=1,
                full_name="Вячеслав",
                email="v@example.com",
                phone="+79990000000",
                password_hash=password_hash,
                sessions_valid_from=sessions_valid_from,
            )
        )
        session.add(Client(id=2, account_id=1, full_name="Другой клиент"))
        await session.commit()

    async def _override() -> Any:
        async with maker() as session:
            yield session

    app = create_app()
    app.dependency_overrides[get_session] = _override
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        result = await scenario(client)
    await engine.dispose()
    return result


def test_set_password_then_cabinet_by_cookie() -> None:
    async def scenario(client: AsyncClient) -> int:
        token = generate_token(1, _SECRET)
        resp = await client.post(
            "/api/v1/cabinet/set-password", json={"token": token, "password": "goodpass1"}
        )
        assert resp.status_code == 200, resp.text
        assert "cabinet_session" in resp.cookies
        # Cookie сохранён в клиенте → кабинет доступен без токена.
        cab = await client.get("/api/v1/cabinet")
        assert cab.status_code == 200, cab.text
        assert cab.json()["password_set"] is True
        return int(cab.json()["client_id"])

    assert asyncio.run(_with_client(scenario)) == 1


def test_set_password_too_short_rejected() -> None:
    async def scenario(client: AsyncClient) -> int:
        token = generate_token(1, _SECRET)
        resp = await client.post(
            "/api/v1/cabinet/set-password", json={"token": token, "password": "short"}
        )
        return resp.status_code

    assert asyncio.run(_with_client(scenario)) == 422


def test_set_password_invalid_token_rejected() -> None:
    async def scenario(client: AsyncClient) -> int:
        resp = await client.post(
            "/api/v1/cabinet/set-password", json={"token": "bogus", "password": "goodpass1"}
        )
        return resp.status_code

    assert asyncio.run(_with_client(scenario)) == 401


def test_login_with_correct_password() -> None:
    async def scenario(client: AsyncClient) -> int:
        resp = await client.post(
            "/api/v1/cabinet/login", json={"email": "v@example.com", "password": "goodpass1"}
        )
        assert resp.status_code == 200, resp.text
        assert "cabinet_session" in resp.cookies
        cab = await client.get("/api/v1/cabinet")
        return cab.status_code

    code = asyncio.run(_with_client(scenario, password_hash=hash_password("goodpass1")))
    assert code == 200


def test_login_wrong_password_rejected() -> None:
    async def scenario(client: AsyncClient) -> int:
        resp = await client.post(
            "/api/v1/cabinet/login", json={"email": "v@example.com", "password": "wrongpass"}
        )
        return resp.status_code

    code = asyncio.run(_with_client(scenario, password_hash=hash_password("goodpass1")))
    assert code == 401


def test_login_unknown_email_rejected() -> None:
    async def scenario(client: AsyncClient) -> int:
        resp = await client.post(
            "/api/v1/cabinet/login", json={"email": "nobody@example.com", "password": "goodpass1"}
        )
        return resp.status_code

    assert asyncio.run(_with_client(scenario, password_hash=hash_password("goodpass1"))) == 401


def test_login_without_password_set_rejected() -> None:
    async def scenario(client: AsyncClient) -> int:
        # У клиента пароль не установлен (password_hash IS NULL) → вход невозможен.
        resp = await client.post(
            "/api/v1/cabinet/login", json={"email": "v@example.com", "password": "anything1"}
        )
        return resp.status_code

    assert asyncio.run(_with_client(scenario)) == 401


def test_cabinet_without_auth_rejected() -> None:
    async def scenario(client: AsyncClient) -> int:
        resp = await client.get("/api/v1/cabinet")
        return resp.status_code

    assert asyncio.run(_with_client(scenario)) == 401


def test_logout_clears_cookie() -> None:
    async def scenario(client: AsyncClient) -> bool:
        resp = await client.post("/api/v1/cabinet/logout")
        assert resp.status_code == 200
        # delete_cookie выставляет Set-Cookie с истёкшим сроком.
        return "cabinet_session" in resp.headers.get("set-cookie", "")

    assert asyncio.run(_with_client(scenario)) is True


def test_revoked_cookie_with_another_clients_link_never_opens_the_first_cabinet() -> None:
    """Отозванная cookie одного клиента и рабочая ссылка другого: пускаем только второго."""

    async def scenario(client: AsyncClient) -> tuple[int, int, int]:
        client.cookies.set("cabinet_session", generate_session(1, _SECRET))
        alone = await client.get("/api/v1/cabinet")
        both = await client.get("/api/v1/cabinet", params={"token": generate_token(2, _SECRET)})
        own = await client.get("/api/v1/cabinet", params={"token": generate_token(1, _SECRET)})
        assert both.status_code == 200, both.text
        return alone.status_code, int(both.json()["client_id"]), own.status_code

    revoked = datetime.now(UTC) + timedelta(seconds=60)
    assert asyncio.run(_with_client(scenario, sessions_valid_from=revoked)) == (401, 2, 401)


def _sign_in_first(client: AsyncClient) -> None:
    # Домен и путь как у ответа ядра: иначе его `Set-Cookie` не снимет эту cookie.
    session = generate_session(1, _SECRET)
    client.cookies.set("cabinet_session", session, domain="test.local", path="/")


def test_link_of_another_client_beats_the_cookie_and_ends_that_session() -> None:
    """Иначе виден один личный кабинет, а форма пароля меняет пароль в другом."""

    async def scenario(client: AsyncClient) -> None:
        _sign_in_first(client)
        params = {"token": generate_token(2, _SECRET)}
        # Остальные разделы слушают ссылку и до первого показа личного кабинета.
        details = await client.get("/api/v1/cabinet/bank-details", params=params)
        assert details.status_code == 200, details.text

        shown = await client.get("/api/v1/cabinet", params=params)
        assert (shown.json()["client_id"], shown.json()["link_valid"]) == (2, True)
        assert "cabinet_session" not in client.cookies
        assert (await client.get("/api/v1/cabinet")).status_code == 401

        saved = await client.post(
            "/api/v1/cabinet/set-password", json={**params, "password": "goodpass1"}
        )
        assert saved.status_code == 200, saved.text
        after = (await client.get("/api/v1/cabinet")).json()
        assert (after["client_id"], after["password_set"]) == (2, True)

    asyncio.run(_with_client(scenario))


@pytest.mark.parametrize("kind", ["garbage", "expired"])
def test_bad_link_does_not_sign_out(kind: str) -> None:
    async def scenario(client: AsyncClient) -> None:
        _sign_in_first(client)
        bad = "bogus" if kind == "garbage" else generate_token(2, _SECRET, ttl_seconds=-5)
        shown = await client.get("/api/v1/cabinet", params={"token": bad})
        assert (shown.json()["client_id"], shown.json()["link_valid"]) == (1, False)
        assert "set-cookie" not in shown.headers
        assert (await client.get("/api/v1/cabinet")).status_code == 200

    asyncio.run(_with_client(scenario))


def test_own_link_keeps_the_session() -> None:
    async def scenario(client: AsyncClient) -> None:
        _sign_in_first(client)
        shown = await client.get("/api/v1/cabinet", params={"token": generate_token(1, _SECRET)})
        assert (shown.json()["client_id"], shown.json()["link_valid"]) == (1, True)
        assert "set-cookie" not in shown.headers

    asyncio.run(_with_client(scenario))


def test_login_checks_a_hash_even_for_unknown_email(monkeypatch: pytest.MonkeyPatch) -> None:
    """Иначе время ответа выдаёт, есть ли такой клиент (227 мс против 9)."""
    checked: list[str] = []

    def spy(_password: str, hashed: str) -> bool:
        checked.append(hashed)
        return False

    monkeypatch.setattr("core.api.v1.cabinet.verify_password", spy)

    async def scenario(http: AsyncClient, maker: Maker) -> None:
        async with maker() as session:
            session.add(Client(account_id=1, email="nopass@example.test"))
            await session.commit()
        for email in ("nobody@example.test", "nopass@example.test"):
            resp = await http.post("/api/v1/cabinet/login", json={"email": email, "password": "x"})
            assert resp.status_code == 401
        assert checked == [DECOY_HASH] * 2

    asyncio.run(with_api(scenario))


@pytest.mark.parametrize("path", ["/api/v1/cabinet/request-link", "/api/v1/admin/request-link"])
def test_request_link_answers_before_looking_for_the_address(
    path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ответ уходит раньше поиска и отправки: его время одинаково для любой почты."""
    events: list[str] = []

    async def search(*_args: object) -> None:
        events.append("search")

    monkeypatch.setattr("core.api.v1.cabinet.find_client_by_email", search)
    monkeypatch.setattr("services.operator_auth.find_operator_by_email", search)

    async def scenario() -> None:
        async with database() as maker:

            async def session_override() -> Any:
                async with maker() as session:
                    yield session

            app = create_app()
            app.dependency_overrides[get_session] = session_override
            body = b'{"email": "someone@example.test"}'

            async def receive() -> dict[str, object]:
                return {"type": "http.request", "body": body, "more_body": False}

            async def send(message: Any) -> None:
                events.append(message["type"])

            headers = [(b"content-type", b"application/json"), (b"host", b"test")]
            scope = {
                "type": "http",
                "method": "POST",
                "path": path,
                "raw_path": path.encode(),
                "query_string": b"",
                "headers": headers,
                "scheme": "http",
                "server": ("test", 80),
                "client": ("127.0.0.1", 1),
                "http_version": "1.1",
                "root_path": "",
            }
            await app(scope, receive, send)

    asyncio.run(scenario())
    assert events == ["http.response.start", "http.response.body", "search"]
