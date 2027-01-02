"""Аналитика и скидки: панель управления (`/admin/...`) и внутренние маршруты бота.

Маршруты описаны один раз в `_shared` и подключены к обоим роутерам, поэтому бот и
панель не могут разойтись. Расчёт в `services.analytics`, он же у личного кабинета
(`cabinet_analytics.py`).
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, NoReturn

from db.models import Discount
from db.session import get_session
from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel
from services import discounts as discount_service
from services.analytics import (
    AnalyticsError,
    AnalyticsReport,
    Comparison,
    Measured,
    Metrics,
    PeriodKind,
    build_report,
    resolve_period,
)
from sqlalchemy.ext.asyncio import AsyncSession

from core.api.v1.admin import require_admin

DEFAULT_ACCOUNT_ID = 1
# Больше в столбец `id` не помещается: PostgreSQL ответил бы ошибкой, а не «не найдено».
MAX_ID = 2**31 - 1

Session = Annotated[AsyncSession, Depends(get_session)]
PeriodQuery = Annotated[PeriodKind, Query()]
FromQuery = Annotated[date | None, Query(alias="from")]
ToQuery = Annotated[date | None, Query(alias="to")]
IdQuery = Annotated[int | None, Query(ge=1, le=MAX_ID)]
IdPath = Annotated[int, Path(ge=1, le=MAX_ID)]

_shared = APIRouter()
admin_router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)])
internal_router = APIRouter(tags=["analytics"])


class MetricsOut(BaseModel):
    """`ctr` и `cost_per_result` пустые, когда делить не на что."""

    spent: float
    shows: int
    clicks: int
    results: int
    ctr: float | None
    cost_per_result: float | None


class MeasuredOut(BaseModel):
    """`metrics=null` — «Пока нет данных». `incomplete` — «неполные данные»."""

    has_data: bool
    incomplete: bool
    metrics: MetricsOut | None


class PointOut(BaseModel):
    """День графика. Пустые значения — за этот день данных нет."""

    date: date
    spent: float | None = None
    shows: int | None = None
    clicks: int | None = None
    results: int | None = None


class ChangeOut(BaseModel):
    """Изменение к прошлому периоду в процентах, `null` — сравнить не с чем."""

    spent: float | None
    shows: float | None
    clicks: float | None
    results: float | None
    ctr: float | None
    cost_per_result: float | None


class ComparisonOut(BaseModel):
    date_from: date
    date_to: date
    metrics: MetricsOut
    change_percent: ChangeOut


class CampaignLineOut(MeasuredOut):
    campaign_id: int
    title: str
    status: str
    status_title: str


class OperatorCampaignLineOut(CampaignLineOut):
    client_id: int | None
    client_name: str


class ClientLineOut(MeasuredOut):
    client_id: int | None
    client_name: str


class BalanceOut(BaseModel):
    """Остаток на момент последней удачной проверки. `checked_at=null` — время неизвестно."""

    ad_account_id: int
    external_id: str
    balance_rub: str | None
    checked_at: datetime | None


class OperatorBalanceOut(BalanceOut):
    title: str


class AnalyticsBase(MeasuredOut):
    """Общая часть ответа. `date_from=null` — период «всё время»."""

    period: PeriodKind
    date_from: date | None
    date_to: date
    points: list[PointOut]
    comparison: ComparisonOut | None


class AnalyticsOut(AnalyticsBase):
    clients: list[ClientLineOut]
    campaigns: list[OperatorCampaignLineOut]
    ad_accounts: list[OperatorBalanceOut]


class DiscountOut(BaseModel):
    """Скидка на один месяц (`month`: `ГГГГ-ММ`). `status`: `pending` или `applied`."""

    id: int
    percent: int
    month: str
    status: str
    status_title: str
    applied_at: datetime | None


class DiscountsOut(BaseModel):
    items: list[DiscountOut]


def _metrics_out(metrics: Metrics) -> MetricsOut:
    return MetricsOut(
        spent=float(metrics.spent),
        shows=metrics.shows,
        clicks=metrics.clicks,
        results=metrics.results,
        ctr=metrics.ctr,
        cost_per_result=metrics.cost_per_result,
    )


def measured_out(measured: Measured) -> MeasuredOut:
    return MeasuredOut(
        has_data=measured.metrics is not None,
        incomplete=measured.incomplete,
        metrics=_metrics_out(measured.metrics) if measured.metrics is not None else None,
    )


def _comparison_out(comparison: Comparison) -> ComparisonOut:
    # У прошлого периода начало есть всегда: для «всё время» сравнения нет.
    assert comparison.period.start is not None
    return ComparisonOut(
        date_from=comparison.period.start,
        date_to=comparison.period.end,
        metrics=_metrics_out(comparison.metrics),
        change_percent=ChangeOut(**comparison.change_percent),
    )


def base_out(kind: PeriodKind, report: AnalyticsReport) -> AnalyticsBase:
    """Итог, график и сравнение: одинаковы во всех трёх каналах."""
    return AnalyticsBase(
        **dict(measured_out(report.total)),
        period=kind,
        date_from=report.period.start,
        date_to=report.period.end,
        points=[
            PointOut(date=point.day)
            if point.metrics is None
            else PointOut(
                date=point.day,
                spent=float(point.metrics.spent),
                shows=point.metrics.shows,
                clicks=point.metrics.clicks,
                results=point.metrics.results,
            )
            for point in report.points
        ],
        comparison=_comparison_out(report.comparison) if report.comparison else None,
    )


def raise_analytics_error(exc: AnalyticsError) -> NoReturn:
    raise HTTPException(404 if exc.code.endswith("_not_found") else 422, exc.code) from exc


def discount_out(row: Discount) -> DiscountOut:
    return DiscountOut(
        id=row.id,
        percent=row.percent,
        month=row.month,
        status=row.status,
        status_title=discount_service.STATUS_TITLES.get(row.status, row.status),
        applied_at=row.applied_at,
    )


@_shared.get("/analytics")
async def get_analytics(
    session: Session,
    period: PeriodQuery = "7d",
    date_from: FromQuery = None,
    date_to: ToQuery = None,
    client_id: IdQuery = None,
    campaign_id: IdQuery = None,
) -> AnalyticsOut:
    """Аналитика по всем, по клиенту или по кампании. `from` и `to` нужны для `custom`."""
    try:
        report = await build_report(
            session,
            DEFAULT_ACCOUNT_ID,
            resolve_period(period, date_from, date_to),
            client_id=client_id,
            campaign_id=campaign_id,
        )
    except AnalyticsError as exc:
        raise_analytics_error(exc)
    return AnalyticsOut(
        **dict(base_out(period, report)),
        clients=[
            ClientLineOut(
                **dict(measured_out(line.measured)),
                client_id=line.client_id,
                client_name=line.client_name,
            )
            for line in report.clients
        ],
        campaigns=[
            OperatorCampaignLineOut(
                **dict(measured_out(line.measured)),
                campaign_id=line.campaign_id,
                title=line.title,
                status=line.status,
                status_title=line.status_title,
                client_id=line.client_id,
                client_name=line.client_name,
            )
            for line in report.campaigns
        ],
        ad_accounts=[
            OperatorBalanceOut(
                ad_account_id=row.ad_account_id,
                external_id=row.external_id,
                balance_rub=row.balance_rub,
                checked_at=row.checked_at,
                title=row.title,
            )
            for row in report.ad_accounts
        ],
    )


@_shared.get("/clients/{client_id}/discounts")
async def get_client_discounts(client_id: IdPath, session: Session) -> DiscountsOut:
    """Скидки клиента за приведённых им людей, новые сверху."""
    rows = await discount_service.list_discounts(session, DEFAULT_ACCOUNT_ID, client_id)
    if rows is None:
        raise HTTPException(404, "client_not_found")
    return DiscountsOut(items=[discount_out(row) for row in rows])


async def _mark_discount(session: AsyncSession, discount_id: int, applied: bool) -> DiscountOut:
    row = await discount_service.set_discount_applied(
        session, DEFAULT_ACCOUNT_ID, discount_id, applied
    )
    if row is None:
        raise HTTPException(404, "discount_not_found")
    await session.commit()
    return discount_out(row)


@_shared.post("/discounts/{discount_id}/apply")
async def apply_discount(discount_id: IdPath, session: Session) -> DiscountOut:
    """Отметить скидку применённой. Повтор дату не меняет."""
    return await _mark_discount(session, discount_id, True)


@_shared.post("/discounts/{discount_id}/unapply")
async def unapply_discount(discount_id: IdPath, session: Session) -> DiscountOut:
    """Снять отметку: скидка снова ждёт."""
    return await _mark_discount(session, discount_id, False)


admin_router.include_router(_shared)
internal_router.include_router(_shared)
