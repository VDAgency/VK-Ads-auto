"""Собственная пара ключей у кабинета: подключение и продление токена (spec 2026-12-22 §8)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import TypeVar

import httpx
import pytest
import services.ad_accounts as ad_accounts
from config.settings import Settings
from cryptography.fernet import Fernet
from db.base import Base
from db.models import Account, AdAccount, Client
from db.repositories import get_ad_account
from integrations.vk_oauth import (
    VkOAuthRejected,
    VkOAuthToken,
    VkOAuthTokenLimit,
    VkOAuthUnavailable,
    request_own_account_token,
)
from pydantic import SecretStr
from services.ad_accounts import (
    AccountBoundToOtherClientError,
    AdAccountView,
    TokenRefreshFailedError,
    add_account,
    check_health,
    connect_account,
    delete_account,
    refresh_account_token,
    resolve_token,
)
from services.vk_identity import InvalidTokenError, VkIdentity
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

T = TypeVar("T")

IDENTITY = VkIdentity("10000001", "a1b2c3@agency_client", "Студия", "active")
CFG = Settings(
    _env_file=None,
    vk_ads_secret_key=SecretStr(Fernet.generate_key().decode()),
    vk_ads_client_id=SecretStr("shared-id"),
    vk_ads_client_secret=SecretStr("shared-secret"),
)


def _token(name: str, hours: float = 24) -> VkOAuthToken:
    return VkOAuthToken(
        access_token=SecretStr(f"access-{name}"),
        refresh_token=SecretStr(f"refresh-{name}"),
        expires_at=datetime.now(UTC) + timedelta(hours=hours),
    )


async def _with_db(scenario: Callable[[AsyncSession], Awaitable[T]]) -> T:
    engine = create_async_engine(
        "sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        session.add(Account(id=1, name="tenant"))
        session.add(Client(id=100, account_id=1, full_name="Клиент А"))
        session.add(Client(id=101, account_id=1, full_name="Клиент Б"))
        await session.commit()
        result = await scenario(session)
    await engine.dispose()
    return result


class _Vk:
    """Что ушло в VK и чем он отвечает."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.refresh: VkOAuthToken | Exception = _token("refreshed")
        self.issued: VkOAuthToken | Exception = _token("issued")


@pytest.fixture(autouse=True)
def vk(monkeypatch: pytest.MonkeyPatch) -> _Vk:
    fake = _Vk()

    async def refresh(refresh_token: str, client_id: str, secret: str) -> VkOAuthToken:
        fake.calls.append(("refresh", client_id))
        if isinstance(fake.refresh, Exception):
            raise fake.refresh
        return fake.refresh

    async def issue(client_id: str, secret: str) -> VkOAuthToken:
        fake.calls.append(("issue", client_id))
        if isinstance(fake.issued, Exception):
            raise fake.issued
        return fake.issued

    async def identity(token: str) -> VkIdentity:
        return IDENTITY

    async def balance(token: str) -> str | None:
        return "10.00"

    monkeypatch.setattr(ad_accounts, "refresh_agency_token", refresh)
    monkeypatch.setattr(ad_accounts, "request_own_account_token", issue)
    monkeypatch.setattr(ad_accounts, "fetch_identity", identity)
    monkeypatch.setattr(ad_accounts, "fetch_balance", balance)
    return fake


async def _connect(
    session: AsyncSession, *, hours: float = 24, client_id: int = 100
) -> AdAccountView:
    token = _token("first", hours)
    return await connect_account(
        session,
        1,
        identity=IDENTITY,
        access_token=token.access_token,
        refresh_token=token.refresh_token,
        expires_at=token.expires_at,
        client_id=client_id,
        oauth_client_id=SecretStr("own-id"),
        oauth_client_secret=SecretStr("own-secret"),
        settings=CFG,
    )


def test_secrets_are_stored_encrypted_and_erased_on_delete() -> None:
    async def scenario(session: AsyncSession) -> None:
        view = await _connect(session)
        assert (view.client_id, view.external_id) == (100, "10000001")
        row = await get_ad_account(session, 1, view.id)
        assert row is not None
        stored = f"{row.oauth_client_id_encrypted}{row.oauth_client_secret_encrypted}"
        assert row.oauth_client_secret_encrypted
        assert "own-" not in stored
        await delete_account(session, 1, view.id)
        assert row.oauth_client_id_encrypted is None
        assert row.oauth_client_secret_encrypted is None
        assert row.token_expires_at is None

    asyncio.run(_with_db(scenario))


def test_fresh_token_is_used_as_is(vk: _Vk) -> None:
    async def scenario(session: AsyncSession) -> None:
        view = await _connect(session)
        token = await resolve_token(session, 1, view.id, settings=CFG)
        assert token.get_secret_value() == "access-first"
        assert vk.calls == []

    asyncio.run(_with_db(scenario))


@pytest.mark.parametrize("hours", [-5, 0.1])
def test_expired_token_is_renewed_with_own_pair(vk: _Vk, hours: float) -> None:
    """На второй день запуск идёт свежим токеном, и обновляет его пара кабинета, а не общая."""

    async def scenario(session: AsyncSession) -> None:
        view = await _connect(session, hours=hours)
        token = await resolve_token(session, 1, view.id, settings=CFG)
        assert token.get_secret_value() == "access-refreshed"
        await resolve_token(session, 1, view.id, settings=CFG)
        assert vk.calls == [("refresh", "own-id")]

    asyncio.run(_with_db(scenario))


