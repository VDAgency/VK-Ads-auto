"""Аналитика рекламы: один расчёт для бота, панели и личного кабинета (spec §10, У14).

`Stat` хранит накопленный итог кампании на момент среза. Значение за период — разность
последнего среза периода и последнего среза до его начала, отрицательная равна нулю.
Сутки московские. Демо-цифр здесь нет: они живут только в `services.cabinet_stats`.

Деньги считаются в `Decimal`: каждый срез округляется до копейки при чтении, дальше
только сложение и вычитание, поэтому строки разбивки и дни всегда сходятся с итогом.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from db.clients import list_own_ad_accounts
from db.models import AdAccount, Campaign, Stat
from db.repositories import (
    get_ad_account,
    get_campaign,
    get_client,
    list_ad_accounts,
    list_cabinet_campaigns,
    list_client_campaigns,
)
from db.stats import (
    get_clients_by_ids,
    list_daily_snapshots,
    list_ids_with_later_snapshots,
)
from sqlalchemy.ext.asyncio import AsyncSession

from services.ad_accounts import HEALTH_HEALTHY
from services.brief_parser import TargetType
from services.campaign_status import STOPPED
from services.clients import display_name
from services.daily_digest import MOSCOW_TZ, _campaign_title
from services.goals import target_title
from services.launch_service import _is_stub_campaign, uncertain_reference

PeriodKind = Literal["7d", "30d", "all", "custom"]

MAX_PERIOD_DAYS = 366
# Раньше рекламы в системе не было. Заодно далёкие даты не переполняют вычитание.
_EARLIEST = date(2020, 1, 1)
_PERIOD_DAYS = {"7d": 7, "30d": 30}
_KOPECK = Decimal("0.01")

# Статус кампании словами. Женский род: «кампания».
STATUS_TITLES: dict[str, str] = {
    "prepared": "подготовлена",
    "launched": "запущена",
    "moderation": "на модерации",
    "stopped": "остановлена",
    "failed": "ошибка запуска",
}

# У старых кампаний цель в `spec_json` не сохранена.
_UNKNOWN_GOAL_TITLE = "Реклама"
_NO_CLIENT_TITLE = "Без клиента"


class AnalyticsError(Exception):
    """`code`: `client_not_found`, `campaign_not_found`, `invalid_period`, `period_too_long`."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class Metrics:
    spent: Decimal = Decimal(0)
    shows: int = 0
    clicks: int = 0
    results: int = 0

    def __add__(self, other: Metrics) -> Metrics:
        return Metrics(
            self.spent + other.spent,
            self.shows + other.shows,
            self.clicks + other.clicks,
            self.results + other.results,
        )

    def since(self, base: Metrics) -> Metrics:
        """Прирост от `base`. Площадка пересчитала итог вниз — ноль, а не минус."""
        return Metrics(
            max(self.spent - base.spent, Decimal(0)),
            max(self.shows - base.shows, 0),
            max(self.clicks - base.clicks, 0),
            max(self.results - base.results, 0),
        )

    def lowest(self, other: Metrics) -> Metrics:
        return Metrics(
            min(self.spent, other.spent),
            min(self.shows, other.shows),
            min(self.clicks, other.clicks),
            min(self.results, other.results),
        )

    @property
    def ctr(self) -> float | None:
        """Процент кликов от показов. Показов нет — считать не от чего."""
        return round(self.clicks / self.shows * 100, 2) if self.shows else None

    @property
    def cost_per_result(self) -> float | None:
        if not self.results:
            return None
        return float((self.spent / self.results).quantize(_KOPECK, ROUND_HALF_UP))


@dataclass(frozen=True, slots=True)
class Period:
    """Московские сутки, обе границы включены. `start=None` — всё время."""

    start: date | None
    end: date

    def previous(self) -> Period | None:
        """Такой же по длине период прямо перед этим. У «всё время» его нет."""
        if self.start is None:
            return None
        before = self.start - timedelta(days=1)
        return Period(before - (self.end - self.start), before)


@dataclass(frozen=True, slots=True)
class Measured:
    """Метрики за период. `metrics=None` — данных нет. `incomplete` — «неполные данные»."""

    metrics: Metrics | None = None
    daily: Mapping[date, Metrics] = field(default_factory=dict)
    incomplete: bool = False


@dataclass(frozen=True, slots=True)
class DayPoint:
    day: date
    metrics: Metrics | None


