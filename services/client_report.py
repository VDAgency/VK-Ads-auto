"""Мини-отчёт клиента в ответе `GET /cabinet`: его кампании с метриками за всё время.

Считает `services.analytics`, поэтому цифры те же, что в аналитике бота и панели.
Расход, периоды и график клиент видит в `GET /cabinet/analytics` (D016); здесь поля
расхода нет, форма ответа прежняя.
"""

from __future__ import annotations

from dataclasses import dataclass

from db.repositories import list_client_campaigns
from sqlalchemy.ext.asyncio import AsyncSession

from services.analytics import (
    STATUS_TITLES,
    Measured,
    Metrics,
    campaign_metrics,
    goal_title,
    resolve_period,
)
from services.launch_service import uncertain_reference

# Статус кампании → этап анкеты на дорожке кабинета (`STAGES`, web/app/cabinet/page.tsx).
_STAGE_BY_CAMPAIGN: dict[str, str] = {
    "prepared": "prepared",
    "moderation": "prepared",  # площадка ещё проверяет — показов нет
    "launched": "launched",
    "stopped": "stopped",
    "failed": "parsed",
}


@dataclass(frozen=True, slots=True)
class ClientCampaignRow:
    """Одна кампания клиента для мини-отчёта. Расхода здесь нет."""

    external_id: str
    goal: str
    status: str
    shows: float
    clicks: float
    results: float
    # `False` — данных нет, нули выше не измерены. `incomplete` — «неполные данные».
    has_data: bool = True
    incomplete: bool = False

    @property
    def ctr(self) -> float:
        return round(self.clicks / self.shows * 100, 2) if self.shows else 0.0


@dataclass(frozen=True, slots=True)
class ClientReport:
    """Мини-отчёт клиента: его кампании с метриками (без расхода)."""

    campaigns: list[ClientCampaignRow]


async def build_client_report(
    session: AsyncSession, account_id: int, client_id: int
) -> ClientReport:
    """Собрать мини-отчёт клиента: его кампании данного тенанта + метрики без расхода.

    Изоляция клиента и тенанта — на уровне SQL (`list_client_campaigns` скоупит и по
    `account_id`, и по `client_id`), а не постфильтром здесь.
    """
    campaigns = await list_client_campaigns(session, account_id, client_id)
    measured = await campaign_metrics(session, account_id, campaigns, resolve_period("all"))
    rows: list[ClientCampaignRow] = []
    for campaign in campaigns:
        external_id = campaign.external_id
        # Неподтверждённой площадкой кампании для клиента нет: показов может и не быть.
        if not external_id or uncertain_reference(campaign) is not None:
            continue
        part = measured.get(campaign.id, Measured())
        metrics = part.metrics or Metrics()
        rows.append(
            ClientCampaignRow(
                external_id=external_id,
                goal=goal_title(campaign),
                status=STATUS_TITLES.get(campaign.status, campaign.status),
                shows=metrics.shows,
                clicks=metrics.clicks,
                results=metrics.results,
                has_data=part.metrics is not None,
                incomplete=part.incomplete,
            )
        )
    return ClientReport(campaigns=rows)


async def brief_stages(session: AsyncSession, account_id: int, client_id: int) -> dict[int, str]:
    """Этапы анкет клиента, по которым уже есть кампании: `brief_id` → этап дорожки.

    `Brief.status` после приёма не меняется, а `Campaign.status` ведут запуск,
    остановка и синк с площадкой — поэтому этап выводим из кампаний, а не храним
    второй раз. Кампаний у анкеты бывает несколько (повторный запуск): идущая важнее
    всех, затем модерация, иначе решает самая новая.
    """
    by_brief: dict[int, list[str]] = {}
    for campaign in await list_client_campaigns(session, account_id, client_id):
        if uncertain_reference(campaign) is None:
            by_brief.setdefault(campaign.brief_id, []).append(campaign.status)
    stages: dict[int, str] = {}
    for brief_id, statuses in by_brief.items():
        status = next((s for s in ("launched", "moderation") if s in statuses), statuses[-1])
        if status in _STAGE_BY_CAMPAIGN:
            stages[brief_id] = _STAGE_BY_CAMPAIGN[status]
    return stages
