"""Порядок блокировок в приёме ключей на настоящем PostgreSQL.

В SQLite `FOR UPDATE` ничего не делает, взаимная блокировка там не видна. Без базы
`vk_ek12b` тесты пропускаются. Таблицы в ней пересоздаются.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import services.ad_accounts as ad_accounts
import services.key_requests as kr
import services.kotbot_cabinets as kc
from db.base import Base
from db.key_requests import exclusive
from db.models import Account, Client, KeyRequest, KotbotChat
from integrations.vk_messages import ChatMessage
from integrations.vk_oauth import VkOAuthToken
from pydantic import SecretStr
from services.clients import archive_client, merge_clients
from services.connections import change_method
from services.secret_box import SecretBox
from services.vk_identity import VkIdentity
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from tests.test_kotbot_cabinets import _settings

Maker = async_sessionmaker[AsyncSession]
URL = os.environ.get(
    "EK12B_TEST_DATABASE_URL", "postgresql+asyncpg://vkmig:vkmig@127.0.0.1:5432/vk_ek12b"
)
LIMIT = 60
CFG = _settings()
SECRET = "S3cretFake" * 5


def _own_database(url: str) -> None:
    """Таблицы удаляются: чужую базу по ошибке в переменной трогать нельзя."""
    parsed = make_url(url)
    local = parsed.host in ("127.0.0.1", "localhost") and not parsed.query
    if not local or parsed.database != "vk_ek12b":
        pytest.fail("EK12B_TEST_DATABASE_URL must point to the local database vk_ek12b")


@pytest.mark.parametrize(
    "place", ["127.0.0.1/vk_ads", "db.example.com/vk_ek12b", "localhost/vk_ek12b?host=db"]
)
def test_another_database_is_refused(place: str) -> None:
    with pytest.raises(pytest.fail.Exception):
        _own_database(f"postgresql+asyncpg://u:p@{place}")


def _run(scenario: Callable[[Maker], Awaitable[None]]) -> None:
    async def main() -> None:
        _own_database(URL)
        engine = create_async_engine(URL, connect_args={"timeout": 5})
        try:
            async with engine.connect():
                pass
        except Exception as exc:  # noqa: BLE001 — нет сервера, базы или роли
            await engine.dispose()
            pytest.skip(f"PostgreSQL is not available: {type(exc).__name__}")
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.drop_all)
                await conn.run_sync(Base.metadata.create_all)
            maker = async_sessionmaker(engine, expire_on_commit=False)
            async with maker() as session:
                session.add(Account(id=1, name="one"))
                await session.flush()
                session.add_all(
                    [Client(id=n, account_id=1, full_name=f"Клиент {n}") for n in (1, 2)]
                )
                await session.flush()
                # Номера запросов идут вразрез с номерами клиентов.
                for number, client_id in ((1, 2), (2, 1), (3, 1)):
                    session.add(
                        KeyRequest(
                            id=number,
                            account_id=1,
                            client_id=client_id,
                            cabinet_ref=f"700{number}",
                            status="sent",
                            channel="manual",
                            message_text="просьба",
                            random_id=number,
                        )
                    )
                await session.commit()
            await asyncio.wait_for(scenario(maker), LIMIT)
        finally:
            await engine.dispose()

    asyncio.run(main())


@pytest.fixture(autouse=True)
def _slow_vk(monkeypatch: pytest.MonkeyPatch) -> None:
    async def issue(client_id: str, secret: str) -> VkOAuthToken:
        return VkOAuthToken(
            SecretStr(client_id), SecretStr("refresh"), datetime.now(UTC) + timedelta(hours=24)
        )

    async def identity(token: str) -> VkIdentity:
        await asyncio.sleep(0.3)
        return VkIdentity(token[-4:], None, "Кабинет", "active")

    async def balance(token: str) -> str:
        await asyncio.sleep(0.3)
        return "1"

    monkeypatch.setattr(kr, "request_own_account_token", issue)
    monkeypatch.setattr(kr, "fetch_identity", identity)
    monkeypatch.setattr(ad_accounts, "fetch_balance", balance)


def _keys(number: int) -> str:
    return f"client_id: keyA12345678700{number}\nclient_secret: {SECRET}"


async def _do(maker: Maker, action: Callable[[AsyncSession], Awaitable[Any]], delay: float) -> str:
    """Итог действия: `ok` или имя ошибки."""
    await asyncio.sleep(delay)
    async with maker() as session:
        try:
            await action(session)
            await session.commit()
        except Exception as exc:  # noqa: BLE001 — сравниваем имя ошибки
            return type(exc).__name__
    return "ok"


def _submit(number: int) -> Callable[[AsyncSession], Awaitable[Any]]:
    return lambda session: kr.submit_credentials(
        session, 1, number, text=_keys(number), settings=CFG
    )


@pytest.mark.parametrize("delay", [0.0, 0.2, 0.4, 0.7])
def test_two_intakes_for_one_client(delay: float) -> None:
    async def scenario(maker: Maker) -> None:
        results = await asyncio.gather(_do(maker, _submit(2), 0), _do(maker, _submit(3), delay))
        # Первый подключённый кабинет снимает остальные запросы клиента.
        assert sorted(results) == ["WrongStatus", "ok"]

    _run(scenario)


@pytest.mark.parametrize("delay", [0.0, 0.4, 0.7])
@pytest.mark.parametrize(
    "other",
    [
        lambda session: change_method(session, 1, 1, "client_keys"),
        lambda session: archive_client(session, 1, 1),
        lambda session: merge_clients(session, 1, 2, 1),
    ],
    ids=["method", "archive", "merge"],
)
def test_intake_against_client_changes(
    other: Callable[[AsyncSession], Awaitable[Any]], delay: float
) -> None:
    async def scenario(maker: Maker) -> None:
        submitted, changed = await asyncio.gather(
            _do(maker, _submit(2), 0), _do(maker, other, delay)
        )
        assert changed == "ok"
        assert submitted in ("ok", "WrongStatus")

    _run(scenario)


@pytest.mark.parametrize("delay", [0.0, 0.4, 0.7])
def test_chat_poll_against_intake_and_merge(monkeypatch: pytest.MonkeyPatch, delay: float) -> None:
    async def fetch(token: str, peer_id: int, cmid: int) -> list[ChatMessage]:
        keys = f"{_keys(1)}\n{_keys(2)}"
        return [ChatMessage(5, keys, False, None, ())] if cmid < 5 else []

    monkeypatch.setattr(kr, "fetch_messages_after", fetch)

    async def scenario(maker: Maker) -> None:
        box = SecretBox(CFG.vk_ads_secret_key.get_secret_value())
        async with maker() as session:
            session.add(
                KotbotChat(
                    account_id=1,
                    community_name="c",
                    token_encrypted=box.encrypt("token"),
                    peer_id=7,
                    last_seen_cmid=1,
                )
            )
            await session.commit()

        async def poll(session: AsyncSession) -> None:
            report = await kr.poll(session, 1, settings=CFG)
            assert not any("Не получилось разобрать" in notice for notice in report.notices)

        results = await asyncio.gather(
            _do(maker, poll, 0),
            _do(maker, _submit(3), delay),
            _do(maker, lambda session: merge_clients(session, 1, 2, 1), delay),
        )
        assert results[0] == "ok" and results[2] == "ok"
        assert results[1] in ("ok", "WrongStatus")

    _run(scenario)


def test_exclusive_work_between_processes(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario(maker: Maker) -> None:
        from db import key_requests as db

        async with maker() as first, maker() as second:
            async with exclusive(first, "job") as free:
                assert free
                # У другого процесса своё множество занятых имён.
                monkeypatch.setattr(db, "_held", set())
                async with exclusive(second, "job") as same:
                    assert not same
                async with exclusive(second, "other") as other:
                    assert other
            async with exclusive(second, "job") as released:
                assert released

    _run(scenario)


def test_double_click_creates_one_cabinet(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.test_kotbot_cabinets import INN, _Kotbot

    kotbot = _Kotbot()

    async def slow() -> None:
        await asyncio.sleep(0.5)

    kotbot.during_create = slow
    monkeypatch.setattr(kc, "get_settings", lambda: CFG)
    monkeypatch.setattr(kc, "_adapter", lambda settings: kotbot)

    async def scenario(maker: Maker) -> None:
        async with maker() as session:
            # Номера 1–3 вставлены явно, счётчик о них не знает.
            await session.execute(text("select setval('key_request_id_seq', 100)"))
            session.add(Client(id=9, account_id=1, full_name="ООО Ромашка", tax_id=INN))
            await session.commit()

        async def click() -> str:
            async with maker() as session:
                return (await kc.create_cabinet(session, 1, 9)).outcome

        assert sorted(await asyncio.gather(click(), click())) == ["in_progress", "sent"]
        assert (len(kotbot.created), len(kotbot.sent)) == (1, 1)

    _run(scenario)
