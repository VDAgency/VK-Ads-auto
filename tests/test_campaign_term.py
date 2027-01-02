"""Срок рекламы из анкеты: разбор, дневной лимит, дата окончания, отказ без срока."""

import asyncio
from datetime import UTC, date, datetime
from typing import Any

import httpx
import pytest
import respx
from bot import api_client
from bot.api_client import BriefFieldItem, CreativeRejected
from bot.handlers import creative
from core.api.v1 import admin_data as admin_data_module
from core.api.v1 import briefs as briefs_module
from db.repositories import list_campaigns_for_brief
from httpx import AsyncClient, Response
from integrations.kotbot_http import KotbotAdapter
from integrations.vk_api import _ad_plan_body
from services import mapping
from services.brief_parser import BriefVariant, parse_brief, parse_term
from services.launch import (
    balance_below_daily_budget,
    daily_budget_rub,
    daily_budget_rub_from_amount,
)
from services.launch_service import TermNotSetError, launch_from_creative
from services.mapping import CampaignSpec, build_campaign_spec, campaign_dates
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.test_budget_minimum import (
    BRIEF_PAYLOAD_OK,
    _account,
    _add_cabinet,
    _card,
    _configure,
    _FakeLiveAdapter,
    _live_settings,
    _mock_vk_identity,  # noqa: F401 — autouse-фикстура: без неё тесты пошли бы в VK
    _router,
    _with_admin_client,
    _with_bare_client,
    _with_db,
)
from tests.test_vk_hierarchy import _create_from_spec


@pytest.mark.parametrize(
    ("text", "days"),
    [
        # Варианты анкет (web/app/brief-*/page.tsx).
        ("1 неделя", 7),
        ("2 недели", 14),
        ("1 месяц", 30),
        ("нужна консультация", None),
        # Свободный текст оператора.
        ("месяц", 30),
        ("Неделя", 7),
        ("на неделю", 7),
        (" 10 дней ", 10),
        ("1 день", 1),
        ("3 нед.", 21),
        ("2 месяца", 60),
        ("на 5 недель", 35),
        ("365 дней", 365),
        # Угадывать нельзя: диапазоны, даты, голые числа, ноль, слишком долго.
        ("1-2 недели", None),
        ("до 15 февраля", None),
        ("14", None),
        # Потерянное число: «10 дней» → «дней» не должно стать одним днём.
        ("дней", None),
        ("день", None),
        ("на дня", None),
        ("недель", None),
        ("недели", None),
        ("месяцев", None),
        ("0 дней", None),
        ("366 дней", None),
        ("-5 дней", None),
        ("1,5 месяца", None),
        ("2 недели или месяц", None),
        ("", None),
    ],
)
def test_parse_term(text: str, days: int | None) -> None:
    assert parse_term(text) == days


@pytest.mark.parametrize(("days", "limit"), [(7, 4285.71), (14, 2142.86), (30, 1000.0)])
def test_daily_budget_follows_the_term(days: int, limit: float) -> None:
    assert daily_budget_rub_from_amount(30000, False, days) == limit


def test_daily_budget_is_unknown_without_a_term() -> None:
    assert daily_budget_rub_from_amount(30000, False, None) is None


def test_balance_warning_uses_the_term() -> None:
    assert balance_below_daily_budget(2000.0, 30000, False, 7) is True
    assert balance_below_daily_budget(2000.0, 30000, False, 30) is False


@pytest.mark.parametrize(
    ("days", "end"), [(1, date(2026, 12, 30)), (7, date(2027, 1, 5)), (30, date(2027, 1, 28))]
)
def test_last_day_is_included_in_the_term(days: int, end: date) -> None:
    now = datetime(2026, 12, 30, 9, 0, tzinfo=UTC)
    assert campaign_dates(days, now) == (date(2026, 12, 30), end)


def test_dates_are_counted_in_moscow_time() -> None:
    """22:00 UTC — в Москве уже следующие сутки: вчерашней даты старта быть не должно."""
    now = datetime(2026, 12, 30, 22, 0, tzinfo=UTC)
    assert campaign_dates(7, now) == (date(2026, 12, 31), date(2027, 1, 6))


def _brief_spec(term: str) -> CampaignSpec:
    payload = {**BRIEF_PAYLOAD_OK, "term": term, "geo": "Москва"}
    return build_campaign_spec(parse_brief(payload, BriefVariant.INDIVIDUAL, require_tax_id=False))


def test_brief_term_reaches_the_spec_and_the_limit() -> None:
    spec = _brief_spec("1 неделя")
    assert spec.term_days == 7
    assert daily_budget_rub(spec) == 4285.71


# --- что уходит на площадку --------------------------------------------------------


def test_vk_request_carries_the_end_date_and_the_limit() -> None:
    spec = _brief_spec("1 неделя")
    body = _create_from_spec(spec, budget_limit_day=daily_budget_rub(spec))["body"]
    start = date.fromisoformat(body["date_start"])
    assert (date.fromisoformat(body["date_end"]) - start).days == 6
    assert body["campaigns"][0]["budget_limit_day"] == 4285.71


