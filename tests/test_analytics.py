"""Аналитика (ЕК-5): расчёт за период, границы суток по Москве, изоляция, три канала."""

from __future__ import annotations

import asyncio
import pkgutil
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from importlib import import_module
from typing import Any

import pytest
import services.cabinet_stats as cabinet_stats_module
from bot import api_client
from config.settings import get_settings
from core.api import v1
from core.api.v1.router import router as v1_router
from core.app import create_app
from db.models import AdAccount, Brief, Campaign, Client, Stat
from httpx import AsyncClient
from services.analytics import (
    AnalyticsError,
    AnalyticsReport,
    Metrics,
    Period,
    build_report,
    resolve_period,
)
from services.cabinet_stats import cabinet_stats, list_cabinets
from services.client_report import build_client_report
from services.daily_digest import MOSCOW_TZ
from services.session_token import generate_session
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession

from tests._clients_db import Maker, database, with_api

# 15 августа, полдень по Москве.
NOW = datetime(2026, 8, 15, 9, 0, tzinfo=UTC)
LONG_AGO = datetime(2026, 1, 1, tzinfo=UTC)
WEEK = resolve_period("7d", now=NOW)  # 9–15 августа


def _utc(day: int, hour: int = 9, minute: int = 0, *, month: int = 8) -> datetime:
    return datetime(2026, month, day, hour, minute, tzinfo=UTC)


async def _campaign(
    session: AsyncSession,
    external_id: str | None,
    snapshots: Sequence[tuple[datetime, float]] = (),
    *,
    client_id: int | None = 1,
    account_id: int = 1,
    launched: datetime | None = LONG_AGO,
    status: str = "launched",
    ad_account_id: int | None = None,
) -> Campaign:
    """Кампания и срезы `(время, расход)`: показы ×100, клики ×10, результаты ×1."""
    if client_id is not None and await session.get(Client, client_id) is None:
        session.add(Client(id=client_id, account_id=account_id, full_name=f"Клиент {client_id}"))
        await session.flush()
    brief = Brief(account_id=account_id, client_id=client_id, variant="individual", payload={})
    session.add(brief)
    await session.flush()
    campaign = Campaign(
        account_id=account_id,
        brief_id=brief.id,
        client_id=client_id,
        ad_account_id=ad_account_id,
        status=status,
        objective="socialengagement",
        external_id=external_id,
        spec_json={"object_kind": "senler", "name": f"Рабочее название {external_id}"},
        created_at=launched or LONG_AGO,
        launched_at=launched,
    )
    session.add(campaign)
    for moment, spent in snapshots:
        session.add(
            Stat(
                account_id=account_id,
                campaign_id=external_id or "",
                captured_at=moment,
                spent=spent,
                shows=int(spent) * 100,
                clicks=int(spent) * 10,
                results=int(spent),
            )
        )
    await session.commit()
    return campaign


def _report(
    *campaigns: dict[str, Any], period: Period = WEEK, **scope: int | None
) -> AnalyticsReport:
    async def main() -> AnalyticsReport:
        async with database() as maker, maker() as session:
            for campaign in campaigns:
                await _campaign(session, **campaign)
            return await build_report(session, 1, period, **scope)

    return asyncio.run(main())


def _spent(report: AnalyticsReport) -> Any:
    """`Decimal` или `None`; тип общий, чтобы сравнивать с целыми."""
    return report.total.metrics.spent if report.total.metrics else None


def _days(report: AnalyticsReport) -> dict[int, int]:
    """Дни графика, где данные есть: число месяца → расход."""
    return {p.day.day: int(p.metrics.spent) for p in report.points if p.metrics is not None}


# --- период ---------------------------------------------------------------------


def test_period_uses_moscow_days() -> None:
    # 21:30 UTC 14-го — уже 15-е по Москве.
    late = datetime(2026, 8, 14, 21, 30, tzinfo=UTC)
    assert resolve_period("7d", now=late) == Period(date(2026, 8, 9), date(2026, 8, 15))
    assert resolve_period("30d", now=late) == Period(date(2026, 7, 17), date(2026, 8, 15))
    assert resolve_period("all", now=late) == Period(None, date(2026, 8, 15))
    assert WEEK.previous() == Period(date(2026, 8, 2), date(2026, 8, 8))
    assert Period(None, date(2026, 8, 15)).previous() is None


