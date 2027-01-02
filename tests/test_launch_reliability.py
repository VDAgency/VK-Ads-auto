"""Надёжность запуска и «Включить показы» (spec 2027-01-02 §10, У1, У10, У15; AC24, AC40).

Площадка везде подменена: `FakeVk` хранит общее состояние «что включено» и знает,
какие токены живы, поэтому тесты видят и действия, и то, чьим доступом они сделаны.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any, TypeVar

import httpx
import pytest
import respx
import services.ad_accounts as ad_accounts
import services.launch_service as launch_service
from config.settings import Settings
from core.app import create_app
from cryptography.fernet import Fernet
from db.base import Base
from db.models import (
    Account,
    AdAccount,
    Brief,
    Cabinet,
    Campaign,
    Client,
    ClientNotification,
    Stat,
)
from db.session import get_session
from httpx import ASGITransport, AsyncClient
from integrations.adapter import (
    CampaignCreationUncertainError,
    CampaignNotStoppedError,
    CampaignPartlyStartedError,
    PlatformAdapter,
)
from integrations.vk_api import BASE_URL, VkApiAdapter
from integrations.vk_oauth import VkOAuthRejected, VkOAuthToken
from pydantic import SecretStr
from services import notifier
from services.ad_accounts import AmbiguousAdAccountError, add_account, delete_account
from services.cabinet_stats import list_cabinets
from services.campaign_status import transition
from services.client_report import brief_stages, build_client_report
from services.launch_service import (
    CampaignAlreadyExistsError,
    CampaignStartError,
    CampaignStopError,
    campaign_start_preview,
    launch_from_creative,
    launch_preview,
    start_campaign,
    stop_campaign,
)
from services.mapping import OBJECT_KIND_PERSONAL, CampaignSpec
from services.stats_sync import sync_campaign_stats
from services.vk_identity import InvalidTokenError, VkIdentity
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

T = TypeVar("T")

_KEY = Fernet.generate_key().decode()
# Токен → VK-номер кабинета, которому он принадлежит.
ACCOUNTS = {"tok-shared": "10000001", "tok-own": "10000002", "tok-own-2": "10000003"}
RENEWED = "tok-renewed"

_PAYLOAD = {
    "full_name": "Тест",
    "object_url": "https://vk.com/id1",
    "email": "test@example.com",
    "phone": "+70000000000",
    "audience_description": "тест",
    "geo": "Самара",
    "budget": "30000",
    "term": "1 месяц",
    "target_type": "личная страница",
}


def _settings(**over: Any) -> Settings:
    base: dict[str, Any] = {
        "_env_file": None,
        "vk_ads_secret_key": SecretStr(_KEY),
        "vk_live_campaigns": True,
    }
    return Settings(**{**base, **over})


def _http_error(code: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://ads.vk.com")
    return httpx.HTTPStatusError("x", request=request, response=httpx.Response(code))


class FakeVk(PlatformAdapter):
    """Подмена `VkApiAdapter`; состояние общее на класс, сбрасывает фикстура."""

    dead: set[str] = set()
    calls: list[tuple[str, str]] = []  # (действие, токен)
    create_error: Exception | None = None
    launch_error: Exception | None = None
    stop_error: Exception | None = None
    stats_error: Exception | None = None
    find_error: Exception | None = None
    found: str | None = None
    stats: dict[str, float] = {}
    status = "active"

    def __init__(self, access_token: SecretStr, **_: object) -> None:
        self.token = access_token.get_secret_value()

    def _act(self, name: str, error: Exception | None) -> None:
        FakeVk.calls.append((name, self.token))
        if self.token in FakeVk.dead:
            raise _http_error(401)
        if error is not None:
            raise error

    async def health_check(self) -> bool:
        return self.token not in FakeVk.dead

    async def create_cabinet(self, account_id: int, client_ref: str) -> str:
        raise AssertionError("cabinets are never created here")

    async def create_campaign(self, cabinet_id: str, goal: str) -> str:
        self._act("create", FakeVk.create_error)
        return "777"

    async def upload_creative(self, campaign_id: str, creative_ref: str) -> str:
        return "1"

    async def launch(self, campaign_id: str) -> None:
        self._act("launch", FakeVk.launch_error)

    async def stop(self, campaign_id: str) -> None:
        self._act("stop", FakeVk.stop_error)

    async def find_campaign(self, reference: str) -> str | None:
        self._act("find", FakeVk.find_error)
        return FakeVk.found

    async def get_status(self, campaign_id: str) -> str:
        return FakeVk.status

    async def get_stats(self, campaign_id: str) -> dict[str, float]:
        self._act("stats", FakeVk.stats_error)
        return dict(FakeVk.stats)


@pytest.fixture(autouse=True)
def _fake_vk(monkeypatch: pytest.MonkeyPatch) -> None:
    initial: dict[str, Any] = {
        "dead": set(),
        "calls": [],
        "create_error": None,
        "launch_error": None,
        "stop_error": None,
        "stats_error": None,
        "find_error": None,
        "found": None,
        "stats": {},
        "status": "active",
    }
    for name, value in initial.items():
        monkeypatch.setattr(FakeVk, name, value)

    async def identity(token: str, **_: object) -> VkIdentity:
        if token in FakeVk.dead:
            raise InvalidTokenError("dead")
        number = ACCOUNTS.get(token, "10000001")
        return VkIdentity(number, "user@agency_client", f"Кабинет {number}", "active")

    async def balance(token: str, **_: object) -> str | None:
        return None

    monkeypatch.setattr(ad_accounts, "fetch_identity", identity)
    monkeypatch.setattr(ad_accounts, "fetch_balance", balance)
    monkeypatch.setattr(launch_service, "VkApiAdapter", FakeVk)


@pytest.fixture
def notices() -> Iterator[list[str]]:
    sent: list[str] = []

    async def sender(text: str, buttons: Any = ()) -> None:
        sent.append(text)

    notifier.register_operator_notifier(sender)
    yield sent
    notifier.reset_operator_notifier()


def _renewal(monkeypatch: pytest.MonkeyPatch, *, works: bool) -> None:
    async def refresh(*_: object) -> VkOAuthToken:
        if not works:
            raise VkOAuthRejected("no")
        return VkOAuthToken(
            access_token=SecretStr(RENEWED),
            refresh_token=SecretStr("refresh-2"),
            expires_at=datetime(2099, 1, 1, tzinfo=UTC),
        )

    monkeypatch.setattr(ad_accounts, "refresh_agency_token", refresh)


def _run(scenario: Callable[[AsyncSession], Awaitable[T]]) -> T:
    async def main() -> T:
        engine = create_async_engine(
            "sqlite+aiosqlite://",
            poolclass=StaticPool,
            connect_args={"check_same_thread": False},
        )
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            session.add_all([Account(id=1, name="one"), Account(id=2, name="two")])
            session.add(Client(id=1, account_id=1, full_name="Клиент", email="c@example.com"))
            session.add(Client(id=2, account_id=1, full_name="Другой", email="d@example.com"))
            session.add(
                Brief(id=1, account_id=1, client_id=1, variant="individual", payload=dict(_PAYLOAD))
            )
            await session.commit()
            result = await scenario(session)
        await engine.dispose()
        return result

    return asyncio.run(main())


async def _account(
    session: AsyncSession, token: str = "tok-shared", *, client_id: int | None = None
) -> int:
    view = await add_account(
        session, 1, token, refresh_token="refresh-1", client_id=client_id, settings=_settings()
    )
    await session.commit()
    return view.id


async def _launch(session: AsyncSession, **over: Any) -> tuple[Campaign, str]:
    outcome = await launch_from_creative(
        session, 1, 1, "photo", "x.jpg", None, None, settings=_settings(**over)
    )
    await session.commit()
    campaign = await session.get(Campaign, outcome.campaign_id)
    assert campaign is not None
    assert campaign.status == outcome.campaign_status
    return campaign, outcome.message


async def _campaign(
    session: AsyncSession,
    ad_account_id: int | None,
    *,
    status: str = "prepared",
    external_id: str | None = "777",
    account_id: int = 1,
    created_at: datetime | None = None,
) -> Campaign:
    campaign = Campaign(
        account_id=account_id,
        brief_id=1,
        client_id=1,
        ad_account_id=ad_account_id,
        status=status,
        objective="socialengagement",
        spec_json={"name": "Подписчики · Тест", "budget_rub": 30000, "term_days": 30},
        external_id=external_id,
        created_at=created_at or datetime.now(UTC),
    )
    session.add(campaign)
    await session.commit()
    return campaign


def _actions() -> list[str]:
    return [name for name, _ in FakeVk.calls]


# --- адаптер VK: включаются план и все группы --------------------------------------


def _mock_vk(codes: dict[str, int] | None = None) -> list[tuple[str, str]]:
    """Две группы под планом 777; журнал (путь, статус). `codes` — ответы по пути."""
    log: list[tuple[str, str]] = []

    def update(request: httpx.Request) -> httpx.Response:
        path = request.url.path.rsplit("/v2/")[-1]
        status = json.loads(request.content)["status"]
        log.append((path, status))
        return httpx.Response((codes or {}).get(path, 204))

    respx.get(f"{BASE_URL}/ad_groups.json").mock(
        return_value=httpx.Response(200, json={"items": [{"id": 1}, {"id": 2}]})
    )
    respx.post(url__regex=r".*/(ad_groups|ad_plans)/\d+\.json").mock(side_effect=update)
    return log


def _vk() -> VkApiAdapter:
    return VkApiAdapter(SecretStr("tok"))


@respx.mock
def test_vk_launch_activates_every_group_and_then_the_plan() -> None:
    log = _mock_vk()
    asyncio.run(_vk().launch("777"))
    assert log == [
        ("ad_groups/1.json", "active"),
        ("ad_groups/2.json", "active"),
        ("ad_plans/777.json", "active"),
    ]


@respx.mock
def test_vk_launch_tells_clean_rejection_from_partial_start() -> None:
    _mock_vk({"ad_groups/1.json": 400})
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(_vk().launch("777"))
    _mock_vk({"ad_plans/777.json": 400})
    with pytest.raises(CampaignPartlyStartedError):
        asyncio.run(_vk().launch("777"))


@respx.mock
def test_vk_launch_without_groups_is_an_error() -> None:
    respx.get(f"{BASE_URL}/ad_groups.json").mock(
        return_value=httpx.Response(200, json={"items": []})
    )
    with pytest.raises(RuntimeError, match="no ad groups"):
        asyncio.run(_vk().launch("777"))


@respx.mock
def test_vk_stop_blocks_the_rest_when_one_level_fails() -> None:
    log = _mock_vk({"ad_plans/777.json": 500, "ad_groups/1.json": 500})
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(_vk().stop("777"))
    assert [path for path, _ in log] == [
        "ad_plans/777.json",
        "ad_groups/1.json",
        "ad_groups/2.json",
    ]


@respx.mock
def test_vk_creation_keeps_the_id_when_the_stop_fails() -> None:
    _mock_vk({"ad_plans/777.json": 500})
    respx.get(f"{BASE_URL}/regions.json").mock(
        return_value=httpx.Response(200, json={"items": [{"id": 188, "name": "Россия"}]})
    )
    respx.post(f"{BASE_URL}/urls.json").mock(return_value=httpx.Response(200, json={"id": 5}))
    respx.post(f"{BASE_URL}/ad_plans.json").mock(return_value=httpx.Response(200, json={"id": 777}))
    spec = CampaignSpec(
        objective="socialengagement",
        name="Тест",
        object_url="https://vk.com/id1",
        geo_raw="вся Россия",
        object_kind=OBJECT_KIND_PERSONAL,
    )
    with pytest.raises(CampaignNotStoppedError) as caught:
        asyncio.run(_vk().create_campaign_from_spec("1", spec))
    assert caught.value.campaign_id == "777"


# --- запуск: созданная кампания не теряется, причина настоящая ---------------------


def test_launch_keeps_campaign_that_could_not_be_stopped(
    notices: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(FakeVk, "create_error", CampaignNotStoppedError("777"))

    async def scenario(session: AsyncSession) -> None:
        await _account(session)
        campaign, message = await _launch(session)
        assert (campaign.external_id, campaign.status) == ("777", "launched")
        assert campaign.launched_at is not None
        assert "остановить её не удалось" in message and "777" in message

    _run(scenario)
    assert len(notices) == 1 and "777" in notices[0]


@pytest.mark.parametrize(
    ("stop_error", "status", "phrase"),
    [
        (None, "prepared", "включить показы не удалось"),
        (RuntimeError("down"), "launched", "остановить её не удалось"),
    ],
)
def test_autostart_failure_keeps_the_created_campaign(
    notices: list[str],
    monkeypatch: pytest.MonkeyPatch,
    stop_error: Exception | None,
    status: str,
    phrase: str,
) -> None:
    monkeypatch.setattr(FakeVk, "launch_error", RuntimeError("down"))
    monkeypatch.setattr(FakeVk, "stop_error", stop_error)

    async def scenario(session: AsyncSession) -> None:
        await _account(session)
        campaign, message = await _launch(session, vk_campaign_autostart=True)
        assert (campaign.external_id, campaign.status) == ("777", status)
        assert phrase in message

    _run(scenario)
    assert len(notices) == 1


def test_prepared_text_names_the_disabled_flag() -> None:
    async def scenario(session: AsyncSession) -> None:
        await _account(session)
        campaign, message = await _launch(session, vk_live_campaigns=False)
        assert campaign.status == "prepared"
        assert "в VK ничего не создано" in message and "VK_LIVE" not in message

    _run(scenario)
    assert FakeVk.calls == []


@pytest.mark.parametrize(
    ("error", "phrase"),
    [
        (_http_error(400), "код 400"),
        (httpx.ReadTimeout("t"), "VK не ответил вовремя"),
        (_http_error(503), "VK не ответил вовремя"),
        (ValueError("secret detail"), "внутренняя ошибка"),
    ],
)
def test_fallback_text_names_the_real_reason(
    monkeypatch: pytest.MonkeyPatch, error: Exception, phrase: str
) -> None:
    monkeypatch.setattr(FakeVk, "create_error", error)

    async def scenario(session: AsyncSession) -> None:
        await _account(session)
        campaign, message = await _launch(session)
        assert campaign.status == "prepared"
        assert phrase in message and "secret detail" not in message

    _run(scenario)


def test_kotbot_address_does_not_divert_a_launch_when_vk_is_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def unhealthy(self: FakeVk) -> bool:
        return False

    monkeypatch.setattr(FakeVk, "health_check", unhealthy)

    async def scenario(session: AsyncSession) -> None:
        await _account(session)
        # Обращение к kotbot упало бы на respx: ни одного маршрута не заявлено.
        with respx.mock:
            _, message = await _launch(session, kotbot_base_url="http://kotbot:8002")
        assert "VK не ответил" in message

    _run(scenario)


# --- просроченный ключ -------------------------------------------------------------


def test_expired_token_is_renewed_at_launch(monkeypatch: pytest.MonkeyPatch) -> None:
    _renewal(monkeypatch, works=True)

    async def scenario(session: AsyncSession) -> None:
        ad_account_id = await _account(session)
        FakeVk.dead.add("tok-shared")
        campaign, _ = await _launch(session)
        assert campaign.external_id == "777"
        row = await session.get(AdAccount, ad_account_id)
        assert row is not None and row.health == "healthy"

    _run(scenario)
    assert ("create", RENEWED) in FakeVk.calls


def test_failed_renewal_marks_unauthorized_and_explains(monkeypatch: pytest.MonkeyPatch) -> None:
    _renewal(monkeypatch, works=False)

    async def scenario(session: AsyncSession) -> None:
        ad_account_id = await _account(session)
        FakeVk.dead.add("tok-shared")
        campaign, message = await _launch(session)
        assert campaign.status == "prepared"
        assert "VK отклонил ключи" in message
        row = await session.get(AdAccount, ad_account_id)
        assert row is not None and row.health == "unauthorized"

    _run(scenario)


def test_token_dying_between_check_and_creation_is_renewed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Проверка связи прошла, а сам запуск получил 401: продлеваем и повторяем."""
    _renewal(monkeypatch, works=True)

    async def healthy(self: FakeVk) -> bool:
        return True

    monkeypatch.setattr(FakeVk, "health_check", healthy)

    async def scenario(session: AsyncSession) -> None:
        await _account(session)
        FakeVk.dead.add("tok-shared")
        campaign, _ = await _launch(session)
        assert campaign.external_id == "777"

    _run(scenario)
    assert [c for c in FakeVk.calls if c[0] == "create"] == [
        ("create", "tok-shared"),
        ("create", RENEWED),
    ]


