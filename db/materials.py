"""Материалы клиента (фото и видео для рекламы): выборки и блокировки.

Функции работают внутри транзакции вызывающего (без commit). Правила — в
`services/materials.py`. Перенос при объединении и удаление вместе с клиентом — в
`db/clients.py`.
"""

from __future__ import annotations

from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from db.models import Brief, ClientMaterial, Creative


async def list_materials(
    session: AsyncSession, account_id: int, client_id: int
) -> list[tuple[ClientMaterial, bool]]:
    """Материалы клиента (свежие первыми) и использован ли каждый в рекламе."""
    used = exists().where(Creative.material_id == ClientMaterial.id)
    stmt = (
        select(ClientMaterial, used)
        .where(ClientMaterial.account_id == account_id, ClientMaterial.client_id == client_id)
        .order_by(ClientMaterial.id.desc())
    )
    return [(row, bool(is_used)) for row, is_used in (await session.execute(stmt)).all()]


async def get_material(
    session: AsyncSession, account_id: int, client_id: int, material_id: int
) -> ClientMaterial | None:
    stmt = select(ClientMaterial).where(
        ClientMaterial.account_id == account_id,
        ClientMaterial.client_id == client_id,
        ClientMaterial.id == material_id,
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def lock_material(
    session: AsyncSession, account_id: int, client_id: int, material_id: int, *, for_use: bool
) -> ClientMaterial | None:
    """Материал с блокировкой строки до конца транзакции; SQLite её игнорирует.

    `for_use` — материал берут в рекламу: одновременные запуски друг другу не мешают, а
    удаление ждёт и видит, что материал уже использован.
    """
    stmt = (
        select(ClientMaterial)
        .where(
            ClientMaterial.account_id == account_id,
            ClientMaterial.client_id == client_id,
            ClientMaterial.id == material_id,
        )
        .with_for_update(read=for_use, key_share=for_use)
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def is_material_used(session: AsyncSession, material_id: int) -> bool:
    stmt = select(exists().where(Creative.material_id == material_id))
    return bool((await session.execute(stmt)).scalar_one())


async def used_bytes(session: AsyncSession, account_id: int, client_id: int) -> int:
    stmt = select(func.coalesce(func.sum(ClientMaterial.size_bytes), 0)).where(
        ClientMaterial.account_id == account_id, ClientMaterial.client_id == client_id
    )
    return int((await session.execute(stmt)).scalar_one())


async def count_brief_materials(session: AsyncSession, account_id: int, brief_id: int) -> int:
    stmt = (
        select(func.count())
        .select_from(ClientMaterial)
        .where(ClientMaterial.account_id == account_id, ClientMaterial.brief_id == brief_id)
    )
    return int((await session.execute(stmt)).scalar_one())


async def brief_client_id(session: AsyncSession, account_id: int, brief_id: int) -> int | None:
    """Чья анкета сейчас. Читаем колонку: объект в сессии мог устареть за время загрузки."""
    stmt = select(Brief.client_id).where(Brief.account_id == account_id, Brief.id == brief_id)
    return (await session.execute(stmt)).scalar_one_or_none()