def test_custom_period_end_in_future_becomes_today() -> None:
    period = resolve_period("custom", date(2026, 8, 10), date(2026, 8, 16), now=NOW)
    assert period == Period(date(2026, 8, 10), date(2026, 8, 15))


@pytest.mark.parametrize(
    ("start", "end", "code"),
    [
        (None, date(2026, 8, 1), "invalid_period"),
        (date(2026, 8, 1), None, "invalid_period"),
        (date(2026, 8, 2), date(2026, 8, 1), "invalid_period"),
        (date(2026, 8, 16), date(2026, 8, 20), "invalid_period"),
        (date.min, date(1, 1, 2), "invalid_period"),
        (date(2025, 8, 1), date(2026, 8, 2), "period_too_long"),
    ],
)
def test_custom_period_is_validated(start: date | None, end: date | None, code: str) -> None:
    with pytest.raises(AnalyticsError) as caught:
        resolve_period("custom", start, end, now=NOW)
    assert caught.value.code == code


def test_custom_period_of_a_full_year_is_allowed() -> None:
    period = resolve_period("custom", date(2025, 8, 15), date(2026, 8, 15), now=NOW)
    assert period.end - period.start == timedelta(days=365)  # type: ignore[operator]


# --- расчёт ---------------------------------------------------------------------


def test_value_is_last_snapshot_minus_last_before_start() -> None:
    report = _report(
        {
            "external_id": "1",
            "snapshots": [(_utc(7), 50), (_utc(8), 100), (_utc(10), 130), (_utc(12), 175)],
        }
    )
    assert report.total.metrics == Metrics(Decimal("75.00"), 7500, 750, 75)
    assert report.total.metrics.ctr == 10.0
    assert report.total.metrics.cost_per_result == 1.0
    assert report.total.incomplete is False
    assert _days(report) == {10: 30, 12: 45}
    # График на каждый день периода, дни без срезов пустые, а не нулевые.
    assert [point.day.day for point in report.points] == [9, 10, 11, 12, 13, 14, 15]


def test_moscow_midnight_splits_the_days() -> None:
    """20:59 UTC — ещё прошлые сутки по Москве, 21:00 UTC — уже новые."""
    report = _report(
        {
            "external_id": "1",
            "snapshots": [
                (_utc(8, 20, 59), 100),  # 8-е, 23:59: до периода
                (_utc(8, 21, 1), 110),  # 9-е, 00:01: первый день периода
                (_utc(9, 20, 59), 120),  # 9-е
                (_utc(9, 21, 1), 150),  # 10-е
                (_utc(15, 20, 59), 160),  # 15-е, последний день
                (_utc(15, 21, 1), 999),  # 16-е: после периода
            ],
        }
    )
    assert _days(report) == {9: 20, 10: 30, 15: 10}
    assert _spent(report) == 60


def test_counter_reset_gives_zero_not_minus() -> None:
    report = _report({"external_id": "1", "snapshots": [(_utc(8), 100), (_utc(10), 40)]})
    assert report.total.metrics == Metrics()
    assert _days(report) == {10: 0}


def test_days_sum_up_to_the_total_after_a_drop_inside_the_period() -> None:
    report = _report(
        {
            "external_id": "1",
            "launched": _utc(9),
            "snapshots": [(_utc(9), 100), (_utc(10), 50), (_utc(11), 120), (_utc(12), 110)],
        }
    )
    assert _spent(report) == 110
    assert _days(report) == {9: 50, 10: 0, 11: 60, 12: 0}


def test_campaign_started_inside_the_period_counts_from_zero() -> None:
    report = _report(
        {"external_id": "1", "launched": _utc(10), "snapshots": [(_utc(10), 20), (_utc(11), 50)]}
    )
    assert (_spent(report), report.total.incomplete) == (50, False)
    assert _days(report) == {10: 20, 11: 30}