@dataclass(frozen=True, slots=True)
class Comparison:
    """Предыдущий период и изменение к нему в процентах (`None` — раньше был ноль)."""

    period: Period
    metrics: Metrics
    change_percent: dict[str, float | None]


@dataclass(frozen=True, slots=True)
class CampaignLine:
    campaign_id: int
    title: str
    goal: str
    status: str
    status_title: str
    started_on: date
    client_id: int | None
    client_name: str
    measured: Measured


@dataclass(frozen=True, slots=True)
class ClientLine:
    client_id: int | None
    client_name: str
    measured: Measured


@dataclass(frozen=True, slots=True)
class AccountBalance:
    """`checked_at=None` — последняя проверка не удалась, время остатка неизвестно."""

    ad_account_id: int
    title: str
    external_id: str
    balance_rub: str | None
    checked_at: datetime | None


@dataclass(frozen=True, slots=True)
class AnalyticsReport:
    period: Period
    total: Measured
    points: list[DayPoint]
    comparison: Comparison | None
    clients: list[ClientLine]
    campaigns: list[CampaignLine]
    ad_accounts: list[AccountBalance]


def goal_title(campaign: Campaign) -> str:
    """Цель кампании по-русски (`spec_json['object_kind']`, значение `TargetType`)."""
    kind = (campaign.spec_json or {}).get("object_kind")
    try:
        TargetType(kind)
    except ValueError:
        return _UNKNOWN_GOAL_TITLE
    return target_title(str(kind))


def _aware(moment: datetime) -> datetime:
    """SQLite теряет часовой пояс, хранится всегда UTC."""
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def _moscow_day(moment: datetime) -> date:
    return _aware(moment).astimezone(MOSCOW_TZ).date()


def _day_start(day: date) -> datetime:
    """Начало московских суток в UTC."""
    return datetime.combine(day, time.min, MOSCOW_TZ).astimezone(UTC)


def resolve_period(
    kind: PeriodKind,
    date_from: date | None = None,
    date_to: date | None = None,
    *,
    now: datetime | None = None,
) -> Period:
    """Границы периода. Сегодняшний день входит, конец в будущем сдвигается на сегодня."""
    today = _moscow_day(now or datetime.now(UTC))
    if kind == "all":
        return Period(None, today)
    if kind != "custom":
        return Period(today - timedelta(days=_PERIOD_DAYS[kind] - 1), today)
    if date_from is None or date_to is None or date_from < _EARLIEST:
        raise AnalyticsError("invalid_period")
    end = min(date_to, today)
    if date_from > end:
        raise AnalyticsError("invalid_period")
    if (end - date_from).days >= MAX_PERIOD_DAYS:
        raise AnalyticsError("period_too_long")
    return Period(date_from, end)


def _is_counted(campaign: Campaign) -> bool:
    """Кампания есть в VK. Заглушки и неподтверждённые в аналитику не входят."""
    return (
        bool(campaign.external_id)
        and not _is_stub_campaign(campaign)
        and uncertain_reference(campaign) is None
    )


def _metrics(row: Stat) -> Metrics:
    return Metrics(
        Decimal(str(row.spent)).quantize(_KOPECK, ROUND_HALF_UP),
        round(row.shows),
        round(row.clicks),
        round(row.results),
    )


@dataclass(frozen=True, slots=True)
class _Snapshots:
    """Срезы по номеру кампании. `later` — у кого есть срезы после загруженного отрезка."""

    rows: Mapping[str, Sequence[tuple[date, Metrics]]]
    later: Collection[str]

    def of(self, campaign: Campaign) -> Sequence[tuple[date, Metrics]]:
        return self.rows.get(campaign.external_id or "", ())


async def _load(
    session: AsyncSession, account_id: int, campaigns: Sequence[Campaign], period: Period
) -> _Snapshots:
    until = _day_start(period.end + timedelta(days=1))
    rows = await list_daily_snapshots(
        session,
        account_id,
        {campaign.external_id for campaign in campaigns if campaign.external_id},
        since=_day_start(period.start) if period.start else None,
        until=until,
    )
    snapshots: dict[str, list[tuple[date, Metrics]]] = {}
    for row in rows:
        snapshots.setdefault(row.campaign_id, []).append(
            (_moscow_day(row.captured_at), _metrics(row))
        )
    # Нужно только остановленным: см. `_measure`.
    stopped = {c.external_id for c in campaigns if c.external_id and c.status == STOPPED}
    later = await list_ids_with_later_snapshots(session, account_id, stopped, until)
    return _Snapshots(snapshots, later)


