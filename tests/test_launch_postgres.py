"""Блокировки запуска на настоящем PostgreSQL: в SQLite `FOR UPDATE` ничего не делает.

Без базы тесты пропускаются. База своя и одноразовая: таблицы в ней пересоздаются.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Awaitable, Callable

import pytest
from db.base import Base
from db.clients import lock_client
from db.models import Account, AdAccount, Brief, Campaign, Client
from db.repositories import lock_brief_for_launch
from integrations.vk_object import ResolvedVkObject
from services.clients import merge_clients
from services.launch_service import (
    CampaignStartError,
    launch_from_creative,
    start_campaign,
    stop_campaign,
)
from services.stats_sync import sync_campaign_stats
from sqlalchemy import select, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from tests.test_launch_reliability import (
    _PAYLOAD,
    RENEWED,
    FakeVk,
    _account,
    _campaign,
    _fake_vk,  # noqa: F401 — автофикстура подмены VK
    _renewal,
    _settings,
)

Maker = async_sessionmaker[AsyncSession]
URL = os.environ.get(
    "EK6_TEST_DATABASE_URL", "postgresql+asyncpg://vkmig:vkmig@127.0.0.1:5432/vk_ek6"
)
# Взаимная блокировка должна ронять тест, а не вешать прогон.
LIMIT = 60


def _run(scenario: Callable[[Maker], Awaitable[None]]) -> None:
    async def main() -> None:
        engine = create_async_engine(URL, connect_args={"timeout": 5})
        # Таблицы удаляются: чужую базу по ошибке в переменной трогать нельзя.
        assert make_url(URL).database == "vk_ek6"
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
                session.add(Client(id=1, account_id=1, full_name="Клиент", email="c@example.com"))
                await session.flush()
                session.add(
                    Brief(id=1, account_id=1, client_id=1, variant="individual", payload=_PAYLOAD)
                )
                await session.commit()
            await asyncio.wait_for(scenario(maker), LIMIT)
        finally:
            await engine.dispose()

    asyncio.run(main())


def test_two_starts_at_once_reach_vk_only_once(monkeypatch: pytest.MonkeyPatch) -> None:
    async def launch(self: FakeVk, campaign_id: str) -> None:
        FakeVk.calls.append(("launch", self.token))
        await asyncio.sleep(1)

    monkeypatch.setattr(FakeVk, "launch", launch)

    async def scenario(maker: Maker) -> None:
        async with maker() as session:
            campaign_id = (await _campaign(session, await _account(session))).id

        # Соединение открывается долго: без барьера нажатия разошлись бы во времени.
        barrier = asyncio.Barrier(2)

        async def press() -> str:
            async with maker() as session:
                await session.connection()
                await barrier.wait()
                try:
                    await start_campaign(session, 1, campaign_id, settings=_settings())
                except CampaignStartError as exc:
                    await session.commit()
                    return exc.code
                await session.commit()
                return "started"

        assert sorted(await asyncio.gather(press(), press())) == ["already_running", "started"]

    _run(scenario)
    assert FakeVk.calls == [("launch", "tok-shared")]


def test_stop_does_not_wait_for_the_sync(monkeypatch: pytest.MonkeyPatch) -> None:
    """VK завис на второй кампании: останавливаются и уже записанная, и сама вторая."""

    async def scenario(maker: Maker) -> None:
        reached, release = asyncio.Event(), asyncio.Event()

        async def get_stats(self: FakeVk, campaign_id: str) -> dict[str, float]:
            if campaign_id == "2" and not reached.is_set():
                reached.set()
                await release.wait()
            return {"shows": 1.0}

        monkeypatch.setattr(FakeVk, "get_stats", get_stats)
        async with maker() as session:
            ad_account_id = await _account(session)
            ids = [
                (
                    await _campaign(
                        session, ad_account_id, status="launched", external_id=external_id
                    )
                ).id
                for external_id in ("1", "2")
            ]

        async def sync() -> None:
            async with maker() as session:
                await sync_campaign_stats(session, 1, settings=_settings())
                await session.commit()

        running = asyncio.create_task(sync())
        await reached.wait()
        for campaign_id in ids:
            async with maker() as session:
                await asyncio.wait_for(
                    stop_campaign(session, 1, campaign_id, settings=_settings()), 20
                )
                await session.commit()
        assert not running.done()
        release.set()
        await running

        async with maker() as session:
            for campaign_id in ids:
                campaign = await session.get(Campaign, campaign_id)
                assert campaign is not None and campaign.status == "stopped"

    _run(scenario)


def test_renewed_keys_survive_a_rollback(monkeypatch: pytest.MonkeyPatch) -> None:
    _renewal(monkeypatch, works=True)

    async def scenario(maker: Maker) -> None:
        async with maker() as session:
            ad_account_id = await _account(session)
            campaign_id = (await _campaign(session, ad_account_id)).id
        FakeVk.dead.add("tok-shared")
        async with maker() as session:
            await start_campaign(session, 1, campaign_id, settings=_settings())
            await session.rollback()
        async with maker() as session:
            row = await session.get(AdAccount, ad_account_id)
            campaign = await session.get(Campaign, campaign_id)
            assert row is not None and campaign is not None
            assert row.token_tail == RENEWED[-4:] and row.health == "healthy"
            assert campaign.status == "prepared"

    _run(scenario)


@pytest.mark.parametrize("hang_on", ["find_campaign", "stop"])
def test_operator_stop_and_adoption_do_not_clash(
    monkeypatch: pytest.MonkeyPatch, hang_on: str
) -> None:
    """«Остановить» нажали, пока синхронизация ищет кампанию в VK или уже гасит её."""

    async def scenario(maker: Maker) -> None:
        reached, release = asyncio.Event(), asyncio.Event()

        async def vk(action: str) -> str:
            FakeVk.calls.append((action, ""))
            if action == hang_on and not reached.is_set():
                reached.set()
                await release.wait()
            return "777"

        async def find(self: FakeVk, reference: str) -> str:
            return await vk("find_campaign")

        async def stop(self: FakeVk, campaign_id: str) -> None:
            assert campaign_id == "777"
            await vk("stop")

        monkeypatch.setattr(FakeVk, "find_campaign", find)
        monkeypatch.setattr(FakeVk, "stop", stop)
        async with maker() as session:
            campaign_id = (
                await _campaign(
                    session, await _account(session), status="launched", external_id="uncertain-abc"
                )
            ).id

        async def sync() -> None:
            async with maker() as session:
                await sync_campaign_stats(session, 1, settings=_settings())

        async def press() -> None:
            async with maker() as session:
                await stop_campaign(session, 1, campaign_id, settings=_settings())
                await session.commit()

        running = asyncio.create_task(sync())
        await reached.wait()
        pressed = asyncio.create_task(press())
        if hang_on == "find_campaign":
            # Поиск строку не держит: остановка проходит, не дожидаясь его.
            await asyncio.wait_for(pressed, 20)
        release.set()
        await asyncio.gather(running, pressed)

        async with maker() as session:
            campaign = await session.get(Campaign, campaign_id)
            assert campaign is not None
            assert (campaign.external_id, campaign.status) == ("777", "stopped")

    _run(scenario)


def test_merge_of_the_client_during_a_launch_keeps_the_campaign() -> None:
    """Объединение ждёт запуск. Иначе база оборвала бы его уже после кампании в VK."""

    async def scenario(maker: Maker) -> None:
        async with maker() as session:
            session.add(Client(id=2, account_id=1, full_name="Он же", email="d@example.com"))
            await session.flush()
            session.add(
                Brief(
                    id=20, account_id=1, client_id=2, variant="individual", payload={}, status="new"
                )
            )
            await session.commit()

        async def merge() -> None:
            async with maker() as session:
                await merge_clients(session, 1, 1, 2)
                await session.commit()

        async with maker() as launch:
            await lock_brief_for_launch(launch, 1, 20)
            merging = asyncio.create_task(merge())
            await asyncio.sleep(1)
            assert not merging.done()
            launch.add(
                Campaign(account_id=1, brief_id=20, client_id=2, objective="x", external_id="vk-20")
            )
            await launch.commit()
        await merging
        async with maker() as session:
            stmt = select(Campaign.client_id).where(Campaign.external_id == "vk-20")
            assert (await session.execute(stmt)).scalar_one() == 1

    _run(scenario)


def test_launch_waiting_for_a_merge_sees_the_new_owner() -> None:
    async def scenario(maker: Maker) -> None:
        async with maker() as session:
            session.add(Client(id=2, account_id=1, full_name="Он же", email="d@example.com"))
            await session.flush()
            session.add(
                Brief(
                    id=20, account_id=1, client_id=2, variant="individual", payload={}, status="new"
                )
            )
            await session.commit()

        async def lock() -> int | None:
            async with maker() as session:
                brief = await lock_brief_for_launch(session, 1, 20)
                assert brief is not None
                return brief.client_id

        async with maker() as merging:
            await merge_clients(merging, 1, 1, 2)
            launch = asyncio.create_task(lock())
            await asyncio.sleep(1)
            assert not launch.done()
            await merging.commit()
        assert await launch == 1

    _run(scenario)


def test_launch_by_short_address_does_not_clash_with_a_merge() -> None:
    """Номер объекта пишется в анкету, только когда запуск уже занял клиента."""

    async def resolve(_url: str) -> ResolvedVkObject:
        return ResolvedVkObject(numeric_id=77, kind="personal")

    async def scenario(maker: Maker) -> None:
        async with maker() as session:
            await _account(session, client_id=1)
            await session.commit()

        async def launch() -> None:
            async with maker() as session:
                await launch_from_creative(
                    session,
                    1,
                    1,
                    "photo",
                    "x.jpg",
                    None,
                    None,
                    settings=_settings(),
                    resolve_object=resolve,
                )
                await session.commit()

        async with maker() as merging:
            # Объединение уже держит клиента и вот-вот займёт его анкету.
            await lock_client(merging, 1, 1)
            launching = asyncio.create_task(launch())
            await asyncio.sleep(1)
            assert not launching.done()
            await merging.execute(update(Brief).where(Brief.id == 1).values(status="new"))
            await merging.commit()
        await launching
        async with maker() as session:
            brief = await session.get(Brief, 1)
            assert brief is not None and brief.object_numeric_id == 77
            assert (await session.execute(select(Campaign.client_id))).scalar_one() == 1

    _run(scenario)