def test_started_just_after_moscow_midnight_counts_from_zero() -> None:
    report = _report(
        {"external_id": "1", "launched": _utc(8, 21, 5), "snapshots": [(_utc(8, 22), 20)]}
    )
    assert (_spent(report), report.total.incomplete) == (20, False)


def test_missing_snapshot_before_start_marks_data_incomplete() -> None:
    """Накопленное до начала в период не попадает, но пометка обязательна."""
    report = _report({"external_id": "1", "snapshots": [(_utc(11), 500), (_utc(12), 530)]})
    assert (_spent(report), report.total.incomplete) == (30, True)
    assert _days(report) == {12: 30}


def test_single_snapshot_without_base_is_no_data() -> None:
    report = _report({"external_id": "1", "snapshots": [(_utc(11), 500)]})
    assert (_spent(report), report.total.incomplete) == (None, True)


def test_no_data_is_none_not_zero() -> None:
    no_snapshots = _report({"external_id": "1"})
    assert no_snapshots.total.metrics is None
    assert all(point.metrics is None for point in no_snapshots.points)
    assert no_snapshots.campaigns[0].measured.metrics is None

    only_before = _report({"external_id": "1", "snapshots": [(_utc(5), 100)]})
    assert only_before.total.metrics is None

    empty = _report(period=resolve_period("all", now=NOW))
    assert (empty.total.metrics, empty.points, empty.campaigns) == (None, [], [])


def test_stopped_before_the_period_is_a_real_zero() -> None:
    stopped = {"external_id": "1", "status": "stopped", "snapshots": [(_utc(1), 10), (_utc(5), 50)]}
    report = _report(stopped)
    assert (report.total.metrics, report.total.incomplete) == (Metrics(), False)
    assert report.comparison is not None
    assert report.comparison.change_percent["spent"] == -100.0
    # Без среза до начала о нуле говорить не из чего.
    assert _report({"external_id": "2", "status": "stopped"}).total.metrics is None


def test_stopped_later_than_a_past_period_is_still_no_data() -> None:
    """Срезы после периода есть: тогда кампания ещё жила, и пропуск — сбой, а не ноль."""
    period = resolve_period("custom", date(2026, 8, 3), date(2026, 8, 5), now=NOW)
    rows = [(_utc(1), 10), (_utc(12), 50)]
    report = _report({"external_id": "1", "status": "stopped", "snapshots": rows}, period=period)
    assert report.total.metrics is None
    # Те же срезы до периода, но после него пусто: ноль.
    ended = _report({"external_id": "1", "status": "stopped", "snapshots": rows[:1]}, period=period)
    assert ended.total.metrics == Metrics()


def test_all_time_takes_the_last_total() -> None:
    report = _report(
        {"external_id": "1", "snapshots": [(_utc(11), 500), (_utc(13), 530)]},
        period=resolve_period("all", now=NOW),
    )
    assert (_spent(report), report.total.incomplete, report.comparison) == (530, False, None)
    assert [point.day.day for point in report.points] == [11, 12, 13, 14, 15]
    assert _days(report) == {11: 500, 13: 30}


def test_money_has_no_float_noise() -> None:
    report = _report(
        {"external_id": "1", "snapshots": [(_utc(8), 0.1), (_utc(10), 0.3)]},
        {"external_id": "2", "snapshots": [(_utc(8), 0.1), (_utc(10), 0.2)]},
    )
    assert _spent(report) == Decimal("0.30")
    assert sum(line.measured.metrics.spent for line in report.campaigns if line.measured.metrics)


# --- сравнение ------------------------------------------------------------------


def test_comparison_with_previous_week() -> None:
    report = _report(
        {"external_id": "1", "snapshots": [(_utc(1), 10), (_utc(5), 50), (_utc(12), 110)]}
    )
    assert report.comparison is not None
    assert report.comparison.period == Period(date(2026, 8, 2), date(2026, 8, 8))
    assert report.comparison.metrics.spent == 40
    assert report.comparison.change_percent["spent"] == 50.0
    assert report.comparison.change_percent["cost_per_result"] == 0.0