def _started_since(campaign: Campaign, start: date) -> bool:
    moments = (campaign.launched_at, campaign.created_at)
    return any(moment is not None and _moscow_day(moment) >= start for moment in moments)


def _measure(campaign: Campaign, snapshots: _Snapshots, period: Period) -> Measured:
    """Прирост одной кампании за период и по дням."""
    rows = snapshots.of(campaign)
    inside = [row for row in rows if (period.start or date.min) <= row[0] <= period.end]
    before = [row for row in rows if period.start is not None and row[0] < period.start]
    if not inside:
        # Остановлена ещё до периода — честный ноль. У идущей пропуск значит сбой синка.
        # Срезы после периода есть — тогда она ещё шла, а остановили её позже.
        alive_later = campaign.external_id in snapshots.later or len(rows) > len(before)
        if before and campaign.status == STOPPED and not alive_later:
            return Measured(Metrics())
        return Measured()
    incomplete = False
    if before:
        base = before[-1][1]
    elif period.start is None or _started_since(campaign, period.start):
        base = Metrics()
    else:
        # Сколько накопилось до начала, неизвестно. Считаем от первого дня со срезом:
        # от нуля в период попал бы расход за всю прошлую жизнь кампании.
        incomplete = True
        base = inside.pop(0)[1]
        if not inside:
            return Measured(incomplete=True)

    totals = [metrics.since(base) for _, metrics in inside]
    # Итог площадки мог упасть и вырасти снова. Такое падение вычитаем из прошлых дней,
    # иначе сумма по дням превысила бы значение за период.
    for index in range(len(totals) - 2, -1, -1):
        totals[index] = totals[index].lowest(totals[index + 1])
    daily: dict[date, Metrics] = {}
    previous = Metrics()
    for (day, _), total in zip(inside, totals, strict=True):
        daily[day] = total.since(previous)
        previous = total
    return Measured(previous, daily, incomplete)


def combine(parts: Iterable[Measured]) -> Measured:
    """Сложить кампании. Без данных ни по одной остаётся «нет данных», а не ноль."""
    total: Metrics | None = None
    daily: dict[date, Metrics] = {}
    incomplete = False
    for part in parts:
        incomplete = incomplete or part.incomplete
        if part.metrics is not None:
            total = (total or Metrics()) + part.metrics
        for day, metrics in part.daily.items():
            daily[day] = daily.get(day, Metrics()) + metrics
    return Measured(total, daily, incomplete)


async def campaign_metrics(
    session: AsyncSession, account_id: int, campaigns: Iterable[Campaign], period: Period
) -> dict[int, Measured]:
    """Метрики кампаний за период одним запросом: `Campaign.id` → метрики.

    Заглушек и неподтверждённых кампаний в ответе нет.
    """
    counted = [campaign for campaign in campaigns if _is_counted(campaign)]
    snapshots = await _load(session, account_id, counted, period)
    return {campaign.id: _measure(campaign, snapshots, period) for campaign in counted}


def _change(current: float | Decimal | None, before: float | Decimal | None) -> float | None:
    if current is None or not before:
        return None
    return round((float(current) / float(before) - 1) * 100, 1)


def _compare(current: Measured, before: Measured, period: Period) -> Comparison | None:
    """Сравнение честно, только когда оба периода измерены полностью."""
    now, old = current.metrics, before.metrics
    if now is None or old is None or current.incomplete or before.incomplete:
        return None
    names = ("spent", "shows", "clicks", "results", "ctr", "cost_per_result")
    return Comparison(
        period, old, {name: _change(getattr(now, name), getattr(old, name)) for name in names}
    )


def _has_gap(
    campaign: Campaign, snapshots: _Snapshots, current: Measured, old: Measured, before: Period
) -> bool:
    """Кампания шла в обоих периодах, а измерена в одном.

    Её прирост за два периода лёг бы в один, и сравнение показало бы ложный скачок.
    Новая кампания сюда не попадает: срезов до прошлого периода у неё нет.
    """
    if (current.metrics is None) == (old.metrics is None):
        return False
    rows = snapshots.of(campaign)
    return current.metrics is None or (before.start is not None and rows[0][0] < before.start)


