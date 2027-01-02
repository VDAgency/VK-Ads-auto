"""Создание кабинета в kotbot на поддельном HTTP-транспорте: сеть не используется."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest
from cryptography.fernet import Fernet
from kotbot.adsvk_flow import FlowError
from kotbot.advertisers import (
    Advertiser,
    AdvertiserService,
    ConfirmCabinet,
    parse_cards,
    taxpayer_form,
)
from kotbot.config import KotbotSettings
from kotbot.service import ReauthRequired
from kotbot.store import JournalStore, NotConfiguredError, StateStore

KEY = Fernet.generate_key().decode("ascii")
TAX_ID = "000000000000"
NAME = "Тестов Тест Тестович"
LOGIN_PAGE = '<form><a href="/cabinet/login/indep">VK ID</a></form>'


class FakeKotbot:
    """Поддельный kotbot.ru: список кабинетов в памяти и управляемые сбои."""

    def __init__(self) -> None:
        # Реальный список не пуст: у оператора уже есть кабинеты.
        self.cards: dict[str, tuple[str, str]] = {"1": ("Старый", "#old1@agency_client")}
        self.taxpayer_items = ""
        self.calls: list[tuple[str, str]] = []
        self.forms: list[dict[str, str]] = []
        self.cookies: list[str] = []
        self.anonymous = False
        self.create_mode = "ok"
        self.rename_answer = "ok"
        self.ref = "#new{}@agency_client"
        self.rotated = ""

    def add_card(self) -> None:
        number = str(len(self.cards) + 1)
        self.cards[number] = (f"Оператор, Кабинет #0101/{number}", self.ref.format(number))

    def count(self, path: str) -> int:
        return self.calls.count(("POST", path))

    def _list(self) -> str:
        return "<a href='/logout?x'>Выйти</a>" + "".join(
            f'<div class="cabinet-wrapper"><div class="cabinet-card published">'
            f'<div class="cabinet_name"><span><a href="#">{title}</a></span></div>'
            f'<div class="cabinet_id" data-id="{number}"><a href="#">{ref}</a></div>'
            f"</div></div>"
            for number, (title, ref) in self.cards.items()
        )

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append((request.method, path))
        self.cookies.append(request.headers.get("cookie", ""))
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        self.forms.append(form)
        if self.anonymous:
            return httpx.Response(302, headers={"location": "/cabinet/login"})
        if (request.method, path) == ("GET", "/cabinet"):
            headers = {"set-cookie": f"SESSION_JWT={self.rotated}; Path=/"} if self.rotated else {}
            return httpx.Response(200, text=self._list(), headers=headers)
        if (request.method, path) == ("GET", "/cabinet/new/vkads"):
            return httpx.Response(
                200,
                text=f'<a href="/logout"></a><div class="ui dropdown taxpayer-dropdown">'
                f'<input type="hidden" name="taxpayer"><div class="menu">{self.taxpayer_items}'
                f"</div></div>",
            )
        if path == "/cabinet/create_taxpayer":
            return httpx.Response(200, json={"taxpayer": {"id": "77", "verify": 0}})
        if path == "/cabinet/new/vkads":
            return self._create(request)
        if path == "/api/cabinet/rename":
            if self.rename_answer == "ok":
                self.cards[form["id"]] = (form["name"], self.cards[form["id"]][1])
            return httpx.Response(200, text=self.rename_answer)
        raise AssertionError(path)

    def _create(self, request: httpx.Request) -> httpx.Response:
        if self.create_mode == "ok":
            self.add_card()
            return httpx.Response(200, json={"status": True, "queue": False})
        if self.create_mode in ("queued_created", "no_queue_field", "turn_created"):
            self.add_card()
            flags = {"queued_created": {"queue": True}, "turn_created": {"turn": True}}
            return httpx.Response(200, json={"status": True, **flags.get(self.create_mode, {})})
        if self.create_mode == "created_then_timeout":
            self.add_card()
            raise httpx.ReadTimeout("slow", request=request)
        if self.create_mode == "silent":
            return httpx.Response(200, json={"status": True, "queue": False})
        if self.create_mode == "timeout":
            raise httpx.ReadTimeout("slow", request=request)
        if self.create_mode == "offline":
            raise httpx.ConnectError("offline", request=request)
        if self.create_mode == "queued":
            return httpx.Response(200, json={"status": True, "queue": True})
        if self.create_mode == "session_lost":
            return httpx.Response(200, text=LOGIN_PAGE)
        if self.create_mode == "turn":
            return httpx.Response(200, json={"status": False, "turn": True, "reason": "x"})
        return httpx.Response(200, json={"status": False, "reason": "менеджер"})


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


async def _no_credentials() -> bool:
    return False


async def _no_sleep(_: float) -> None:
    await asyncio.sleep(0)


def _state(**overrides: object) -> bytes:
    cookie = {"name": "SESSION_JWT", "value": "fake-jwt", "domain": "kotbot.ru", "expires": -1}
    return json.dumps({"cookies": [cookie | overrides]}).encode()


def _service(
    tmp_path: Path,
    site: FakeKotbot,
    clock: Clock | None = None,
    *,
    head: str = "555",
    relogin: Callable[[], Awaitable[bool]] = _no_credentials,
) -> AdvertiserService:
    """Новый экземпляр на том же каталоге равен перезапуску сервиса."""
    return AdvertiserService(
        KotbotSettings(secret_key=KEY, secrets_dir=str(tmp_path), head_account_id=head),
        StateStore(KEY, str(tmp_path)),
        JournalStore(KEY, str(tmp_path), "advertisers"),
        relogin=relogin,
        transport=httpx.MockTransport(site),
        clock=clock or Clock(),
        sleep=_no_sleep,
    )


@pytest.fixture
def site(tmp_path: Path) -> FakeKotbot:
    StateStore(KEY, str(tmp_path)).save_raw("email", _state())
    return FakeKotbot()


def _create(service: AdvertiserService, cabinet: str = "Клиент1") -> Advertiser:
    return asyncio.run(service.create(NAME, TAX_ID, cabinet))


def _candidates(
    service: AdvertiserService,
    cabinet: str = "Клиент1",
    confirm_ref: str | None = None,
    reject_refs: tuple[str, ...] = (),
) -> list[str]:
    with pytest.raises(ConfirmCabinet) as error:
        asyncio.run(service.create(NAME, TAX_ID, cabinet, confirm_ref, reject_refs))
    return [candidate.external_ref for candidate in error.value.candidates]


def _step(service: AdvertiserService, cabinet: str = "Клиент1") -> str:
    with pytest.raises(FlowError) as error:
        _create(service, cabinet)
    return error.value.step


def test_creates_taxpayer_and_renamed_cabinet(tmp_path: Path, site: FakeKotbot) -> None:
    result = _create(_service(tmp_path, site))

    assert result == Advertiser("#new2@agency_client", "Клиент1")
    assert site.cards["2"][0] == "Клиент1"
    form = next(form for form in site.forms if "create_cabinet" in form)
    assert form == {"create_cabinet": "1", "taxpayer": "77", "accountid": "555"}
    assert set(site.cookies) == {"SESSION_JWT=fake-jwt"}


def test_repeat_returns_the_same_cabinet(tmp_path: Path, site: FakeKotbot) -> None:
    first = _create(_service(tmp_path, site))
    assert _create(_service(tmp_path, site)) == first
    # Оператор переименовал кабинет руками: узнаём по номеру, второй не создаём.
    site.cards["2"] = ("Другое имя", site.cards["2"][1])
    assert _create(_service(tmp_path, site)).external_ref == first.external_ref
    assert site.count("/cabinet/new/vkads") == 1


def test_parallel_calls_create_one_cabinet(tmp_path: Path, site: FakeKotbot) -> None:
    service = _service(tmp_path, site)

    async def scenario() -> list[Advertiser]:
        return list(
            await asyncio.gather(*(service.create(NAME, TAX_ID, "Клиент1") for _ in range(3)))
        )

    assert len(set(asyncio.run(scenario()))) == 1
    assert site.count("/cabinet/new/vkads") == 1


@pytest.mark.parametrize("hours", [0, 25])
def test_interrupted_creation_asks_operator_at_any_age(
    tmp_path: Path, site: FakeKotbot, hours: int
) -> None:
    clock = Clock()
    site.create_mode = "created_then_timeout"
    assert _step(_service(tmp_path, site, clock)) == "create_cabinet"
    clock.now += hours * 3600

    # Кабинет мог завести руками сам оператор: без его выбора не присваиваем и не создаём.
    assert _candidates(_service(tmp_path, site, clock)) == ["#new2@agency_client"]
    assert site.cards["2"][0] != "Клиент1"

    service = _service(tmp_path, site, clock)
    # Ядро хранит номер без «#»: принимаем и так.
    result = asyncio.run(service.create(NAME, TAX_ID, "Клиент1", "new2@agency_client"))
    assert result == Advertiser("#new2@agency_client", "Клиент1")
    assert _create(_service(tmp_path, site, clock)) == result
    assert site.count("/cabinet/new/vkads") == 1


@pytest.mark.parametrize("ref", ["#old1@agency_client", "#unknown@agency_client"])
def test_confirm_ref_outside_candidates_changes_nothing(
    tmp_path: Path, site: FakeKotbot, ref: str
) -> None:
    # Ничего не создавалось: подтверждать нечего, и само подтверждение не создаёт.
    assert _candidates(_service(tmp_path, site), confirm_ref=ref) == []
    site.create_mode = "created_then_timeout"
    _step(_service(tmp_path, site))
    assert _candidates(_service(tmp_path, site), confirm_ref=ref) == ["#new2@agency_client"]
    assert site.count("/cabinet/new/vkads") == 1
    assert site.count("/api/cabinet/rename") == 0


def test_cabinet_of_another_client_is_not_offered(tmp_path: Path, site: FakeKotbot) -> None:
    _create(_service(tmp_path, site), "Клиент2")
    site.cards["2"] = ("Оператор, Кабинет #0101/2", site.cards["2"][1])
    assert _candidates(_service(tmp_path, site), confirm_ref="#new2@agency_client") == []


def test_extra_card_in_the_same_call_is_not_adopted(tmp_path: Path, site: FakeKotbot) -> None:
    async def add_manual(_: float) -> None:
        site.add_card()

    service = _service(tmp_path, site)
    service._sleep = add_manual
    assert _candidates(service) == ["#new2@agency_client", "#new3@agency_client"]
    assert site.count("/api/cabinet/rename") == 0


@pytest.mark.parametrize("mode", ["timeout", "queued", "turn"])
def test_unknown_outcome_blocks_second_creation_for_a_day(
    tmp_path: Path, site: FakeKotbot, mode: str
) -> None:
    clock = Clock()
    site.create_mode = mode
    _step(_service(tmp_path, site, clock))
    assert _step(_service(tmp_path, site, clock)) == "cabinet_pending"
    # Чужой запрос тоже ждёт: иначе поздний кабинет достался бы другому клиенту.
    assert _step(_service(tmp_path, site, clock), "Клиент2") == "other_cabinet_pending"
    assert site.count("/cabinet/new/vkads") == 1

    clock.now += 24 * 3600 + 1
    site.create_mode = "ok"
    assert _create(_service(tmp_path, site, clock)).title == "Клиент1"
    assert site.count("/cabinet/create_taxpayer") == 1


@pytest.mark.parametrize("mode", ["rejected", "offline"])
def test_clear_refusal_allows_retry(tmp_path: Path, site: FakeKotbot, mode: str) -> None:
    site.create_mode = mode
    assert _step(_service(tmp_path, site)) == "create_cabinet"
    site.create_mode = "ok"
    assert _create(_service(tmp_path, site)).title == "Клиент1"


def test_failed_rename_is_finished_on_retry(tmp_path: Path, site: FakeKotbot) -> None:
    site.rename_answer = "error"
    assert _step(_service(tmp_path, site)) == "rename_cabinet"
    site.rename_answer = "ok"
    assert _create(_service(tmp_path, site)).title == "Клиент1"
    assert site.count("/cabinet/new/vkads") == 1


@pytest.mark.parametrize("text", ["", "Кабинет обновляется", "#12345", "agency_client"])
def test_cabinet_without_number_is_not_a_success(
    tmp_path: Path, site: FakeKotbot, text: str
) -> None:
    site.ref = text
    assert _step(_service(tmp_path, site)) == "cabinet_updating"
    assert asyncio.run(_service(tmp_path, site).find("Клиент1")) is None
    site.cards["2"] = (site.cards["2"][0], "#vkads_100@vk@200")
    assert _create(_service(tmp_path, site)).external_ref == "#vkads_100@vk@200"
    assert site.count("/cabinet/new/vkads") == 1


@pytest.mark.parametrize("hours", [0, 25])
def test_two_new_cabinets_never_lead_to_a_third(
    tmp_path: Path, site: FakeKotbot, hours: int
) -> None:
    clock = Clock()
    site.create_mode = "timeout"
    _step(_service(tmp_path, site, clock))
    site.add_card()
    site.add_card()
    clock.now += hours * 3600
    site.create_mode = "ok"
    assert len(_candidates(_service(tmp_path, site, clock))) == 2
    assert site.count("/cabinet/new/vkads") == 1


def test_candidate_without_number_waits(tmp_path: Path, site: FakeKotbot) -> None:
    site.ref = ""
    site.create_mode = "created_then_timeout"
    _step(_service(tmp_path, site))
    assert _step(_service(tmp_path, site)) == "cabinet_updating"


def test_rotated_cookie_is_used_and_saved(tmp_path: Path, site: FakeKotbot) -> None:
    site.rotated = "rotated-jwt"
    _create(_service(tmp_path, site))
    assert site.cookies[0] == "SESSION_JWT=fake-jwt"
    assert set(site.cookies[1:]) == {"SESSION_JWT=rotated-jwt"}
    site.cookies.clear()
    asyncio.run(_service(tmp_path, site).find("Клиент1"))
    assert site.cookies == ["SESSION_JWT=rotated-jwt"]


def test_rotated_cookie_does_not_replace_newer_login(tmp_path: Path, site: FakeKotbot) -> None:
    states = StateStore(KEY, str(tmp_path))
    newer = _state(value="newer-login")
    site.rotated = "rotated-jwt"

    def login_meanwhile(request: httpx.Request) -> httpx.Response:
        states.save_raw("email", newer)
        return site(request)

    service = _service(tmp_path, site)
    service._transport = httpx.MockTransport(login_meanwhile)
    asyncio.run(service.find("Клиент1"))
    assert states.load_raw("email") == newer


@pytest.mark.parametrize("mode", ["queued_created", "turn_created", "no_queue_field"])
def test_queued_creation_is_never_adopted(tmp_path: Path, site: FakeKotbot, mode: str) -> None:
    site.create_mode = mode
    assert _candidates(_service(tmp_path, site)) == ["#new2@agency_client"]
    assert site.count("/api/cabinet/rename") == 0


def test_second_card_during_recheck_stops_adoption(tmp_path: Path, site: FakeKotbot) -> None:
    pauses = 0

    async def add_manual_on_recheck(_: float) -> None:
        nonlocal pauses
        pauses += 1
        if pauses == 2:
            site.add_card()

    service = _service(tmp_path, site)
    service._sleep = add_manual_on_recheck
    assert _candidates(service) == ["#new2@agency_client", "#new3@agency_client"]
    assert site.count("/api/cabinet/rename") == 0


@pytest.mark.parametrize("hours", [0, 25])
def test_renamed_new_card_is_offered_too(tmp_path: Path, site: FakeKotbot, hours: int) -> None:
    clock = Clock()
    site.create_mode = "created_then_timeout"
    _step(_service(tmp_path, site, clock))
    # Оператор успел назвать наш кабинет по-своему.
    site.cards["2"] = ("Имя от руки", site.cards["2"][1])
    clock.now += hours * 3600
    site.create_mode = "ok"
    assert _candidates(_service(tmp_path, site, clock)) == ["#new2@agency_client"]
    assert site.count("/cabinet/new/vkads") == 1


def test_lone_card_named_by_hand_is_not_adopted(tmp_path: Path, site: FakeKotbot) -> None:
    site.create_mode = "silent"

    async def add_manual(_: float) -> None:
        site.cards["9"] = ("Имя от руки", "#manual9@agency_client")

    service = _service(tmp_path, site)
    service._sleep = add_manual
    assert _candidates(service) == ["#manual9@agency_client"]


def test_rejected_cards_do_not_shorten_the_pending_window(tmp_path: Path, site: FakeKotbot) -> None:
    clock = Clock()
    site.create_mode = "timeout"
    _step(_service(tmp_path, site, clock))
    site.add_card()
    site.add_card()
    # Отказ от одного оставляет второй на выбор.
    assert _candidates(_service(tmp_path, site, clock), reject_refs=("new2@agency_client",)) == [
        "#new3@agency_client"
    ]
    service = _service(tmp_path, site, clock)
    with pytest.raises(FlowError) as error:
        asyncio.run(service.create(NAME, TAX_ID, "Клиент1", reject_refs=("#new3@agency_client",)))
    assert error.value.step == "cabinet_pending"
    # Отказ запомнен: больше не спрашиваем, но и раньше суток не создаём.
    assert _step(_service(tmp_path, site, clock)) == "cabinet_pending"
    assert site.count("/cabinet/new/vkads") == 1

    clock.now += 25 * 3600
    site.create_mode = "ok"
    assert _create(_service(tmp_path, site, clock)).external_ref == "#new4@agency_client"


def test_cards_of_other_platforms_are_ignored() -> None:
    def card(number: int, platform: str) -> str:
        return (
            f'<div class="cabinet-card"><div class="cabinet_name">'
            f'<a href="/cabinet/union/{platform}/{number}">Имя</a></div>'
            f'<div class="cabinet_id" data-id="{number}">#a{number}@agency_client</div></div>'
        )

    assert [c.kotbot_id for c in parse_cards(card(1, "vkads") + card(2, "avitoads"))] == ["1"]


def test_known_taxpayer_is_reused(tmp_path: Path, site: FakeKotbot) -> None:
    site.taxpayer_items = f'<div class="item" data-value="42">Тестов Т. Т., {TAX_ID}</div>'
    _create(_service(tmp_path, site))
    assert site.count("/cabinet/create_taxpayer") == 0
    assert next(f for f in site.forms if "create_cabinet" in f)["taxpayer"] == "42"


def test_lost_session(tmp_path: Path, site: FakeKotbot) -> None:
    site.create_mode = "session_lost"
    with pytest.raises(ReauthRequired):
        _create(_service(tmp_path, site))
    site.anonymous = True
    with pytest.raises(ReauthRequired):
        asyncio.run(_service(tmp_path, site).find("Клиент1"))
    # После нового входа создание проходит: отказ без входа ничего не создал.
    site.anonymous, site.create_mode = False, "ok"
    assert _create(_service(tmp_path, site)).title == "Клиент1"


@pytest.mark.parametrize("renewed", [True, False])
def test_dead_session_is_renewed_once(tmp_path: Path, site: FakeKotbot, renewed: bool) -> None:
    site.anonymous = True
    logins = 0

    async def relogin() -> bool:
        nonlocal logins
        logins += 1
        site.anonymous = not renewed
        StateStore(KEY, str(tmp_path)).save_raw("email", _state(value="new-jwt"))
        return True

    service = _service(tmp_path, site, relogin=relogin)
    if renewed:
        assert _create(service).title == "Клиент1"
        assert site.cookies[-1] == "SESSION_JWT=new-jwt"
    else:
        with pytest.raises(ReauthRequired):
            _create(service)
    assert logins == 1


def test_session_lost_while_waiting_does_not_create_twice(tmp_path: Path, site: FakeKotbot) -> None:
    async def relogin() -> bool:
        site.anonymous = False
        return True

    async def lose_session(_: float) -> None:
        site.anonymous = not site.cookies[-1].endswith("seen")
        site.cookies.append("seen")

    service = _service(tmp_path, site, relogin=relogin)
    service._sleep = lose_session
    assert _candidates(service) == ["#new2@agency_client"]
    assert site.count("/cabinet/new/vkads") == 1


@pytest.mark.parametrize(
    "state",
    [_state(domain="evil.example"), _state(expires=1), _state(name="other"), b'{"cookies": []}'],
)
def test_unusable_cookie_means_reauth_without_requests(tmp_path: Path, state: bytes) -> None:
    StateStore(KEY, str(tmp_path)).save_raw("email", state)
    site = FakeKotbot()
    with pytest.raises(ReauthRequired):
        _create(_service(tmp_path, site))
    assert site.calls == []


def test_missing_head_account_is_not_configured(tmp_path: Path, site: FakeKotbot) -> None:
    with pytest.raises(NotConfiguredError):
        _create(_service(tmp_path, site, head=""))
    assert site.calls == []


def test_find(tmp_path: Path, site: FakeKotbot) -> None:
    service = _service(tmp_path, site)
    assert asyncio.run(service.find("Клиент1")) is None
    assert asyncio.run(service.find("Старый")) == Advertiser("#old1@agency_client", "Старый")


@pytest.mark.parametrize("html", ["", '<div class="cabinet-card"><b>x</b></div>'])
def test_unreadable_list_is_a_failure_not_an_empty_list(html: str) -> None:
    with pytest.raises(FlowError) as error:
        parse_cards(html)
    assert error.value.step == "list_cabinets"


@pytest.mark.parametrize(
    ("name", "tax_id", "kind", "last"),
    [
        (NAME, TAX_ID, "PHYSICAL", "Тестов"),
        (f"ИП {NAME}", TAX_ID, "INDIVIDUAL", "Тестов"),
        ("ООО Пример", "0000000000", "LEGAL", ""),
    ],
)
def test_taxpayer_kind(name: str, tax_id: str, kind: str, last: str) -> None:
    form = taxpayer_form(name, tax_id)
    assert (form["tintype"], form["lastname"]) == (kind, last)


def test_person_without_first_name_is_refused() -> None:
    with pytest.raises(FlowError):
        taxpayer_form("Тестов", TAX_ID)