# --- выбор кабинета клиента ---------------------------------------------------------


def test_own_ad_account_is_preferred_over_shared() -> None:
    async def scenario(session: AsyncSession) -> None:
        own = await _account(session, "tok-own", client_id=1)
        shared = await _account(session, "tok-shared")
        listed = await ad_accounts.list_accounts_for_client(
            session, 1, 1, refresh_stale=False, settings=_settings()
        )
        assert [view.id for view in listed] == [own, shared]
        assert (await launch_preview(session, 1, 1, settings=_settings())).ad_account_id == own
        campaign, _ = await _launch(session)
        assert campaign.ad_account_id == own

    _run(scenario)


def test_two_own_ad_accounts_are_not_guessed() -> None:
    async def scenario(session: AsyncSession) -> None:
        await _account(session, "tok-own", client_id=1)
        await _account(session, "tok-own-2", client_id=1)
        with pytest.raises(AmbiguousAdAccountError):
            await _launch(session)

    _run(scenario)


def test_same_object_in_another_ad_account_gets_its_own_cabinet_row() -> None:
    async def scenario(session: AsyncSession) -> list[str | None]:
        await _account(session, "tok-shared")
        first, _ = await _launch(session)
        await transition(session, first, "stopped")
        await _account(session, "tok-own", client_id=1)
        await _launch(session)
        rows = await session.execute(select(Cabinet.external_ref).order_by(Cabinet.id))
        return list(rows.scalars())

    assert _run(scenario) == ["10000001", "10000002"]


