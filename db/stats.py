"""Выборки срезов статистики для аналитики (`services.analytics`)."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, case, func, null, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from db.models import Client, Stat


def _moscow_day(session: AsyncSession) -> ColumnElement[Any]:
    """Московские сутки среза. Функции дат у SQLite (тесты) и PostgreSQL разные."""
    if session.get_bind().dialect.name == "sqlite":
        return func.date(Stat.captured_at, "+3 hours")
    return func.date(func.timezone("Europe/Moscow", Stat.captured_at))


async def list_daily_snapshots(
    session: AsyncSession,
    account_id: int,
    external_ids: Collection[str],
    *,
    since: datetime | None,
    until: datetime,
) -> Sequence[Stat]:
    """Последний срез каждых московских суток по кампаниям, по возрастанию времени.

    Плюс последний срез до `since`: от него считают прирост. `until` не включается.
    Срезы снимают каждый час, поэтому лишнее отсеивает база, а не Python. Границы
    передавать в UTC: SQLite часовой пояс не хранит и сравнивает как есть.
    """
    if not external_ids:
        return []
    day = _moscow_day(session)
    bucket = day if since is None else case((Stat.captured_at < since, null()), else_=day)
    ranked = (
        select(
            Stat.id,
            func.row_number()
            .over(
                partition_by=(Stat.campaign_id, bucket),
                order_by=(Stat.captured_at.desc(), Stat.id.desc()),
            )
            .label("rank"),
        )
        .where(
            Stat.account_id == account_id,
            Stat.campaign_id.in_(external_ids),
            Stat.captured_at < until,
        )
        .subquery()
    )
    stmt = (
        select(Stat)
        .join(ranked, ranked.c.id == Stat.id)
        .where(ranked.c.rank == 1)
        .order_by(Stat.captured_at, Stat.id)
    )
    return list((await session.execute(stmt)).scalars().all())


async def list_ids_with_later_snapshots(
    session: AsyncSession, account_id: int, external_ids: Collection[str], moment: datetime
) -> set[str]:
    """Кампании, у которых есть срезы начиная с `moment` (в UTC)."""
    if not external_ids:
        return set()
    stmt = (
        select(Stat.campaign_id)
        .where(
            Stat.account_id == account_id,
            Stat.campaign_id.in_(external_ids),
            Stat.captured_at >= moment,
        )
        .distinct()
    )
    return set((await session.execute(stmt)).scalars())


async def get_last_real_snapshot(
    session: AsyncSession, account_id: int, external_id: str
) -> Stat | None:
    """Последний срез кампании, где есть хоть одна ненулевая метрика."""
    stmt = (
        select(Stat)
        .where(
            Stat.account_id == account_id,
            Stat.campaign_id == external_id,
            or_(Stat.shows != 0, Stat.clicks != 0, Stat.spent != 0, Stat.results != 0),
        )
        .order_by(Stat.captured_at.desc(), Stat.id.desc())
        .limit(1)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_clients_by_ids(
    session: AsyncSession, account_id: int, client_ids: Collection[int]
) -> dict[int, Client]:
    """Клиенты тенанта по номерам одним запросом."""
    if not client_ids:
        return {}
    stmt = select(Client).where(Client.account_id == account_id, Client.id.in_(client_ids))
    return {row.id: row for row in (await session.execute(stmt)).scalars()}