def _points(period: Period, daily: Mapping[date, Metrics]) -> list[DayPoint]:
    start = period.start or min(daily, default=None)
    if start is None:
        return []
    days = (start + timedelta(days=shift) for shift in range((period.end - start).days + 1))
    return [DayPoint(day, daily.get(day)) for day in days]


async def _scope(
    session: AsyncSession, account_id: int, client_id: int | None, campaign_id: int | None
) -> list[Campaign]:
    if client_id is not None and await get_client(session, account_id, client_id) is None:
        raise AnalyticsError("client_not_found")
    if campaign_id is not None:
        campaign = await get_campaign(session, account_id, campaign_id)
        if campaign is None or (client_id is not None and campaign.client_id != client_id):
            raise AnalyticsError("campaign_not_found")
        return [campaign]
    if client_id is not None:
        return await list_client_campaigns(session, account_id, client_id)
    return await list_cabinet_campaigns(session, account_id)


async def _balances(
    session: AsyncSession, account_id: int, client_id: int | None, campaign: Campaign | None
) -> list[AccountBalance]:
    """Остатки по срезу. Клиенту только его кабинеты: общий кабинет оператора не его."""
    rows: Sequence[AdAccount]
    if client_id is not None:
        rows = await list_own_ad_accounts(session, account_id, [client_id])
    elif campaign is not None:
        row = (
            await get_ad_account(session, account_id, campaign.ad_account_id)
            if campaign.ad_account_id is not None
            else None
        )
        rows = [row] if row is not None and row.status == "active" else []
    else:
        rows = await list_ad_accounts(session, account_id)
    return [
        AccountBalance(
            row.id,
            row.title,
            row.external_id,
            row.balance_rub,
            # При неудачной проверке остаток остаётся прежним, а время обновляется.
            row.health_checked_at if row.balance_rub and row.health == HEALTH_HEALTHY else None,
        )
        for row in rows
    ]


def _by_spent(measured: Measured) -> Decimal:
    return measured.metrics.spent if measured.metrics is not None else Decimal(-1)


async def build_report(
    session: AsyncSession,
    account_id: int,
    period: Period,
    *,
    client_id: int | None = None,
    campaign_id: int | None = None,
) -> AnalyticsReport:
    """Собрать аналитику по всем, по клиенту или по кампании. Только чтение."""
    scope = await _scope(session, account_id, client_id, campaign_id)
    campaigns = [campaign for campaign in scope if _is_counted(campaign)]
    before = period.previous()
    # Один запрос на оба периода: срезы текущего начинаются там, где кончился прошлый.
    span = Period(before.start if before else None, period.end)
    snapshots = await _load(session, account_id, campaigns, span)
    measured = {c.id: _measure(c, snapshots, period) for c in campaigns}
    total = combine(measured.values())
    comparison = None
    if before is not None:
        old = {c.id: _measure(c, snapshots, before) for c in campaigns}
        if not any(_has_gap(c, snapshots, measured[c.id], old[c.id], before) for c in campaigns):
            comparison = _compare(total, combine(old.values()), before)

    people = await get_clients_by_ids(
        session, account_id, {c.client_id for c in campaigns if c.client_id is not None}
    )
    names: dict[int | None, str] = {key: display_name(row) for key, row in people.items()}
    lines = [
        CampaignLine(
            campaign_id=campaign.id,
            title=_campaign_title(campaign),
            goal=goal_title(campaign),
            status=campaign.status,
            status_title=STATUS_TITLES.get(campaign.status, campaign.status),
            started_on=_moscow_day(campaign.launched_at or campaign.created_at),
            client_id=campaign.client_id,
            client_name=names.get(campaign.client_id, _NO_CLIENT_TITLE),
            measured=measured[campaign.id],
        )
        for campaign in campaigns
    ]
    groups: dict[int | None, list[Measured]] = {}
    for line in lines:
        groups.setdefault(line.client_id, []).append(line.measured)
    clients = [
        ClientLine(key, names.get(key, _NO_CLIENT_TITLE), combine(parts))
        for key, parts in groups.items()
    ]
    return AnalyticsReport(
        period=period,
        total=total,
        points=_points(period, total.daily),
        comparison=comparison,
        clients=sorted(clients, key=lambda line: _by_spent(line.measured), reverse=True),
        campaigns=sorted(lines, key=lambda line: _by_spent(line.measured), reverse=True),
        ad_accounts=await _balances(
            session, account_id, client_id, scope[0] if campaign_id is not None else None
        ),
    )
