"""Гонки уведомлений и анкет на настоящем PostgreSQL. Без базы `vk_ek4` пропускаются."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from config.settings import Settings
from db.base import Base
from db.clients import lock_client
from db.models import (
    Account,
    Brief,
    BriefInvite,
    Campaign,
    Client,
    ClientNotification,
    Operator,
)
from integrations.adapter import PlatformAdapter
from services import briefs, client_notify
from services.brief_parser import BriefVariant
from services.briefs import InviteTokenError, intake_brief
from services.campaign_status import transition
from services.client_errors import ClientError
from services.clients import delete_client, merge_clients
from services.launch_service import start_campaign, stop_campaign
from services.stats_sync import _adopt
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from tests._clients_db import letter_token
from tests.test_brief_intake import VALID_INDIVIDUAL

Maker = async_sessionmaker[AsyncSession]
URL = os.environ.get(
    "EK4_TEST_DATABASE_URL", "postgresql+asyncpg://vkmig:vkmig@127.0.0.1:5432/vk_ek4"
)
LIMIT = 60


def _run(scenario: Callable[[Maker], Awaitable[None]]) -> None:
    async def main() -> None:
        engine = create_async_engine(URL, connect_args={"timeout": 5})
        # Таблицы удаляются: чужую базу по ошибке в переменной трогать нельзя.
        assert make_url(URL).database == "vk_ek4"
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
                await session.commit()
            await asyncio.wait_for(scenario(maker), LIMIT)
        finally:
            await engine.dispose()

    asyncio.run(main())


@pytest.fixture
def letters(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    sent: list[str] = []

    async def send(_email: str, _subject: str, body: str) -> bool:
        await asyncio.sleep(0.2)
        sent.append(body)
        return True

    monkeypatch.setattr(client_notify, "send_letter", send)
    return sent


async def _seed_campaign(maker: Maker) -> None:
    async with maker() as session:
        session.add(Client(id=1, account_id=1, email="owner@example.com"))
        await session.flush()
        session.add(Brief(id=3, account_id=1, client_id=1, variant="individual", payload={}))
        await session.flush()
        session.add(
            Campaign(id=5, account_id=1, brief_id=3, client_id=1, objective="x", external_id="9001")
        )
        await session.commit()


def test_parallel_records_and_deliveries_send_one_letter(letters: list[str]) -> None:
    async def scenario(maker: Maker) -> None:
        await _seed_campaign(maker)

        async def record() -> bool:
            async with maker() as session:
                client = await session.get(Client, 1)
                assert client is not None
                added = await client_notify.record(session, client, "brief_received", 3)
                await asyncio.sleep(0.05)
                await session.commit()
                return added

        assert sorted(await asyncio.gather(*(record() for _ in range(5)))) == [False] * 4 + [True]

        async def deliver() -> None:
            async with maker() as session:
                await client_notify.deliver(session, 1, retry=True)

        await asyncio.gather(*(deliver() for _ in range(5)))

    _run(scenario)
    assert len(letters) == 1


def test_no_transaction_is_open_while_sending(
    letters: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    open_transactions: list[int] = []

    async def scenario(maker: Maker) -> None:
        await _seed_campaign(maker)

        async def send(*_: Any) -> bool:
            async with maker() as probe:
                stmt = text(
                    "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                    "AND pid <> pg_backend_pid() AND state LIKE 'idle in transaction%'"
                )
                open_transactions.append(int((await probe.execute(stmt)).scalar_one()))
            return True

        monkeypatch.setattr(client_notify, "send_letter", send)
        async with maker() as session:
            campaign = await session.get(Campaign, 5, with_for_update=True)
            assert campaign is not None
            await transition(session, campaign, "launched")
            client = await session.get(Client, 1)
            assert client is not None
            await client_notify.record(session, client, "brief_received", 3)
            await session.commit()
            await client_notify.deliver(session, 1)

    _run(scenario)
    assert open_transactions == [0, 0]


def test_form_by_invite_during_merge_lands_on_the_target(letters: list[str]) -> None:
    """Анкета ждёт объединения и попадает основному клиенту, а не падает."""

    async def scenario(maker: Maker) -> None:
        async with maker() as session:
            session.add(Operator(id=1, account_id=1, telegram_id=555))
            session.add(Client(id=1, account_id=1, full_name="Основной", email="main@example.com"))
            session.add(Client(id=2, account_id=1, full_name="Дубль", telegram="@double"))
            await session.flush()
            session.add(
                BriefInvite(
                    id=1,
                    account_id=1,
                    token="tok",
                    variant="individual",
                    contact_type="telegram",
                    contact_value="@double",
                    channel="telegram",
                    status="sent",
                    operator_id=1,
                    client_id=2,
                )
            )
            await session.commit()

        merged = asyncio.Event()

        async def merge() -> None:
            async with maker() as session:
                await merge_clients(session, 1, 1, 2)
                merged.set()
                await asyncio.sleep(0.5)
                await session.commit()

        async def form() -> int | None:
            await merged.wait()
            async with maker() as session:
                payload = {**VALID_INDIVIDUAL, "email": "other@example.com"}
                brief, _ = await intake_brief(
                    session, 1, BriefVariant.INDIVIDUAL, payload, token="tok"
                )
                return brief.client_id

        _, client_id = await asyncio.gather(merge(), form())
        assert client_id == 1

    _run(scenario)


def test_form_by_invite_first_then_merge_moves_it(letters: list[str]) -> None:
    """Обратный порядок: объединение ждёт анкету, взаимной блокировки нет."""

    async def scenario(maker: Maker) -> None:
        for _ in range(3):
            async with maker() as session:
                for table in reversed(Base.metadata.sorted_tables):
                    if table.name != "account":
                        await session.execute(table.delete())
                session.add(Operator(id=1, account_id=1, telegram_id=555))
                session.add(Client(id=1, account_id=1, full_name="Основной"))
                session.add(Client(id=2, account_id=1, full_name="Дубль", telegram="@double"))
                await session.flush()
                session.add(
                    BriefInvite(
                        id=1,
                        account_id=1,
                        token="tok",
                        variant="individual",
                        contact_type="telegram",
                        contact_value="@double",
                        channel="telegram",
                        status="sent",
                        operator_id=1,
                        client_id=2,
                    )
                )
                await session.commit()

            async def merge() -> None:
                async with maker() as session:
                    await merge_clients(session, 1, 1, 2)
                    await session.commit()

            async def form() -> None:
                async with maker() as session:
                    await intake_brief(
                        session, 1, BriefVariant.INDIVIDUAL, VALID_INDIVIDUAL, token="tok"
                    )

            await asyncio.gather(form(), merge())
            async with maker() as session:
                owners = (await session.execute(select(Brief.client_id))).scalars().all()
                assert owners == [1]
                clients = (await session.execute(select(func.count(Client.id)))).scalar_one()
                assert clients == 1

    _run(scenario)


def test_parallel_double_submit_sends_one_letter_with_link(letters: list[str]) -> None:
    async def scenario(maker: Maker) -> None:
        async def submit() -> None:
            async with maker() as session:
                await intake_brief(session, 1, BriefVariant.INDIVIDUAL, VALID_INDIVIDUAL)
                await client_notify.deliver(session, 1)

        await asyncio.gather(submit(), submit())
        async with maker() as session:
            stmt = select(ClientNotification.status)
            assert (await session.execute(stmt)).scalars().all() == ["sent", "sent"]

    _run(scenario)
    assert len(letters) == 1
    assert letter_token(letters[0])


def test_form_by_invite_of_a_deleted_client_is_refused(letters: list[str]) -> None:
    async def scenario(maker: Maker) -> None:
        async with maker() as session:
            session.add(Operator(id=1, account_id=1, telegram_id=555))
            session.add(Client(id=2, account_id=1, telegram="@gone", archived_at=datetime.now(UTC)))
            await session.flush()
            session.add(
                BriefInvite(
                    id=1,
                    account_id=1,
                    token="tok",
                    variant="individual",
                    contact_type="telegram",
                    contact_value="@gone",
                    channel="telegram",
                    status="sent",
                    operator_id=1,
                    client_id=2,
                )
            )
            await session.commit()

        async def form() -> None:
            async with maker() as session:
                await intake_brief(
                    session, 1, BriefVariant.INDIVIDUAL, VALID_INDIVIDUAL, token="tok"
                )

        async with maker() as session:
            # Та же блокировка, что берёт удаление: анкета встаёт в очередь за ней.
            assert await lock_client(session, 1, 2) is not None
            waiting = asyncio.create_task(form())
            await asyncio.sleep(0.3)
            await delete_client(session, 1, 2)
        with pytest.raises(InviteTokenError):
            await waiting

    _run(scenario)


@pytest.mark.parametrize("invited", [False, True])
def test_telegram_linked_during_the_form_does_not_survive(
    letters: list[str], invited: bool
) -> None:
    """Почта не подтверждена: Telegram, привязанный посреди приёма анкеты, тоже гаснет."""

    async def scenario(maker: Maker) -> None:
        email = VALID_INDIVIDUAL["email"]
        async with maker() as session:
            session.add(Operator(id=1, account_id=1, telegram_id=555))
            session.add(Client(id=2, account_id=1, email=email))
            await session.flush()
            session.add(
                BriefInvite(
                    id=1,
                    account_id=1,
                    token="tok",
                    variant="individual",
                    contact_type="email",
                    contact_value=email,
                    channel="email",
                    status="sent",
                    operator_id=1,
                    client_id=2 if invited else None,
                )
            )
            await session.commit()

        async def form() -> None:
            async with maker() as session:
                await intake_brief(
                    session, 1, BriefVariant.INDIVIDUAL, VALID_INDIVIDUAL, token="tok"
                )

        async with maker() as session:
            client = await lock_client(session, 1, 2)
            assert client is not None
            client.telegram_user_id = 666
            await session.flush()
            waiting = asyncio.create_task(form())
            await asyncio.sleep(0.5)
            await session.commit()
        await waiting
        async with maker() as session:
            fresh = await session.get(Client, 2)
            assert fresh is not None
            assert fresh.telegram_user_id is None
            assert fresh.sessions_valid_from is not None

    _run(scenario)


def test_public_form_during_merge_of_the_email_owner(letters: list[str]) -> None:
    """Без приглашения: владельца почты объединили, пока анкета ждала."""

    async def scenario(maker: Maker) -> None:
        async with maker() as session:
            session.add(Client(id=1, account_id=1, full_name="Основной", phone="+79990000009"))
            session.add(Client(id=2, account_id=1, email=VALID_INDIVIDUAL["email"]))
            await session.commit()

        async def form() -> int | None:
            async with maker() as session:
                brief, _ = await intake_brief(session, 1, BriefVariant.INDIVIDUAL, VALID_INDIVIDUAL)
                return brief.client_id

        async with maker() as session:
            await merge_clients(session, 1, 1, 2, take_email=True)
            waiting = asyncio.create_task(form())
            await asyncio.sleep(0.5)
            await session.commit()
        assert await waiting == 1

    _run(scenario)


async def _seed_merge(maker: Maker, status: str = "launched", external_id: str = "9001") -> None:
    async with maker() as session:
        session.add(Client(id=1, account_id=1, full_name="Основной", email="main@example.com"))
        session.add(Client(id=2, account_id=1, full_name="Дубль", email="double@example.com"))
        await session.flush()
        session.add(Brief(id=3, account_id=1, client_id=2, variant="individual", payload={}))
        await session.flush()
        session.add(
            Campaign(
                id=5,
                account_id=1,
                brief_id=3,
                client_id=2,
                objective="x",
                status=status,
                external_id=external_id,
                created_at=datetime.now(UTC) - timedelta(hours=2),
            )
        )
        await session.commit()


class _SlowPlatform:
    """Площадка, которая отвечает, пока другой запрос объединяет клиентов."""

    def __init__(self) -> None:
        self.busy = asyncio.Event()

    async def _answer(self, _external_id: str) -> None:
        self.busy.set()
        await asyncio.sleep(1.5)

    stop = _answer
    launch = _answer

    async def find_campaign(self, _reference: str) -> str:
        return "9001"

    async def get_stats(self, _external_id: str) -> dict[str, float]:
        return {"shows": 10.0}


@pytest.mark.parametrize(
    ("before", "after", "kind", "external_id"),
    [
        ("launched", "stopped", "campaign_stopped", "9001"),
        ("launched", "stopped", "campaign_stopped", "uncertain-abc"),
        ("prepared", "launched", "campaign_started", "9001"),
    ],
)
def test_campaign_status_survives_a_merge_of_its_client(
    letters: list[str], before: str, after: str, kind: str, external_id: str
) -> None:
    """Пока VK отвечал, клиента объединили: цел и статус, и уведомление."""

    async def scenario(maker: Maker) -> None:
        await _seed_merge(maker, before, external_id)
        platform = _SlowPlatform()
        settings = Settings(vk_live_campaigns=True, _env_file=None)
        action = stop_campaign if after == "stopped" else start_campaign

        async def act() -> None:
            async with maker() as session:
                adapter = cast(PlatformAdapter, platform)
                await action(session, 1, 5, settings=settings, adapter=adapter)
                await session.commit()
                await client_notify.deliver(session, 1)

        async def merge() -> None:
            await platform.busy.wait()
            async with maker() as session:
                await merge_clients(session, 1, 1, 2)
                await session.commit()

        await asyncio.gather(act(), merge())
        async with maker() as session:
            campaign = await session.get(Campaign, 5)
            assert campaign is not None
            assert (campaign.status, campaign.external_id) == (after, "9001")
            # Объединение могло закончиться позже первой доставки.
            await client_notify.deliver(session, 1, retry=True)
            (row,) = (await session.execute(select(ClientNotification))).scalars()
            assert (row.client_id, row.kind, row.status) == (1, kind, "sent")

    _run(scenario)
    assert len(letters) == 1


def test_adopting_a_campaign_survives_a_merge_of_its_client(letters: list[str]) -> None:
    async def scenario(maker: Maker) -> None:
        await _seed_merge(maker, "launched", "uncertain-abc")
        platform = _SlowPlatform()

        async def adopt() -> None:
            async with maker() as session:
                campaign = await session.get(Campaign, 5)
                assert campaign is not None
                await session.commit()
                await _adopt(session, campaign, cast(PlatformAdapter, platform), "abc")

        async def merge() -> None:
            await platform.busy.wait()
            async with maker() as session:
                await merge_clients(session, 1, 1, 2)
                await session.commit()

        await asyncio.gather(adopt(), merge())
        async with maker() as session:
            campaign = await session.get(Campaign, 5)
            assert campaign is not None
            assert (campaign.status, campaign.external_id, campaign.client_id) == (
                "prepared",
                "9001",
                1,
            )

    _run(scenario)


def test_parallel_identical_starts_send_one_message(letters: list[str]) -> None:
    async def scenario(maker: Maker) -> None:
        await _seed_merge(maker, "prepared")
        async with maker() as session:
            for status in ("launched", "stopped"):
                campaign = await session.get(Campaign, 5)
                assert campaign is not None
                await transition(session, campaign, status)
                await session.commit()
                await client_notify.deliver(session, 1)
        assert len(letters) == 2

        async def start() -> None:
            async with maker() as session:
                campaign = await session.get(Campaign, 5, with_for_update=True)
                assert campaign is not None
                await transition(session, campaign, "launched")
                await session.commit()
                await client_notify.deliver(session, 1, retry=True)

        await asyncio.gather(*(start() for _ in range(5)))

    _run(scenario)
    assert len(letters) == 3


@pytest.mark.parametrize("source", ["operator", "cabinet"])
def test_form_of_a_known_client_during_merge_is_a_clear_refusal(
    letters: list[str], source: str
) -> None:
    async def scenario(maker: Maker) -> None:
        async with maker() as session:
            session.add(Client(id=1, account_id=1, full_name="Основной"))
            session.add(Client(id=2, account_id=1, full_name="Дубль"))
            await session.commit()

        async def form() -> None:
            async with maker() as session:
                await intake_brief(
                    session, 1, BriefVariant.INDIVIDUAL, VALID_INDIVIDUAL, source, client_id=2
                )

        async with maker() as session:
            await merge_clients(session, 1, 1, 2)
            waiting = asyncio.create_task(form())
            await asyncio.sleep(0.5)
            await session.commit()
        with pytest.raises(ClientError) as refused:
            await waiting
        assert refused.value.code == "client_not_found"

    _run(scenario)


@pytest.mark.parametrize("marked", [False, True])
def test_form_and_merge_of_its_duplicate_do_not_deadlock(
    letters: list[str], monkeypatch: pytest.MonkeyPatch, marked: bool
) -> None:
    """Анкета клиента 2 ссылается на «возможный дубль», а его в это время объединяют."""
    duplicate, main = (3, 1) if marked else (1, 2)
    email = VALID_INDIVIDUAL["email"]

    async def scenario(maker: Maker) -> None:
        async with maker() as session:
            session.add(Client(id=duplicate, account_id=1, full_name="Дубль", email=email))
            if marked:
                session.add(Client(id=main, account_id=1, full_name="Основной"))
            await session.flush()
            session.add(
                Client(
                    id=2,
                    account_id=1,
                    full_name="Клиент",
                    possible_duplicate_of_id=duplicate if marked else None,
                )
            )
            session.add(Operator(id=1, account_id=1, telegram_id=555))
            await session.flush()
            session.add(
                BriefInvite(
                    id=1,
                    account_id=1,
                    token="tok",
                    variant="individual",
                    contact_type="telegram",
                    contact_value="@other",
                    channel="telegram",
                    status="sent",
                    operator_id=1,
                    client_id=2,
                )
            )
            await session.commit()

        inside = asyncio.Event()

        async def slow_lock(*args: Any, **extra: Any) -> Client | None:
            client = await lock_client(*args, **extra)
            inside.set()
            await asyncio.sleep(0.5)
            return client

        monkeypatch.setattr(briefs, "lock_client", slow_lock)

        async def form() -> None:
            async with maker() as session:
                await intake_brief(
                    session, 1, BriefVariant.INDIVIDUAL, VALID_INDIVIDUAL, token="tok"
                )

        async def merge() -> None:
            await inside.wait()
            async with maker() as session:
                await merge_clients(session, 1, main, duplicate)
                await session.commit()

        await asyncio.gather(form(), merge())
        async with maker() as session:
            assert (await session.execute(select(Brief.client_id))).scalars().all() == [2]
            assert await session.get(Client, duplicate) is None

    _run(scenario)
