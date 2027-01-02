"""Статистика рекламных кабинетов (команда №4) с мок-гейтом (§6–§7 spec 2026-07-15).

Реальные цифры считает `services.analytics`; если их нет, только пока мок-гейт ЯВНО
открыт флагом `MOCK_STATS_ENABLED` (задача 2, дефект 2), — детерминированные демо-кабинеты и
метрики (флаг `is_mock=True`). Без флага — честное «данных пока нет», не выдумка.
Моки не пишутся в БД (§7): синтез на лету, seed по account_id для стабильности.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from config.settings import get_settings
from db.repositories import count_clients, list_cabinet_campaigns
from sqlalchemy.ext.asyncio import AsyncSession

from services.analytics import PeriodKind, campaign_metrics, combine, resolve_period
from services.launch_service import uncertain_reference
from services.mock_gate import mock_enabled

# Вместо внутренней пометки `uncertain-…`, которая остаётся только ключом запроса.
_UNCONFIRMED_NAME = "Кампания не подтверждена VK"

Period = Literal["all", "month", "week"]

_PERIOD_DAYS: dict[Period, int | None] = {"all": None, "month": 30, "week": 7}
_ANALYTICS_PERIOD: dict[Period, PeriodKind] = {"all": "all", "month": "30d", "week": "7d"}


@dataclass(frozen=True, slots=True)
class CabinetView:
    """Карточка кабинета для списка."""

    id: str
    name: str
    status: str
    launched_at: datetime
    is_mock: bool


@dataclass(frozen=True, slots=True)
class StatsView:
    """Метрики кабинета за период + производные."""

    cabinet_id: str
    period: Period
    shows: float
    clicks: float
    spent: float
    results: float
    is_mock: bool
    # `False` — данных нет, нули выше не измерены. `incomplete` — «неполные данные».
    has_data: bool = True
    incomplete: bool = False

    @property
    def ctr(self) -> float:
        return round(self.clicks / self.shows * 100, 2) if self.shows else 0.0

    @property
    def cpc(self) -> float:
        return round(self.spent / self.clicks, 2) if self.clicks else 0.0

    @property
    def cpl(self) -> float:
        return round(self.spent / self.results, 2) if self.results else 0.0


# --- Детерминированные моки (стабильны в пределах account_id) ---------------

_MOCK_CABINETS = [
    ("demo-1", "Кофейня «Тёплый угол»", "active"),
    ("demo-2", "Автосервис «Гараж 24»", "active"),
    ("demo-3", "Студия йоги «Вдох»", "paused"),
]


def _mock_launched_at(index: int, now: datetime) -> datetime:
    """Даты запуска демо-кабинетов — раскиданы в прошлом для правдоподобия периодов."""
    return now - timedelta(days=45 - index * 15)


def _mock_metrics(cabinet_id: str, period: Period) -> dict[str, float]:
    """Правдоподобные метрики, зависящие от кабинета и периода (без случайности)."""
    seed = sum(ord(c) for c in cabinet_id)
    days = _PERIOD_DAYS[period] or 45
    shows = float(seed * days * 12)
    clicks = round(shows * 0.021, 0)
    spent = round(clicks * 14.5, 0)
    results = round(clicks * 0.11, 0)
    return {"shows": shows, "clicks": clicks, "spent": spent, "results": results}


async def _gate_open(
    session: AsyncSession, account_id: int, *, real_count: int, now: datetime
) -> bool:
    settings = get_settings()
    clients = await count_clients(session, account_id)
    return mock_enabled(
        real_count=real_count,
        clients_count=clients,
        mock_until=settings.mock_until,
        mock_max_clients=settings.mock_max_clients,
        mock_stats_enabled=settings.mock_stats_enabled,
        now=now,
    )


async def list_cabinets(
    session: AsyncSession,
    account_id: int,
    *,
    now: datetime | None = None,
) -> list[CabinetView]:
    """Список кабинетов: реальные (из кампаний) или демо, пока открыт мок-гейт.

    Источник — заведённые кампании (`list_cabinet_campaigns`), а не история срезов
    `Stat`: срез появляется только после первого синка и переживает удаление
    кампании (см. `db.repositories.delete_campaign_row`), из-за чего кабинет по
    срезам то не показывался сразу после запуска, то продолжал висеть призраком
    после удаления.
    """
    now = now or datetime.now(UTC)
    campaigns = await list_cabinet_campaigns(session, account_id)
    if campaigns:
        return [
            CabinetView(
                id=campaign.external_id or "",
                name=(
                    campaign.external_id or ""
                    if uncertain_reference(campaign) is None
                    else _UNCONFIRMED_NAME
                ),
                status=campaign.status,
                launched_at=campaign.launched_at or campaign.created_at,
                is_mock=False,
            )
            for campaign in campaigns
        ]
    if not await _gate_open(session, account_id, real_count=len(campaigns), now=now):
        return []
    return [
        CabinetView(
            id=cid,
            name=name,
            status=status,
            launched_at=_mock_launched_at(i, now),
            is_mock=True,
        )
        for i, (cid, name, status) in enumerate(_MOCK_CABINETS)
    ]


async def cabinet_stats(
    session: AsyncSession,
    account_id: int,
    cabinet_id: str,
    period: Period,
    *,
    now: datetime | None = None,
) -> StatsView:
    """Метрики кабинета за период: реальные агрегаты или демо (пока гейт открыт)."""
    now = now or datetime.now(UTC)
    campaigns = await list_cabinet_campaigns(session, account_id)
    own = [campaign for campaign in campaigns if campaign.external_id == cabinet_id]
    measured = await campaign_metrics(
        session, account_id, own, resolve_period(_ANALYTICS_PERIOD[period], now=now)
    )
    total = combine(measured.values())
    metrics = total.metrics
    if metrics is not None:
        return StatsView(
            cabinet_id=cabinet_id,
            period=period,
            shows=metrics.shows,
            clicks=metrics.clicks,
            spent=float(metrics.spent),
            results=metrics.results,
            is_mock=False,
            incomplete=total.incomplete,
        )

    if await _gate_open(session, account_id, real_count=len(campaigns), now=now):
        return StatsView(
            cabinet_id=cabinet_id,
            period=period,
            is_mock=True,
            has_data=True,
            incomplete=False,
            **_mock_metrics(cabinet_id, period),
        )
    return StatsView(
        cabinet_id=cabinet_id,
        period=period,
        shows=0.0,
        clicks=0.0,
        spent=0.0,
        results=0.0,
        is_mock=False,
        has_data=False,
        incomplete=total.incomplete,
    )
