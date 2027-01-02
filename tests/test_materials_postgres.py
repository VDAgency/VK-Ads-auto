"""Материалы на настоящем PostgreSQL: в SQLite `FOR UPDATE` ничего не делает.

Без базы тесты пропускаются. База своя и одноразовая: таблицы в ней пересоздаются.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from pathlib import Path

import pytest
import services.materials as materials
from config.settings import get_settings
from db.base import Base
from db.models import Account, Brief, Campaign, Client, ClientMaterial, Creative
from db.repositories import lock_brief_for_launch
from services.materials import MaterialError, delete_material, take_for_creative, upload_material
from sqlalchemy import func, select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

Maker = async_sessionmaker[AsyncSession]
URL = os.environ.get(
    "EK10_TEST_DATABASE_URL", "postgresql+asyncpg://vkmig:vkmig@127.0.0.1:5432/vk_ek10a"
)
# Взаимная блокировка должна ронять тест, а не вешать прогон.
LIMIT = 60
MP4 = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2" + b"x" * 1000


@pytest.fixture(autouse=True)
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setattr(get_settings(), "creatives_dir", str(tmp_path))
    monkeypatch.setattr(materials, "MIN_FREE_BYTES", 0)
    materials._last_notice.clear()
    yield tmp_path
    materials._last_notice.clear()


def _run(scenario: Callable[[Maker], Awaitable[None]]) -> None:
    async def main() -> None:
        # Таблицы удаляются: чужую базу по ошибке в переменной трогать нельзя.
        assert make_url(URL).database == "vk_ek10a"
        engine = create_async_engine(URL, connect_args={"timeout": 5}, pool_size=10)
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
                session.add(Client(id=1, account_id=1, full_name="Клиент"))
                await session.flush()
                session.add(Brief(id=1, account_id=1, client_id=1, variant="individual"))
                await session.commit()
            await asyncio.wait_for(scenario(maker), LIMIT)
        finally:
            await engine.dispose()

    asyncio.run(main())


async def _stream() -> AsyncIterator[bytes]:
    yield MP4


async def _upload(maker: Maker, *, brief_id: int | None = None) -> str:
    async with maker() as session:
        try:
            await upload_material(session, 1, _stream(), name="a", client_id=1, brief_id=brief_id)
        except MaterialError as exc:
            return exc.code
        return "ok"


async def _count(maker: Maker) -> int:
    async with maker() as session:
        return (
            await session.execute(select(func.count()).select_from(ClientMaterial))
        ).scalar_one()


def test_parallel_uploads_stay_inside_quota(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Тело без заявленной длины: первая проверка пропускает всех, решает вторая.
    monkeypatch.setattr(materials, "MAX_CLIENT_BYTES", len(MP4) * 3)

    async def scenario(maker: Maker) -> None:
        results = await asyncio.gather(*(_upload(maker) for _ in range(8)))
        assert sorted(results) == ["client_quota"] * 5 + ["ok"] * 3
        assert await _count(maker) == 3

    _run(scenario)
    assert len([path for path in root.rglob("*") if path.is_file()]) == 3


def test_parallel_uploads_stay_inside_brief_limit() -> None:
    async def scenario(maker: Maker) -> None:
        results = await asyncio.gather(*(_upload(maker, brief_id=1) for _ in range(13)))
        assert sorted(results) == ["brief_limit"] * 3 + ["ok"] * 10

    _run(scenario)


def test_upload_does_not_hold_the_client_row() -> None:
    """Пока файл едет, другие запросы о клиенте не ждут."""

    async def scenario(maker: Maker) -> None:
        started, finish = asyncio.Event(), asyncio.Event()

        async def slow() -> AsyncIterator[bytes]:
            yield MP4
            started.set()
            await finish.wait()

        async with maker() as session:
            upload = asyncio.create_task(upload_material(session, 1, slow(), name="a", client_id=1))
            await started.wait()
            assert await asyncio.wait_for(_upload(maker), 10) == "ok"
            finish.set()
            await upload
        assert await _count(maker) == 2

    _run(scenario)


def test_delete_waits_for_launch_and_then_refuses(root: Path) -> None:
    async def scenario(maker: Maker) -> None:
        assert await _upload(maker) == "ok"

        async def delete() -> str:
            async with maker() as session:
                try:
                    await delete_material(session, 1, 1, 1)
                except MaterialError as exc:
                    return exc.code
                return "deleted"

        async with maker() as launch:
            row = await take_for_creative(launch, 1, 1, 1)
            deletion = asyncio.create_task(delete())
            await asyncio.sleep(0.5)
            assert not deletion.done()
            launch.add(
                Creative(
                    account_id=1,
                    brief_id=1,
                    media_type="video",
                    file_path=row.file_path,
                    material_id=row.id,
                )
            )
            await launch.commit()
        assert await deletion == "material_used"

    _run(scenario)
    assert len([path for path in root.rglob("*") if path.is_file()]) == 1


def test_upload_to_brief_does_not_break_its_launch() -> None:
    """Запуск держит анкету, пока создаёт кампанию в VK, и потом записывает её с клиентом.

    Взаимная блокировка оборвала бы запуск: кампания в VK есть, а в базе её нет.
    """

    async def scenario(maker: Maker) -> None:
        async with maker() as launch:
            await lock_brief_for_launch(launch, 1, 1)
            upload = asyncio.create_task(_upload(maker, brief_id=1))
            await asyncio.sleep(1)
            assert not upload.done()
            launch.add(
                Campaign(account_id=1, brief_id=1, client_id=1, objective="x", external_id="777")
            )
            await launch.commit()
        assert await upload == "ok"
        async with maker() as session:
            assert (await session.execute(select(Campaign.external_id))).scalar_one() == "777"

    _run(scenario)
