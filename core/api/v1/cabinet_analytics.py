"""Аналитика и скидки в личном кабинете клиента (D016, D025). Только чтение.

Клиент берётся из сессии или ссылки, номер клиента в запросе не принимается. Расчёт
тот же, что у оператора (`services.analytics`).
"""

from __future__ import annotations

from datetime import date
from typing import Annotated

from config.settings import get_settings
from db.models import Client
from fastapi import APIRouter, Cookie, Depends, Query
from services.analytics import AnalyticsError, build_report, resolve_period
from services.discounts import list_discounts

from core.api.v1.analytics import (
    AnalyticsBase,
    BalanceOut,
    CampaignLineOut,
    DiscountsOut,
    FromQuery,
    IdQuery,
    PeriodQuery,
    Session,
    ToQuery,
    base_out,
    discount_out,
    measured_out,
    raise_analytics_error,
)
from core.api.v1.cabinet import _SESSION_COOKIE, DEFAULT_ACCOUNT_ID, _authenticated_client

router = APIRouter(prefix="/cabinet", tags=["cabinet"])


class ClientCampaignLineOut(CampaignLineOut):
    # Цель у нескольких кампаний бывает одна, клиент различает их по дате начала.
    started_on: date


class ClientAnalyticsOut(AnalyticsBase):
    campaigns: list[ClientCampaignLineOut]
    ad_accounts: list[BalanceOut]


async def _current_client(
    session: Session,
    token: Annotated[str | None, Query()] = None,
    session_cookie: Annotated[str | None, Cookie(alias=_SESSION_COOKIE)] = None,
) -> Client:
    secret = get_settings().secret_key.get_secret_value()
    return await _authenticated_client(session, secret, session_cookie, token)


CurrentClient = Annotated[Client, Depends(_current_client)]


@router.get("/analytics")
async def get_own_analytics(
    session: Session,
    client: CurrentClient,
    period: PeriodQuery = "7d",
    date_from: FromQuery = None,
    date_to: ToQuery = None,
    campaign_id: IdQuery = None,
) -> ClientAnalyticsOut:
    """Расход и результаты своей рекламы. Чужая кампания — 404."""
    try:
        report = await build_report(
            session,
            DEFAULT_ACCOUNT_ID,
            resolve_period(period, date_from, date_to),
            client_id=client.id,
            campaign_id=campaign_id,
        )
    except AnalyticsError as exc:
        raise_analytics_error(exc)
    return ClientAnalyticsOut(
        **dict(base_out(period, report)),
        campaigns=[
            ClientCampaignLineOut(
                **dict(measured_out(line.measured)),
                campaign_id=line.campaign_id,
                # Рабочее название кампании оператор пишет для себя, клиенту — цель.
                title=line.goal,
                status=line.status,
                status_title=line.status_title,
                started_on=line.started_on,
            )
            for line in report.campaigns
        ],
        ad_accounts=[
            BalanceOut(
                ad_account_id=row.ad_account_id,
                external_id=row.external_id,
                balance_rub=row.balance_rub,
                checked_at=row.checked_at,
            )
            for row in report.ad_accounts
        ],
    )


@router.get("/discounts")
async def get_own_discounts(session: Session, client: CurrentClient) -> DiscountsOut:
    """Свои скидки за приведённых людей: размер, месяц, «ждёт» или «применена»."""
    rows = await list_discounts(session, DEFAULT_ACCOUNT_ID, client.id)
    return DiscountsOut(items=[discount_out(row) for row in rows or []])