# --- включение показов --------------------------------------------------------------


@pytest.mark.parametrize("status", ["prepared", "stopped"])
def test_start_launches_with_the_campaigns_own_token(status: str) -> None:
    async def scenario(session: AsyncSession) -> None:
        own = await _account(session, "tok-own")
        await _account(session, "tok-shared")
        campaign = await _campaign(session, own, status=status)
        started = await start_campaign(session, 1, campaign.id, settings=_settings())
        assert started is not None and started.status == "launched"
        assert started.launched_at is not None

    _run(scenario)
    assert FakeVk.calls == [("launch", "tok-own")]


@pytest.mark.parametrize(
    ("fields", "over", "code"),
    [
        ({"status": "launched"}, {}, "already_running"),
        ({"status": "moderation"}, {}, "already_running"),
        ({"status": "failed"}, {}, "status_not_allowed"),
        ({"external_id": "stub-campaign-1"}, {}, "stub_campaign"),
        ({"external_id": None}, {}, "stub_campaign"),
        ({"created_at": datetime(2026, 1, 1, tzinfo=UTC)}, {}, "term_expired"),
        ({"external_id": "uncertain-abc", "status": "launched"}, {}, "creation_uncertain"),
        ({}, {"vk_live_campaigns": False}, "live_disabled"),
    ],
)
def test_start_is_refused_without_touching_vk(
    fields: dict[str, Any], over: dict[str, Any], code: str
) -> None:
    async def scenario(session: AsyncSession) -> None:
        campaign = await _campaign(session, await _account(session), **fields)
        before = campaign.status
        with pytest.raises(CampaignStartError) as caught:
            await start_campaign(session, 1, campaign.id, settings=_settings(**over))
        assert caught.value.code == code
        assert campaign.status == before

    _run(scenario)
    assert FakeVk.calls == []