def test_no_comparison_without_previous_data() -> None:
    started_now = {"external_id": "1", "launched": _utc(10), "snapshots": [(_utc(11), 20)]}
    assert _report(started_now).comparison is None
    incomplete = {"external_id": "2", "snapshots": [(_utc(5), 10), (_utc(7), 20), (_utc(11), 30)]}
    report = _report(incomplete)
    assert (report.total.incomplete, report.comparison) == (False, None)


def test_no_comparison_when_one_campaign_has_a_gap() -> None:
    """Прирост за две недели лёг бы в одну и дал бы ложный скачок."""
    steady = {"external_id": "1", "snapshots": [(_utc(1), 0), (_utc(8), 100), (_utc(15), 200)]}
    gap_before = {"external_id": "2", "snapshots": [(_utc(1), 0), (_utc(15), 1400)]}
    gap_now = {"external_id": "3", "snapshots": [(_utc(1), 0), (_utc(8), 1400)]}
    assert _report(steady, gap_before).comparison is None
    assert _report(steady, gap_now).comparison is None
    # Новая и давно замолчавшая кампании сравнению не мешают.
    new = {"external_id": "4", "launched": _utc(10), "snapshots": [(_utc(11), 20)]}
    silent = {"external_id": "5", "snapshots": [(_utc(1), 7)]}
    comparison = _report(steady, new, silent).comparison
    assert comparison is not None and comparison.change_percent["spent"] == 20.0


def test_change_from_zero_is_none() -> None:
    report = _report(
        {"external_id": "1", "snapshots": [(_utc(1), 10), (_utc(5), 10), (_utc(12), 110)]}
    )
    assert report.comparison is not None
    assert report.comparison.change_percent["spent"] is None


# --- что считается ----------------------------------------------------------------


def test_stub_unconfirmed_and_orphan_rows_never_count(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "mock_stats_enabled", True)
    monkeypatch.setattr(get_settings(), "mock_until", "2999-12-31")
    snapshots = [(_utc(8), 1), (_utc(10), 100)]

    async def main() -> None:
        async with database() as maker, maker() as session:
            # База пуста, демо включено: в прежнем экране оно есть, в аналитике нет.
            assert [c.is_mock for c in await list_cabinets(session, 1)] == [True] * 3
            assert (await build_report(session, 1, WEEK)).total.metrics is None

            for external_id in ("stub-campaign-1", "uncertain-abc", "", None):
                await _campaign(session, external_id, snapshots if external_id else ())
            session.add(Stat(account_id=1, campaign_id="deleted", captured_at=_utc(10), spent=5))
            await session.commit()
            for client_id in (None, 1):
                report = await build_report(session, 1, WEEK, client_id=client_id)
                assert (report.total.metrics, report.campaigns, report.clients) == (None, [], [])

    asyncio.run(main())


def test_breakdown_matches_the_total() -> None:
    def rows(add: int) -> list[tuple[datetime, float]]:
        return [(_utc(8), 100), (_utc(10), 100 + add)]

    report = _report(
        {"external_id": "1", "snapshots": rows(10)},
        {"external_id": "2", "snapshots": rows(20), "status": "stopped"},
        {"external_id": "3", "snapshots": rows(50), "client_id": 2},
        {"external_id": "4", "snapshots": rows(5), "client_id": None},
        {"external_id": "5"},
    )
    assert _spent(report) == 85
    clients = [(c.client_name, c.measured.metrics) for c in report.clients]
    assert [(name, int(m.spent)) for name, m in clients if m] == [
        ("Клиент 2", 50),
        ("Клиент 1", 30),
        ("Без клиента", 5),
    ]
    assert [c.status_title for c in report.campaigns[:2]] == ["запущена", "остановлена"]
    assert report.campaigns[-1].measured.metrics is None


