"""Внутренний API кампаний (`/api/v1/campaigns`) — операторские операции.

Тонкий роутер: вся логика (поиск по тенанту, выбор канала, вызов площадки,
смена статуса) — в `services/launch_service`. SQL здесь нет (CLAUDE.md §1.3).
Снаружи путь закрыт на ingress (`infra/Caddyfile`), как соседние операторские
ресурсы: бот ходит в ядро внутри compose-сети, минуя Caddy.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal

from db.session import get_session
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from services.launch_service import (
    CampaignStartError,
    CampaignStopError,
    campaign_start_preview,
    start_campaign,
    stop_campaign,
    stop_outcome,
)
from sqlalchemy.ext.asyncio import AsyncSession

from core.api.v1.admin_data import (
    CAMPAIGNS_PER_PAGE,
    CampaignsOut,
    CampaignStatus,
    campaigns_response,
)
from core.api.v1.briefs import Id

router = APIRouter(prefix="/campaigns", tags=["campaigns"])

DEFAULT_ACCOUNT_ID = 1


class CampaignStopOut(BaseModel):
    campaign_id: int
    status: str
    # `None` — кампании не было на площадке (заглушка/сбой при создании): статус
    # сменили у себя, но останавливать во внешней системе было нечего.
    external_id: str | None = None
    # Что произошло на деле: `external_id` этого не говорит.
    outcome: Literal["stopped", "not_found_in_vk", "never_created"]
    message: str


class CampaignStartOut(BaseModel):
    campaign_id: int
    status: str
    external_id: str


class CampaignStartPreviewOut(BaseModel):
    """Экран подтверждения перед включением показов (spec 2027-01-02, У1)."""

    model_config = ConfigDict(from_attributes=True)

    campaign_id: int
    name: str
    status: str
    daily_budget_rub: float | None
    term_days: int | None
    end_date: date | None
    ad_account_id: int | None
    ad_account_title: str | None
    ad_account_external_id: str | None
    can_start: bool
    blocker_code: str | None
    blocker_message: str | None


async def start_preview_response(
    session: AsyncSession, campaign_id: int
) -> CampaignStartPreviewOut:
    """Бюджет, срок и кабинет кампании — общая часть для бота и веб-админки."""
    preview = await campaign_start_preview(session, DEFAULT_ACCOUNT_ID, campaign_id)
    if preview is None:
        raise HTTPException(status_code=404, detail="campaign_not_found")
    return CampaignStartPreviewOut.model_validate(preview)


async def start_campaign_response(session: AsyncSession, campaign_id: int) -> CampaignStartOut:
    """Включить показы — общая часть для бота и веб-админки.

    Отказ: `detail = {code, message}`; 502 — ошибка площадки, 409 — включить нельзя.
    """
    try:
        campaign = await start_campaign(session, DEFAULT_ACCOUNT_ID, campaign_id)
    except CampaignStartError as exc:
        # При оборванном включении сервис уже записал честный статус.
        await session.commit()
        status_code = 502 if exc.code in ("platform_error", "start_uncertain") else 409
        raise HTTPException(
            status_code=status_code, detail={"code": exc.code, "message": exc.message}
        ) from exc
    if campaign is None:
        raise HTTPException(status_code=404, detail="campaign_not_found")
    await session.commit()
    return CampaignStartOut(
        campaign_id=campaign.id, status=campaign.status, external_id=campaign.external_id or ""
    )


async def stop_campaign_response(session: AsyncSession, campaign_id: int) -> CampaignStopOut:
    """Остановить кампанию на площадке и зафиксировать статус `stopped`.

    Общая часть для операторского эндпоинта и веб-админки. Отказ: 502 и
    `detail = {code: "campaign_stop_failed", message}`.
    """
    try:
        campaign = await stop_campaign(session, DEFAULT_ACCOUNT_ID, campaign_id)
    except CampaignStopError as exc:
        # Найденный в VK номер неподтверждённой кампании терять нельзя.
        await session.commit()
        raise HTTPException(
            status_code=502, detail={"code": "campaign_stop_failed", "message": str(exc)}
        ) from exc
    if campaign is None:
        raise HTTPException(status_code=404, detail="campaign_not_found")
    await session.commit()
    outcome, message = stop_outcome(campaign)
    return CampaignStopOut(
        campaign_id=campaign.id,
        status=campaign.status,
        external_id=None if outcome == "not_found_in_vk" else campaign.external_id,
        outcome=outcome,
        message=message,
    )


@router.get("")
async def campaigns(
    session: Annotated[AsyncSession, Depends(get_session)],
    client_id: Id | None = None,
    status: Annotated[list[CampaignStatus] | None, Query()] = None,
    page: Annotated[int, Query(ge=1, le=100_000)] = 1,
    per_page: Annotated[int, Query(ge=1, le=100)] = CAMPAIGNS_PER_PAGE,
) -> CampaignsOut:
    """Страница кампаний для бота, свежие первыми."""
    return await campaigns_response(session, client_id, status, page, per_page)


@router.post("/{campaign_id}/stop")
async def stop(
    campaign_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> CampaignStopOut:
    """Остановить кампанию на площадке и зафиксировать статус `stopped`."""
    return await stop_campaign_response(session, campaign_id)


@router.get("/{campaign_id}/start-preview")
async def start_preview(
    campaign_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> CampaignStartPreviewOut:
    """Что показать оператору перед включением показов. Только чтение."""
    return await start_preview_response(session, campaign_id)


@router.post("/{campaign_id}/start")
async def start(
    campaign_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> CampaignStartOut:
    """Включить показы кампании на площадке."""
    return await start_campaign_response(session, campaign_id)