def test_rejected_refresh_falls_back_to_the_pair(vk: _Vk) -> None:
    vk.refresh = VkOAuthRejected("invalid_grant")

    async def scenario(session: AsyncSession) -> None:
        view = await _connect(session, hours=-1)
        token = await resolve_token(session, 1, view.id, settings=CFG)
        assert token.get_secret_value() == "access-issued"
        assert vk.calls == [("refresh", "own-id"), ("issue", "own-id")]

    asyncio.run(_with_db(scenario))


def test_renewal_failure_keeps_old_token(vk: _Vk) -> None:
    vk.refresh = VkOAuthRejected("invalid_grant")
    vk.issued = VkOAuthTokenLimit("limit")

    async def scenario(session: AsyncSession) -> None:
        view = await _connect(session, hours=0.1)
        await session.commit()
        token = await resolve_token(session, 1, view.id, settings=CFG)
        assert token.get_secret_value() == "access-first"

    asyncio.run(_with_db(scenario))


def test_shared_pair_never_issues_its_own_token(vk: _Vk) -> None:
    """Общая пара выпустила бы токен агентства под видом кабинета клиента."""
    vk.refresh = VkOAuthRejected("invalid_grant")

    async def scenario(session: AsyncSession) -> None:
        view = await add_account(session, 1, "token-0000", refresh_token="r", settings=CFG)
        with pytest.raises(TokenRefreshFailedError):
            await refresh_account_token(session, 1, view.id, settings=CFG)
        assert vk.calls == [("refresh", "shared-id")]

    asyncio.run(_with_db(scenario))


def test_existing_common_cabinet_is_updated_and_bound() -> None:
    async def scenario(session: AsyncSession) -> None:
        old = await add_account(session, 1, "dead-token-0000", settings=CFG)
        view = await _connect(session)
        assert (view.id, view.client_id) == (old.id, 100)
        token = await resolve_token(session, 1, view.id, settings=CFG)
        assert token.get_secret_value() == "access-first"

    asyncio.run(_with_db(scenario))


def test_bare_token_does_not_erase_the_stored_pair(vk: _Vk) -> None:
    async def scenario(session: AsyncSession) -> None:
        view = await _connect(session)
        await connect_account(
            session,
            1,
            identity=IDENTITY,
            access_token=SecretStr("bare-token"),
            client_id=100,
            settings=CFG,
        )
        row = await get_ad_account(session, 1, view.id)
        assert row is not None
        assert row.oauth_client_secret_encrypted and row.refresh_encrypted
        assert row.token_expires_at is not None

    asyncio.run(_with_db(scenario))


def test_renewed_token_survives_callers_rollback(vk: _Vk) -> None:
    """Предпросмотр и отказ в запуске не коммитят — токен всё равно должен сохраниться."""

    async def scenario(session: AsyncSession) -> None:
        view = await _connect(session, hours=-1)
        await session.commit()
        await resolve_token(session, 1, view.id, settings=CFG)
        await session.rollback()
        token = await resolve_token(session, 1, view.id, settings=CFG)
        assert token.get_secret_value() == "access-refreshed"
        assert len(vk.calls) == 1

    asyncio.run(_with_db(scenario))


def test_other_clients_cabinet_is_not_taken_over() -> None:
    async def scenario(session: AsyncSession) -> None:
        view = await _connect(session, client_id=101)
        with pytest.raises(AccountBoundToOtherClientError):
            await _connect(session, client_id=100)
        row: AdAccount | None = await get_ad_account(session, 1, view.id)
        assert row is not None and row.client_id == 101

    asyncio.run(_with_db(scenario))


def test_token_limit_is_not_reported_as_bad_keys() -> None:
    """VK отвечает на лимит тем же 403, что на неверные ключи."""

    async def call() -> None:
        transport = httpx.MockTransport(
            lambda _: httpx.Response(403, json={"error": "token_limit_exceeded"})
        )
        async with httpx.AsyncClient(transport=transport) as client:
            await request_own_account_token("id", "secret", client=client)

    with pytest.raises(VkOAuthTokenLimit):
        asyncio.run(call())


def test_rate_limit_is_not_reported_as_bad_keys() -> None:
    async def call() -> None:
        transport = httpx.MockTransport(lambda _: httpx.Response(429))
        async with httpx.AsyncClient(transport=transport) as client:
            await request_own_account_token("id", "secret", client=client)

    with pytest.raises(VkOAuthUnavailable):
        asyncio.run(call())


def test_health_check_renews_once_even_if_the_new_token_is_short_lived(
    vk: _Vk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Второе продление шло бы отдельной транзакцией и на PostgreSQL ждало бы первую вечно."""
    vk.refresh = _token("short", hours=0.05)

    async def identity(token: str) -> VkIdentity:
        if token == "access-first":
            raise InvalidTokenError("expired")
        return IDENTITY

    monkeypatch.setattr(ad_accounts, "fetch_identity", identity)

    async def scenario(session: AsyncSession) -> None:
        cabinet = await _connect(session)
        view = await check_health(session, 1, cabinet.id, settings=CFG)
        assert view.health == "healthy"
        assert vk.calls == [("refresh", "own-id")]

    asyncio.run(_with_db(scenario))