def test_accounts_and_clients_are_isolated() -> None:
    async def main() -> None:
        async with database() as maker, maker() as session:
            rows = [(_utc(8), 100), (_utc(10), 110)]
            mine = await _campaign(session, "1", rows)
            other = await _campaign(session, "2", rows, client_id=2)
            foreign = await _campaign(session, "3", rows, client_id=3, account_id=2)
            # Тот же номер в чужом тенанте в наши цифры не подмешивается.
            session.add(Stat(account_id=2, campaign_id="1", captured_at=_utc(11), spent=9999))
            await session.commit()

            assert _spent(await build_report(session, 1, WEEK)) == 20
            own = await build_report(session, 1, WEEK, client_id=1)
            assert (_spent(own), [c.campaign_id for c in own.campaigns]) == (10, [mine.id])
            assert _spent(await build_report(session, 1, WEEK, campaign_id=other.id)) == 10
            for scope, code in (
                ({"client_id": 1, "campaign_id": other.id}, "campaign_not_found"),
                ({"campaign_id": foreign.id}, "campaign_not_found"),
                ({"client_id": 3}, "client_not_found"),
            ):
                with pytest.raises(AnalyticsError) as caught:
                    await build_report(session, 1, WEEK, **scope)
                assert caught.value.code == code

    asyncio.run(main())


def test_query_count_does_not_grow_with_campaigns() -> None:
    async def count(campaigns: int) -> int:
        async with database() as maker, maker() as session:
            for number in range(campaigns):
                status = "stopped" if number % 2 else "launched"
                await _campaign(session, str(number), [(_utc(8), 1)], status=status)
            seen: list[str] = []
            assert session.bind is not None
            engine = session.bind.engine
            event.listen(
                getattr(engine, "sync_engine", engine),
                "before_cursor_execute",
                lambda *args: seen.append(args[2]),
            )
            await build_report(session, 1, WEEK)
            return len(seen)

    assert asyncio.run(count(2)) == asyncio.run(count(20)) > 0


# --- прежние экраны на том же расчёте -----------------------------------------------


def test_old_screens_show_the_same_numbers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        cabinet_stats_module, "get_settings", lambda: pytest.fail("demo gate must not be asked")
    )

    async def main() -> None:
        async with database() as maker, maker() as session:
            rows = [(_utc(1), 10.1), (_utc(5), 50.2), (_utc(12), 110.3)]
            await _campaign(session, "1", rows)
            for old, new in (("all", "all"), ("month", "30d"), ("week", "7d")):
                view = await cabinet_stats(session, 1, "1", old, now=NOW)  # type: ignore[arg-type]
                period = resolve_period(new, now=NOW)  # type: ignore[arg-type]
                total = (await build_report(session, 1, period)).total.metrics
                assert total is not None
                assert (view.spent, view.shows) == (float(total.spent), total.shows)
            report = await build_client_report(session, 1, 1)
            assert (report.campaigns[0].shows, report.campaigns[0].results) == (11000, 110)

    asyncio.run(main())


def test_old_answers_tell_no_data_from_zero() -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        now = datetime.now(UTC)
        async with maker() as session:
            await _campaign(session, "1")
            await _campaign(session, "2", [(now - timedelta(days=1), 500), (now, 530)])
            await _campaign(session, "3", [(now, 500)])
        for base in ("/api/v1", "/api/v1/admin"):
            flags = []
            for number in "123":
                url = f"{base}/cabinets/{number}/stats"
                data = (await http.get(url, params={"period": "week"})).json()
                flags.append((data["has_data"], data["incomplete"], data["spent"]))
            assert flags == [(False, False, 0), (True, True, 30), (False, True, 0)]
        _as_client(http, 1)
        rows = (await http.get("/api/v1/cabinet")).json()["report"]["campaigns"]
        assert [(r["has_data"], r["incomplete"], r["shows"]) for r in rows] == [
            (False, False, 0),
            (True, False, 53000),
            (True, False, 50000),
        ]

    asyncio.run(with_api(scenario, admin=True))


def test_bot_reads_the_core_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    """Бот разворачивает ответ в датакласс: незнакомое поле уронило бы экран."""

    async def scenario(http: AsyncClient, maker: Maker) -> None:
        async with maker() as session:
            await _campaign(session, "1")

        async def get(path: str, params: dict[str, Any] | None = None) -> Any:
            return (await http.get(f"/api/v1{path}", params=params)).json()

        monkeypatch.setattr(api_client, "_get", get)
        assert (await api_client.get_cabinet_stats("1", "week")).has_data is False

    asyncio.run(with_api(scenario))