def test_start_does_not_cross_tenants() -> None:
    async def scenario(session: AsyncSession) -> None:
        campaign = await _campaign(session, None, account_id=2)
        assert await start_campaign(session, 1, campaign.id, settings=_settings()) is None
        assert await campaign_start_preview(session, 1, campaign.id, settings=_settings()) is None

    _run(scenario)


def test_partial_start_is_rolled_back(notices: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(FakeVk, "launch_error", CampaignPartlyStartedError("x"))

    async def scenario(session: AsyncSession) -> None:
        campaign = await _campaign(session, await _account(session))
        with pytest.raises(CampaignStartError) as caught:
            await start_campaign(session, 1, campaign.id, settings=_settings())
        assert caught.value.code == "platform_error"
        assert campaign.status == "prepared"

    _run(scenario)
    assert _actions() == ["launch", "stop"]
    assert notices == []


def test_partial_start_without_rollback_is_reported_as_running(
    notices: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(FakeVk, "launch_error", CampaignPartlyStartedError("x"))
    monkeypatch.setattr(FakeVk, "stop_error", RuntimeError("down"))

    async def scenario(session: AsyncSession) -> None:
        campaign = await _campaign(session, await _account(session))
        with pytest.raises(CampaignStartError) as caught:
            await start_campaign(session, 1, campaign.id, settings=_settings())
        assert caught.value.code == "start_uncertain"
        assert campaign.status == "launched"

    _run(scenario)
    assert len(notices) == 1 and "777" in notices[0]


def test_start_renews_an_expired_token(monkeypatch: pytest.MonkeyPatch) -> None:
    _renewal(monkeypatch, works=True)

    async def scenario(session: AsyncSession) -> None:
        campaign = await _campaign(session, await _account(session))
        FakeVk.dead.add("tok-shared")
        await start_campaign(session, 1, campaign.id, settings=_settings())
        assert campaign.status == "launched"

    _run(scenario)
    assert FakeVk.calls == [("launch", "tok-shared"), ("launch", RENEWED)]


def test_start_with_dead_keys_leaves_status_and_explains(
    notices: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _renewal(monkeypatch, works=False)

    async def scenario(session: AsyncSession) -> None:
        campaign = await _campaign(session, await _account(session))
        FakeVk.dead.add("tok-shared")
        with pytest.raises(CampaignStartError, match="VK отклонил ключи"):
            await start_campaign(session, 1, campaign.id, settings=_settings())
        assert campaign.status == "prepared"

    _run(scenario)
    assert len(notices) == 1 and "10000001" in notices[0]


def test_start_preview_has_budget_term_and_ad_account() -> None:
    async def scenario(session: AsyncSession) -> None:
        ad_account_id = await _account(session)
        created_at = datetime(2099, 1, 2, 22, 0, tzinfo=UTC)
        campaign = await _campaign(session, ad_account_id, created_at=created_at)
        preview = await campaign_start_preview(session, 1, campaign.id, settings=_settings())
        assert preview is not None
        assert preview.daily_budget_rub == 1000.0
        assert preview.term_days == 30
        # Создана 3 января по Москве (22:00 UTC 2 января), последний день входит в срок.
        assert preview.end_date == date(2099, 2, 1)
        assert preview.ad_account_title == "Кабинет 10000001"
        assert preview.can_start and preview.blocker_code is None

        await delete_account(session, 1, ad_account_id)
        blocked = await campaign_start_preview(session, 1, campaign.id, settings=_settings())
        assert blocked is not None and blocked.blocker_code == "ad_account_unavailable"

    _run(scenario)
    assert FakeVk.calls == []


# --- только кабинет самой кампании --------------------------------------------------


def test_archived_ad_account_is_replaced_only_by_the_same_vk_number() -> None:
    async def scenario(session: AsyncSession) -> None:
        old = await _account(session, "tok-own")
        campaign = await _campaign(session, old, status="launched")
        await delete_account(session, 1, old)
        await _account(session, "tok-shared")  # единственный активный, но чужой

        with pytest.raises(CampaignStopError, match="удалён или отключён"):
            await stop_campaign(session, 1, campaign.id, settings=_settings())
        assert campaign.status == "launched"
        assert await sync_campaign_stats(session, 1, settings=_settings()) == {
            campaign.id: "skipped"
        }
        assert FakeVk.calls == []

        await _account(session, "tok-own")  # тот же кабинет подключили заново
        await stop_campaign(session, 1, campaign.id, settings=_settings())
        assert campaign.status == "stopped"

    _run(scenario)
    assert {token for _, token in FakeVk.calls} == {"tok-own"}


def test_stop_is_not_faked_while_vk_is_disabled() -> None:
    async def scenario(session: AsyncSession) -> None:
        campaign = await _campaign(session, await _account(session), status="launched")
        with pytest.raises(CampaignStopError, match="Управление рекламой в VK пока выключено"):
            await stop_campaign(
                session, 1, campaign.id, settings=_settings(vk_live_campaigns=False)
            )
        assert campaign.status == "launched"

    _run(scenario)


# --- последний срез при остановке ---------------------------------------------------


@pytest.mark.parametrize(
    ("stats", "error", "saved"),
    [
        ({"shows": 10.0, "spent": 5.0}, None, [5.0]),
        ({}, None, []),  # пустой ответ не затирает накопленный итог нулями
        ({}, RuntimeError("down"), []),
    ],
)
def test_stop_takes_a_final_snapshot(
    monkeypatch: pytest.MonkeyPatch,
    stats: dict[str, float],
    error: Exception | None,
    saved: list[float],
) -> None:
    monkeypatch.setattr(FakeVk, "stats", stats)
    monkeypatch.setattr(FakeVk, "stats_error", error)

    async def scenario(session: AsyncSession) -> list[float]:
        campaign = await _campaign(session, await _account(session), status="launched")
        stopped = await stop_campaign(session, 1, campaign.id, settings=_settings())
        await session.commit()
        assert stopped is not None and stopped.status == "stopped"
        return list((await session.execute(select(Stat.spent))).scalars())

    assert _run(scenario) == saved
    assert _actions() == ["stop", "stats"]


# --- единая смена статуса -----------------------------------------------------------


def test_transition_sets_launch_date_once_and_reports_change() -> None:
    async def scenario(session: AsyncSession) -> None:
        campaign = await _campaign(session, None)
        assert await transition(session, campaign, "launched") is True
        first = campaign.launched_at
        assert first is not None
        assert await transition(session, campaign, "launched") is False
        await transition(session, campaign, "stopped")
        await transition(session, campaign, "launched")
        assert campaign.launched_at == first
        with pytest.raises(ValueError, match="unknown campaign status"):
            await transition(session, campaign, "typo")

    _run(scenario)


# --- ежечасная проверка доступа -----------------------------------------------------


def test_sync_reports_lost_access_once(notices: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    _renewal(monkeypatch, works=False)

    async def scenario(session: AsyncSession) -> None:
        await _account(session)
        await sync_campaign_stats(session, 1, settings=_settings())
        assert notices == []
        FakeVk.dead.add("tok-shared")
        for _ in range(2):
            await sync_campaign_stats(session, 1, settings=_settings())
            await session.commit()

    _run(scenario)
    assert len(notices) == 1 and "10000001" in notices[0]


def test_sync_renews_access_silently(notices: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    _renewal(monkeypatch, works=True)

    async def scenario(session: AsyncSession) -> None:
        campaign = await _campaign(session, await _account(session), status="launched")
        FakeVk.dead.add("tok-shared")
        summary = await sync_campaign_stats(session, 1, settings=_settings())
        assert summary == {campaign.id: "ok"}

    _run(scenario)
    assert notices == []
    assert FakeVk.calls == [("stats", RENEWED)]


# --- маршруты -----------------------------------------------------------------------


async def _call(session: AsyncSession, method: str, path: str) -> httpx.Response:
    async def override() -> Any:
        yield session

    app = create_app()
    app.dependency_overrides[get_session] = override
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.request(method, path)


def test_start_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(launch_service, "get_settings", lambda: _settings())

    async def scenario(session: AsyncSession) -> None:
        campaign = await _campaign(session, await _account(session))
        base = f"/api/v1/campaigns/{campaign.id}"

        preview = await _call(session, "GET", f"{base}/start-preview")
        assert preview.status_code == 200
        assert preview.json()["daily_budget_rub"] == 1000.0
        assert preview.json()["can_start"] is True

        started = await _call(session, "POST", f"{base}/start")
        assert started.status_code == 200
        assert started.json() == {
            "campaign_id": campaign.id,
            "status": "launched",
            "external_id": "777",
        }
        again = await _call(session, "POST", f"{base}/start")
        assert again.status_code == 409
        assert again.json()["detail"]["code"] == "already_running"
        assert (await _call(session, "POST", "/api/v1/campaigns/999/start")).status_code == 404

        # Веб-близнецы закрыты без входа оператора.
        admin = f"/api/v1/admin/campaigns/{campaign.id}"
        assert (await _call(session, "POST", f"{admin}/start")).status_code == 401
        assert (await _call(session, "GET", f"{admin}/start-preview")).status_code == 401

    _run(scenario)


def test_uncertain_start_is_committed_and_answers_502(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(launch_service, "get_settings", lambda: _settings())
    monkeypatch.setattr(FakeVk, "launch_error", CampaignPartlyStartedError("x"))
    monkeypatch.setattr(FakeVk, "stop_error", RuntimeError("down"))

    async def scenario(session: AsyncSession) -> None:
        campaign = await _campaign(session, await _account(session))
        response = await _call(session, "POST", f"/api/v1/campaigns/{campaign.id}/start")
        assert response.status_code == 502
        assert response.json()["detail"]["code"] == "start_uncertain"
        await session.rollback()
        await session.refresh(campaign)
        assert campaign.status == "launched"

    _run(scenario)


# --- создание оборвалось: кампания не теряется (ревью, п. 1) -------------------------


def _mock_creation(
    create: httpx.Response | Exception, *, stored: bool, lookup_code: int = 200
) -> None:
    """`stored` — VK принял план, хотя внятно не ответил."""
    names: list[str] = []

    def post(request: httpx.Request) -> httpx.Response:
        if stored:
            names.append(json.loads(request.content)["name"])
        if isinstance(create, Exception):
            raise create
        return create

    def listing(request: httpx.Request) -> httpx.Response:
        # Первая страница заполнена чужими планами: искать нужно дальше неё.
        offset, limit = int(request.url.params["offset"]), int(request.url.params["limit"])
        plans = [{"id": n, "name": "Чужая"} for n in range(1, limit + 1)]
        plans += [{"id": 777, "name": name} for name in names]
        # VK вправе отдать меньше, чем просили: конец списка — это `count`, а не
        # короткая страница.
        page = plans[offset : offset + min(limit, 20)]
        return httpx.Response(lookup_code, json={"count": len(plans), "items": page})

    respx.get(f"{BASE_URL}/regions.json").mock(
        return_value=httpx.Response(200, json={"items": [{"id": 188, "name": "Россия"}]})
    )
    respx.post(f"{BASE_URL}/urls.json").mock(return_value=httpx.Response(200, json={"id": 5}))
    respx.post(f"{BASE_URL}/ad_plans.json").mock(side_effect=post)
    respx.get(f"{BASE_URL}/ad_plans.json").mock(side_effect=listing)


_VK_SPEC = CampaignSpec(
    objective="socialengagement",
    name="Тест",
    object_url="https://vk.com/id1",
    geo_raw="вся Россия",
    object_kind=OBJECT_KIND_PERSONAL,
)
_LOST_REPLIES = [
    httpx.ReadTimeout("t"),
    httpx.Response(502),
    httpx.Response(200, text="<html>"),
    httpx.Response(200, json={"id": None}),
    httpx.Response(200, json=[]),
]


@pytest.mark.parametrize("reply", _LOST_REPLIES)
@respx.mock
def test_vk_lost_creation_reply_is_adopted_and_stopped(reply: httpx.Response | Exception) -> None:
    log = _mock_vk()
    _mock_creation(reply, stored=True)
    assert asyncio.run(_vk().create_campaign_from_spec("1", _VK_SPEC)) == "777"
    assert ("ad_plans/777.json", "blocked") in log


@pytest.mark.parametrize(("stored", "lookup_code"), [(False, 200), (True, 500), (True, 401)])
@respx.mock
def test_vk_creation_is_uncertain_when_the_plan_is_not_found(
    stored: bool, lookup_code: int
) -> None:
    _mock_creation(httpx.ReadTimeout("t"), stored=stored, lookup_code=lookup_code)
    with pytest.raises(CampaignCreationUncertainError) as caught:
        asyncio.run(_vk().create_campaign_from_spec("1", _VK_SPEC))
    assert caught.value.reference


@pytest.mark.parametrize(
    "payload",
    [
        {"items": [{"id": 1, "name": "Чужая"}]},  # без count конец списка не узнать
        {"count": 3, "items": []},
        {"count": 3, "items": [{"id": 1, "name": "Чужая"}]},  # offset не сработал
    ],
)
@respx.mock
def test_vk_lookup_does_not_take_an_incomplete_list_for_absence(payload: dict[str, Any]) -> None:
    respx.get(f"{BASE_URL}/ad_plans.json").mock(return_value=httpx.Response(200, json=payload))
    with pytest.raises((KeyError, RuntimeError)):
        asyncio.run(_vk().find_campaign("abc"))


@respx.mock
def test_vk_lookup_says_no_only_after_the_whole_list() -> None:
    respx.get(f"{BASE_URL}/ad_plans.json").mock(
        side_effect=[
            httpx.Response(200, json={"count": 2, "items": [{"id": 1, "name": "А"}]}),
            httpx.Response(200, json={"count": 2, "items": [{"id": 2, "name": "Б"}]}),
        ]
    )
    assert asyncio.run(_vk().find_campaign("abc")) is None


@respx.mock
def test_vk_rejected_creation_is_a_plain_failure() -> None:
    _mock_creation(httpx.Response(400), stored=False)
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(_vk().create_campaign_from_spec("1", _VK_SPEC))


@respx.mock
def test_vk_plan_name_is_unique_per_launch() -> None:
    _mock_vk()
    _mock_creation(httpx.Response(200, json={"id": 777}), stored=True)
    for _ in range(2):
        asyncio.run(_vk().create_campaign_from_spec("1", _VK_SPEC))
    names = [
        json.loads(call.request.content)["name"]
        for call in respx.calls
        if call.request.method == "POST" and call.request.url.path.endswith("/ad_plans.json")
    ]
    assert len(set(names)) == 2 and all(name.startswith("Тест") for name in names)


def test_uncertain_creation_is_recorded_and_blocks_a_repeat(
    notices: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(FakeVk, "create_error", CampaignCreationUncertainError("abc123"))

    async def scenario(session: AsyncSession) -> None:
        await _account(session)
        campaign, message = await _launch(session)
        assert (campaign.external_id, campaign.status) == ("uncertain-abc123", "launched")
        headline = message.splitlines()[0]
        assert "могла появиться в VK" in headline
        assert "abc123" in message and "10000001" in message
        with pytest.raises(CampaignAlreadyExistsError):
            await _launch(session)

    _run(scenario)
    assert _actions() == ["create"]
    assert len(notices) == 1 and "abc123" in notices[0]


async def _uncertain(
    session: AsyncSession,
    *,
    minutes_ago: int = 60,
    status: str = "launched",
    autostart: bool = False,
) -> Campaign:
    campaign = await _campaign(
        session,
        await _account(session),
        status=status,
        external_id="uncertain-abc",
        created_at=datetime.now(UTC) - timedelta(minutes=minutes_ago),
    )
    campaign.spec_json = {**campaign.spec_json, "autostart": autostart}
    campaign.launched_at = campaign.created_at
    await session.commit()
    return campaign


def test_stop_finds_the_uncertain_campaign_first(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(FakeVk, "found", "777")

    async def scenario(session: AsyncSession) -> None:
        campaign = await _uncertain(session)
        await stop_campaign(session, 1, campaign.id, settings=_settings())
        assert (campaign.external_id, campaign.status) == ("777", "stopped")

    _run(scenario)
    assert _actions() == ["find", "stop", "stats"]


@pytest.mark.parametrize(
    ("minutes_ago", "find_error", "stopped"),
    [(60, None, True), (1, None, False), (60, RuntimeError("down"), False)],
)
def test_stop_of_a_campaign_missing_in_vk(
    monkeypatch: pytest.MonkeyPatch, minutes_ago: int, find_error: Exception | None, stopped: bool
) -> None:
    """VK точно ответил «нет такой» — закрываем; не ответил или рано судить — ошибка."""
    monkeypatch.setattr(FakeVk, "find_error", find_error)

    async def scenario(session: AsyncSession) -> None:
        campaign = await _uncertain(session, minutes_ago=minutes_ago)
        if stopped:
            await stop_campaign(session, 1, campaign.id, settings=_settings())
            assert campaign.status == "stopped"
        else:
            with pytest.raises(CampaignStopError):
                await stop_campaign(session, 1, campaign.id, settings=_settings())
            assert campaign.status == "launched"

    _run(scenario)
    assert _actions() == ["find"]


@pytest.mark.parametrize("autostart", [False, True])
def test_launch_remembers_whether_it_was_to_start(
    monkeypatch: pytest.MonkeyPatch, autostart: bool
) -> None:
    monkeypatch.setattr(FakeVk, "create_error", CampaignCreationUncertainError("abc"))

    async def scenario(session: AsyncSession) -> None:
        await _account(session)
        campaign, _ = await _launch(session, vk_campaign_autostart=autostart)
        assert campaign.spec_json["autostart"] is autostart

    _run(scenario)


@pytest.mark.parametrize(
    ("before", "autostart", "stop_error", "after", "phrase"),
    [
        # Запускать не просили: гасим, дальше это обычная созданная кампания.
        ("launched", False, None, "prepared", "остановили"),
        ("launched", False, RuntimeError("down"), "launched", "остановить её не удалось"),
        ("launched", True, None, "launched", "показы идут"),
        # Оператор её уже закрыл: гасим независимо от автозапуска.
        ("stopped", True, None, "stopped", "остановили"),
        ("stopped", False, RuntimeError("down"), "launched", "остановить её не удалось"),
    ],
)
def test_sync_adopts_an_uncertain_campaign_once_found(
    notices: list[str],
    monkeypatch: pytest.MonkeyPatch,
    before: str,
    autostart: bool,
    stop_error: Exception | None,
    after: str,
    phrase: str,
) -> None:
    monkeypatch.setattr(FakeVk, "stop_error", stop_error)

    async def scenario(session: AsyncSession) -> None:
        campaign = await _uncertain(session, status=before, autostart=autostart)
        await sync_campaign_stats(session, 1, settings=_settings())
        assert (campaign.external_id, campaign.status) == ("uncertain-abc", before)
        assert notices == []

        monkeypatch.setattr(FakeVk, "found", "777")
        await sync_campaign_stats(session, 1, settings=_settings())
        assert (campaign.external_id, campaign.status) == ("777", after)
        if after == "prepared":
            assert campaign.launched_at is None

    _run(scenario)
    assert ("stop" in _actions()) is (before == "stopped" or not autostart)
    assert len(notices) == 1 and "777" in notices[0] and phrase in notices[0]


@pytest.mark.parametrize("autostart", [False, True])
def test_client_learns_about_an_adopted_running_campaign(
    monkeypatch: pytest.MonkeyPatch, autostart: bool
) -> None:
    """Показы найденной кампании идут: клиенту сообщаем. Погашенной: нет."""
    monkeypatch.setattr(FakeVk, "found", "777")

    async def scenario(session: AsyncSession) -> None:
        campaign = await _uncertain(session, autostart=autostart)
        session.add(Client(id=50, account_id=1, email="owner@example.com"))
        await session.flush()
        campaign.client_id = 50
        await session.commit()
        await sync_campaign_stats(session, 1, settings=_settings())
        kinds = (await session.execute(select(ClientNotification.kind))).scalars().all()
        assert kinds == (["campaign_started"] if autostart else [])

    _run(scenario)


def test_sync_stops_looking_for_an_old_closed_campaign() -> None:
    async def scenario(session: AsyncSession) -> None:
        await _uncertain(session, status="stopped", minutes_ago=8 * 24 * 60)
        await sync_campaign_stats(session, 1, settings=_settings())

    _run(scenario)
    assert FakeVk.calls == []


def test_sync_lookup_does_not_override_a_stop_made_meanwhile(
    notices: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario(session: AsyncSession) -> None:
        campaign = await _uncertain(session, autostart=True)

        async def find(self: FakeVk, reference: str) -> str | None:
            async with AsyncSession(session.bind, expire_on_commit=False) as other:
                row = await other.get(Campaign, campaign.id)
                assert row is not None
                row.external_id, row.status = "777", "stopped"
                await other.commit()
            return "777"

        monkeypatch.setattr(FakeVk, "find_campaign", find)
        await sync_campaign_stats(session, 1, settings=_settings())
        assert campaign.status == "stopped"

    _run(scenario)
    assert notices == []


def test_raw_marker_is_hidden_from_people() -> None:
    async def scenario(session: AsyncSession) -> None:
        campaign = await _uncertain(session)
        (view,) = await list_cabinets(session, 1)
        assert view.name == "Кампания не подтверждена VK"
        assert view.id == campaign.external_id  # ключ запроса, не название
        # Клиенту неподтверждённую кампанию не показываем вовсе.
        assert (await build_client_report(session, 1, 1)).campaigns == []
        assert await brief_stages(session, 1, 1) == {}

    _run(scenario)


@pytest.mark.parametrize(
    ("external_id", "outcome", "shown_id"),
    [
        ("777", "stopped", "777"),
        ("uncertain-abc", "not_found_in_vk", None),
        ("stub-campaign-1", "never_created", "stub-campaign-1"),
        (None, "never_created", None),
    ],
)
def test_stop_route_tells_what_really_happened(
    monkeypatch: pytest.MonkeyPatch, external_id: str | None, outcome: str, shown_id: str | None
) -> None:
    monkeypatch.setattr(launch_service, "get_settings", lambda: _settings())

    async def scenario(session: AsyncSession) -> None:
        campaign = await _campaign(
            session,
            await _account(session),
            status="launched",
            external_id=external_id,
            created_at=datetime.now(UTC) - timedelta(hours=1),
        )
        response = await _call(session, "POST", f"/api/v1/campaigns/{campaign.id}/stop")
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "stopped"
        assert (data["outcome"], data["external_id"]) == (outcome, shown_id)
        assert f"№{campaign.id}" in data["message"] and "uncertain" not in data["message"]

    _run(scenario)


# --- синхронизация не держит блокировок и не затирает остановку (п. 2) ---------------


def test_sync_talks_to_vk_without_an_open_write(monkeypatch: pytest.MonkeyPatch) -> None:
    """К следующему обращению в VK предыдущая кампания уже закоммичена."""
    open_writes: list[bool] = []

    async def scenario(session: AsyncSession) -> None:
        ad_account_id = await _account(session)
        for external_id in ("1", "2"):
            await _campaign(session, ad_account_id, status="launched", external_id=external_id)
        raw = await (await session.connection()).get_raw_connection()
        driver = raw.driver_connection
        assert driver is not None
        await session.commit()

        async def get_stats(self: FakeVk, campaign_id: str) -> dict[str, float]:
            open_writes.append(driver.in_transaction)
            return {"shows": 1.0}

        monkeypatch.setattr(FakeVk, "get_stats", get_stats)
        await sync_campaign_stats(session, 1, settings=_settings())
        await session.rollback()
        assert len((await session.execute(select(Stat.id))).all()) == 2

    _run(scenario)
    assert open_writes == [False, False]


def test_final_snapshot_keeps_the_spend_missing_from_the_reply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """После остановки срезов больше не будет: ноль расхода остался бы навсегда."""

    async def get_stats(self: FakeVk, campaign_id: str) -> dict[str, float]:
        return {"shows": 120.0}

    monkeypatch.setattr(FakeVk, "get_stats", get_stats)

    async def scenario(session: AsyncSession) -> None:
        campaign = await _campaign(session, await _account(session), status="launched")
        session.add(
            Stat(
                account_id=1,
                campaign_id=campaign.external_id or "",
                captured_at=datetime(2026, 8, 1, tzinfo=UTC),
                shows=100,
                spent=50,
            )
        )
        await session.commit()
        await stop_campaign(session, 1, campaign.id, settings=_settings())
        last = (await session.execute(select(Stat).order_by(Stat.id.desc()))).scalars().first()
        assert last is not None and (last.shows, last.spent) == (120, 50)

    _run(scenario)


def test_sync_does_not_overwrite_a_stop_made_meanwhile(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario(session: AsyncSession) -> None:
        campaign = await _campaign(session, await _account(session), status="launched")

        async def get_status(self: FakeVk, campaign_id: str) -> str:
            # Оператор остановил кампанию, пока VK отвечал синхронизации.
            async with AsyncSession(session.bind, expire_on_commit=False) as other:
                await stop_campaign(other, 1, campaign.id, settings=_settings())
                await other.commit()
            return "active"

        monkeypatch.setattr(FakeVk, "get_status", get_status)
        await sync_campaign_stats(session, 1, settings=_settings())
        assert campaign.status == "stopped"

    _run(scenario)


# --- потерянная привязка, чистый отказ, ответ остановки (п. 3, 4, 6) -----------------


def test_campaign_without_any_link_is_not_treated_as_a_stub() -> None:
    async def scenario(session: AsyncSession) -> None:
        campaign = await _campaign(session, None, status="launched")
        with pytest.raises(CampaignStopError, match="удалён или отключён"):
            await stop_campaign(session, 1, campaign.id, settings=_settings())
        assert campaign.status == "launched"
        other = await _campaign(session, None)
        with pytest.raises(CampaignStartError) as caught:
            await start_campaign(session, 1, other.id, settings=_settings())
        assert caught.value.code == "ad_account_unavailable"

    _run(scenario)
    assert FakeVk.calls == []


def test_start_is_refused_for_the_stub_channel() -> None:
    async def scenario(session: AsyncSession) -> None:
        cabinet = Cabinet(
            account_id=1, client_id=1, channel="stub", ad_object_url="https://vk.com/id1"
        )
        session.add(cabinet)
        await session.flush()
        campaign = await _campaign(session, await _account(session))
        campaign.cabinet_id = cabinet.id
        await session.commit()
        with pytest.raises(CampaignStartError) as caught:
            await start_campaign(session, 1, campaign.id, settings=_settings())
        assert caught.value.code == "stub_campaign"
        preview = await campaign_start_preview(session, 1, campaign.id, settings=_settings())
        assert preview is not None and preview.blocker_code == "stub_campaign"

    _run(scenario)
    assert FakeVk.calls == []


@pytest.mark.parametrize("error", [RuntimeError("no groups"), httpx.ReadTimeout("t")])
def test_clean_start_failure_changes_nothing(
    notices: list[str], monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    """Сбой до первого включающего запроса: гасить нечего, даже если VK лежит."""
    monkeypatch.setattr(FakeVk, "launch_error", error)
    monkeypatch.setattr(FakeVk, "stop_error", RuntimeError("down"))

    async def scenario(session: AsyncSession) -> None:
        campaign = await _campaign(session, await _account(session))
        with pytest.raises(CampaignStartError) as caught:
            await start_campaign(session, 1, campaign.id, settings=_settings())
        assert caught.value.code == "platform_error"
        assert campaign.status == "prepared" and campaign.launched_at is None

    _run(scenario)
    assert _actions() == ["launch"]
    assert notices == []


def test_stop_route_explains_the_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(launch_service, "get_settings", lambda: _settings())
    monkeypatch.setattr(FakeVk, "stop_error", RuntimeError("down"))

    async def scenario(session: AsyncSession) -> None:
        campaign = await _campaign(session, await _account(session), status="launched")
        response = await _call(session, "POST", f"/api/v1/campaigns/{campaign.id}/stop")
        assert response.status_code == 502
        detail = response.json()["detail"]
        assert detail["code"] == "campaign_stop_failed"
        assert "показы могут продолжаться" in detail["message"]

    _run(scenario)


# --- о потере доступа сообщаем один раз, кто бы её ни заметил (п. 7) ------------------


@pytest.mark.parametrize("path", ["list", "launch", "start"])
def test_lost_access_is_reported_once_from_any_path(
    notices: list[str], monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    _renewal(monkeypatch, works=False)

    async def scenario(session: AsyncSession) -> None:
        ad_account_id = await _account(session)
        campaign = await _campaign(session, ad_account_id, status="stopped")
        FakeVk.dead.add("tok-shared")
        if path == "list":
            await ad_accounts.check_health(session, 1, ad_account_id, settings=_settings())
        elif path == "launch":
            await _launch(session)
        else:
            with pytest.raises(CampaignStartError):
                await start_campaign(session, 1, campaign.id, settings=_settings())
        await session.commit()
        await sync_campaign_stats(session, 1, settings=_settings())

    _run(scenario)
    assert len([text for text in notices if "доступ перестал работать" in text]) == 1