def test_plan_without_a_term_has_no_end_date() -> None:
    assert "date_end" not in _ad_plan_body(name="n", objective="o", campaigns=[])


def test_kotbot_receives_the_term() -> None:
    body = KotbotAdapter._spec_body("socialengagement", _brief_spec("2 недели"))
    assert body["spec"]["term_days"] == 14


# --- срок непонятен: запуск отклоняется до любых следов ------------------------------


def test_unknown_term_blocks_the_launch_before_any_side_effect() -> None:
    adapter = _FakeLiveAdapter()

    async def scenario(session: AsyncSession) -> None:
        with pytest.raises(TermNotSetError):
            await launch_from_creative(
                session,
                1,
                1,
                "photo",
                "/x.jpg",
                None,
                None,
                settings=_live_settings(),
                router=_router(adapter),
            )
        assert await list_campaigns_for_brief(session, 1, 1) == []
        assert adapter.calls == []

    asyncio.run(_with_db(scenario, payload={**BRIEF_PAYLOAD_OK, "term": "нужна консультация"}))


@pytest.mark.parametrize(
    ("module", "function", "path", "admin"),
    [
        (briefs_module, "launch_without_creative", "/api/v1/briefs/1/launch", False),
        (briefs_module, "intake_creative", "/api/v1/briefs/1/creative", False),
        (admin_data_module, "intake_creative", "/api/v1/admin/briefs/1/creative", True),
    ],
)
def test_endpoints_map_unknown_term_to_422(
    monkeypatch: pytest.MonkeyPatch, module: Any, function: str, path: str, admin: bool
) -> None:
    async def boom(*args: Any, **kwargs: Any) -> Any:
        raise TermNotSetError("нужна консультация")

    monkeypatch.setattr(module, function, boom)
    body = {"media_type": "photo", "media_b64": "AAAA"}

    async def scenario(client: AsyncClient, *_: Any) -> Response:
        return await client.post(path, json=body)

    resp = asyncio.run(
        _with_admin_client(scenario, payload=BRIEF_PAYLOAD_OK)
        if admin
        else _with_bare_client(scenario)
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"] == "term_not_set"


def test_bot_explains_the_unknown_term(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure(monkeypatch)

    async def scenario() -> None:
        with respx.mock() as router:
            router.post(url__regex=r".*/api/v1/briefs/9/launch$").mock(
                return_value=httpx.Response(422, json={"detail": "term_not_set"})
            )
            with pytest.raises(CreativeRejected) as excinfo:
                await api_client.launch_brief(9, ad_account_id=3)
        assert "срок" in excinfo.value.reason.lower()

    asyncio.run(scenario())


# --- карточки оператора ---------------------------------------------------------------


def _freeze(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> "_Clock":
            return cls(2026, 12, 30, 12, 0, tzinfo=tz)

    monkeypatch.setattr(mapping, "datetime", _Clock)


def _preview(term: str) -> dict[str, Any]:
    async def scenario(
        client: AsyncClient, maker: async_sessionmaker[AsyncSession]
    ) -> dict[str, Any]:
        ad_account_id = await _add_cabinet(maker)
        resp = await client.get(
            "/api/v1/admin/briefs/1/launch-preview", params={"ad_account_id": ad_account_id}
        )
        assert resp.status_code == 200, resp.text
        body: dict[str, Any] = resp.json()
        return body

    return asyncio.run(_with_admin_client(scenario, payload={**BRIEF_PAYLOAD_OK, "term": term}))


def test_web_preview_shows_the_end_date_and_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    _freeze(monkeypatch)
    data = _preview("1 неделя")
    assert data["end_date"] == "2027-01-05"
    assert data["daily_budget_rub"] == 4285.71


def test_web_preview_has_no_end_date_for_unknown_term() -> None:
    data = _preview("нужна консультация")
    assert data["end_date"] is None
    assert data["daily_budget_rub"] is None


def _bot_card(term: str, budget: str = "30 000 ₽") -> str:
    card = _card(
        fields=[
            BriefFieldItem(n=13, label="Бюджет", value=budget),
            BriefFieldItem(n=14, label="Срок / период", value=term),
        ]
    )
    return creative.render_launch_confirmation(card, _account(), "Подписчики")


def test_bot_card_shows_the_end_date_and_the_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    _freeze(monkeypatch)
    text = _bot_card("1 неделя")
    assert "05.01.2027 включительно" in text
    assert "4 285,71 ₽ в день" in text


def test_bot_card_shows_the_end_date_when_budget_is_discussed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _freeze(monkeypatch)
    text = _bot_card("1 неделя", budget="готов обсудить")
    assert "05.01.2027 включительно" in text
    assert "₽ в день" not in text


def test_bot_card_warns_about_unknown_term() -> None:
    text = _bot_card("нужна консультация")
    assert "Срок не распознан" in text
    assert "VK не примет кампанию" in text