# --- маршруты -----------------------------------------------------------------------


def _as_client(http: AsyncClient, client_id: int) -> None:
    secret = get_settings().secret_key.get_secret_value()
    http.cookies.set("cabinet_session", generate_session(client_id, secret))


def test_three_channels_return_equal_numbers() -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        now = datetime.now(UTC)
        async with maker() as session:
            rows = [
                (now - timedelta(days=days), spent)
                for days, spent in ((16, 1.1), (9, 20.35), (3, 70.55), (1, 99.99))
            ]
            campaign = await _campaign(session, "1", rows)
            await _campaign(session, "2", rows, client_id=2)
        _as_client(http, 1)
        today = now.date()
        for params in (
            {"period": "7d"},
            {"period": "30d"},
            {"period": "all"},
            {"period": "custom", "from": str(today - timedelta(days=5)), "to": str(today)},
            {"period": "7d", "campaign_id": str(campaign.id)},
        ):
            own = await http.get("/api/v1/cabinet/analytics", params=params)
            operator = {**params, "client_id": "1"}
            panel = await http.get("/api/v1/admin/analytics", params=operator)
            bot = await http.get("/api/v1/analytics", params=operator)
            assert [r.status_code for r in (own, panel, bot)] == [200] * 3, own.text
            assert panel.json() == bot.json()
            common = set(own.json()) - {"campaigns", "ad_accounts"}
            assert {k: own.json()[k] for k in common} == {k: bot.json()[k] for k in common}
            shared = set(own.json()["campaigns"][0]) - {"title", "started_on"}
            assert [{k: row[k] for k in shared} for row in own.json()["campaigns"]] == [
                {k: row[k] for k in shared} for row in bot.json()["campaigns"]
            ]

        week = (await http.get("/api/v1/cabinet/analytics")).json()
        assert week["metrics"]["spent"] == 79.64
        assert week["comparison"]["metrics"]["spent"] == 19.25
        assert round(sum(p["spent"] or 0 for p in week["points"]), 2) == 79.64
        assert (week["has_data"], week["incomplete"]) == (True, False)
        assert week["campaigns"][0]["title"] == "Заявка через Senler"
        assert "clients" not in week

    asyncio.run(with_api(scenario, admin=True))


def test_client_sees_only_own_data() -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        now = datetime.now(UTC)
        async with maker() as session:
            await _campaign(session, "1", [(now, 10)], launched=now)
            other = await _campaign(session, "2", [(now, 70)], client_id=2, launched=now)
            session.add_all(
                [
                    AdAccount(
                        account_id=1,
                        title="Заметка оператора",
                        external_id="100",
                        client_id=1,
                        balance_rub="250.50",
                        health="healthy",
                        health_checked_at=now,
                    ),
                    AdAccount(account_id=1, title="Общий", external_id="200", balance_rub="9"),
                    AdAccount(
                        account_id=1, title="Чужой", external_id="300", client_id=2, balance_rub="8"
                    ),
                ]
            )
            await session.commit()

        url = "/api/v1/cabinet/analytics"
        assert (await http.get(url)).status_code == 401
        assert (await http.get("/api/v1/cabinet/discounts")).status_code == 401
        assert (await http.get("/api/v1/admin/analytics")).status_code == 401
        _as_client(http, 1)
        mine = await http.get(url, params={"client_id": 2})  # лишний параметр ничего не даёт
        assert mine.json()["metrics"]["spent"] == 10
        [account] = mine.json()["ad_accounts"]
        assert (account["external_id"], account["balance_rub"]) == ("100", "250.50")
        assert account["checked_at"]
        # Кампании с одной целью клиент различает по дате начала (московской).
        started = now.astimezone(MOSCOW_TZ).date().isoformat()
        assert [row["started_on"] for row in mine.json()["campaigns"]] == [started]
        assert "Заметка оператора" not in mine.text and "Рабочее название" not in mine.text
        for campaign_id in (other.id, 999):
            refused = await http.get(url, params={"campaign_id": campaign_id})
            assert (refused.status_code, refused.json()["detail"]) == (404, "campaign_not_found")

    asyncio.run(with_api(scenario))


def test_balance_time_is_hidden_after_a_failed_check() -> None:
    async def main() -> None:
        async with database() as maker, maker() as session:
            session.add(
                AdAccount(
                    account_id=1,
                    title="Кабинет",
                    external_id="100",
                    balance_rub="250.50",
                    health="unauthorized",
                    health_checked_at=NOW,
                )
            )
            await session.commit()
            [balance] = (await build_report(session, 1, WEEK)).ad_accounts
            assert (balance.balance_rub, balance.checked_at) == ("250.50", None)

    asyncio.run(main())


def test_bad_queries_are_refused() -> None:
    async def scenario(http: AsyncClient, _maker: Maker) -> None:
        for params, status, code in (
            ({"period": "custom"}, 422, "invalid_period"),
            (
                {"period": "custom", "from": "2021-01-01", "to": "2023-01-01"},
                422,
                "period_too_long",
            ),
            ({"client_id": 77}, 404, "client_not_found"),
            ({"campaign_id": 77}, 404, "campaign_not_found"),
        ):
            for base in ("/api/v1/admin", "/api/v1"):
                response = await http.get(f"{base}/analytics", params=params)
                assert (response.status_code, response.json()["detail"]) == (status, code)
        for bad in ({"period": "year"}, {"client_id": 2**40}, {"from": "вчера"}):
            assert (await http.get("/api/v1/analytics", params=bad)).status_code == 422

    asyncio.run(with_api(scenario, admin=True))


# --- клиент рекламой не управляет (AC26) ----------------------------------------------

# Всё, чем кампанию можно создать, включить, остановить или достать её доступ.
_MANAGEMENT = {
    "launch_from_creative",
    "start_campaign",
    "stop_campaign",
    "start_campaign_response",
    "stop_campaign_response",
    "campaign_access",
    "set_campaign_status",
    "transition",
}


def test_client_has_no_campaign_management_routes() -> None:
    """Обходим все маршруты приложения: под `/cabinet` нет ни управления, ни доступа к нему."""
    app = create_app()
    paths = app.openapi()["paths"]
    client_paths = {p: set(ops) for p, ops in paths.items() if p.startswith("/api/v1/cabinet/")}
    assert client_paths["/api/v1/cabinet/analytics"] == {"get"}
    assert client_paths["/api/v1/cabinet/discounts"] == {"get"}
    words = ("campaign", "launch", "start", "stop", "budget", "ad-account", "apply")
    # Согласие VK, а не запуск рекламы: слово «start» здесь законно.
    client_paths.pop("/api/v1/cabinet/connection/oauth/start")
    for path, methods in client_paths.items():
        if methods - {"get"}:
            assert not any(word in path for word in words), path

    # И модулям, которые обслуживают клиента, функции управления не доступны. Модули
    # ищем по префиксу, чтобы новый файл с маршрутами кабинета проверялся сам.
    modules = [import_module(f"core.api.v1.{m.name}") for m in pkgutil.iter_modules(v1.__path__)]
    client_modules = [m for m in modules if getattr(m, "router", v1_router).prefix == "/cabinet"]
    assert len(client_modules) >= 2
    for module in client_modules:
        assert not _MANAGEMENT & set(vars(module)), module.__name__


def test_client_session_opens_no_operator_campaign_route() -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        async with maker() as session:
            await _campaign(session, "1")
        _as_client(http, 1)
        checked = 0
        for path, operations in create_app().openapi()["paths"].items():
            if not path.startswith("/api/v1/admin/") or "campaign" not in path:
                continue
            for method in operations:
                url = path.replace("{campaign_id}", "1").replace("{brief_id}", "1")
                assert (await http.request(method, url)).status_code == 401, (method, path)
                checked += 1
        assert checked >= 3  # остановка, включение, предпросмотр

    asyncio.run(with_api(scenario))
