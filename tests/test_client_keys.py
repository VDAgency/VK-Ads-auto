"""Ключи рекламного кабинета от клиента и оператора, способ «Разрешить» (spec 2027-01-02 §6)."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import services.ad_accounts as ad_accounts
import services.client_keys as client_keys
import services.vk_oauth_code as vk_oauth_code
from bot import key_requests_client
from config.settings import get_settings
from cryptography.fernet import Fernet
from db.models import AdAccount, Brief, Campaign, Client, KeyRequest
from db.repositories import find_active_ad_account_by_external_id
from httpx import AsyncClient
from integrations.vk_oauth import (
    VkOAuthInvalidCredentials,
    VkOAuthRejected,
    VkOAuthToken,
    VkOAuthTokenLimit,
    VkOAuthUnavailable,
    exchange_code,
)
from pydantic import SecretStr
from services.ad_accounts import refresh_account_token
from services.auth_magiclink import generate_token
from services.notifier import register_operator_notifier, reset_operator_notifier
from services.secret_box import SecretBox
from services.session_token import generate_session
from services.vk_identity import InvalidTokenError, VkIdentity, VkUnreachableError
from sqlalchemy import select

from tests._clients_db import Maker, with_api

KEYS = {"client_id": "pair-id-1", "client_secret": "pair-secret-1"}
SECRETS = ("pair-id-1", "pair-secret-1", "access-", "refresh-", "code-secret")
OWN = "/api/v1/cabinet/connection"
START = f"{OWN}/oauth/start"
CALLBACK = "/api/v1/vk/callback"

Scenario = Callable[[AsyncClient, Maker], Awaitable[None]]


class _Vk:
    def __init__(self) -> None:
        self.cabinet = "10000001"
        self.issue_error: Exception | None = None
        self.identity_error: Exception | None = None
        self.calls: list[str] = []
        self.notices: list[str] = []

    def token(self, kind: str) -> VkOAuthToken:
        self.calls.append(kind)
        if self.issue_error is not None:
            raise self.issue_error
        number = len(self.calls)
        return VkOAuthToken(
            SecretStr(f"access-{number}"),
            SecretStr(f"refresh-{number}"),
            datetime.now(UTC) + timedelta(hours=24),
        )


@pytest.fixture(autouse=True)
def vk(monkeypatch: pytest.MonkeyPatch) -> Any:
    fake = _Vk()

    async def issue(_id: str, _secret: str) -> VkOAuthToken:
        return fake.token("pair")

    async def exchange(_code: str, _id: str) -> VkOAuthToken:
        return fake.token("code")

    async def identity(_token: str) -> VkIdentity:
        if fake.identity_error is not None:
            raise fake.identity_error
        return VkIdentity(fake.cabinet, "u@agency_client", "Студия", "active")

    async def balance(_token: str) -> str:
        return "10.00"

    async def notice(text: str, buttons: object = ()) -> None:
        fake.notices.append(text)

    monkeypatch.setattr(client_keys, "request_own_account_token", issue)
    monkeypatch.setattr(client_keys, "fetch_identity", identity)
    monkeypatch.setattr(vk_oauth_code, "exchange_code", exchange)
    monkeypatch.setattr(ad_accounts, "fetch_identity", identity)
    monkeypatch.setattr(ad_accounts, "fetch_balance", balance)
    cfg = get_settings()
    monkeypatch.setattr(cfg, "vk_ads_secret_key", SecretStr(Fernet.generate_key().decode()))
    monkeypatch.setattr(cfg, "vk_ads_client_id", SecretStr("our-app"))
    monkeypatch.setattr(cfg, "vk_ads_client_secret", SecretStr("our-app-secret"))
    monkeypatch.setattr(cfg, "public_base_url", "https://site.test")
    monkeypatch.setattr(cfg, "vk_oauth_code_enabled", False)
    register_operator_notifier(notice)
    yield fake
    reset_operator_notifier()


def _run(scenario: Scenario, *, admin: bool = False, login: int | None = 1) -> None:
    async def prepared(http: AsyncClient, maker: Maker) -> None:
        async with maker() as session:
            session.add_all(
                [
                    Client(id=1, account_id=1, full_name="Иван", connection_method="client_keys"),
                    Client(id=2, account_id=1, full_name="Пётр"),
                    Client(id=3, account_id=2, full_name="Чужой тенант"),
                ]
            )
            await session.commit()
        if login is not None:
            _login(http, login)
        await scenario(http, maker)

    asyncio.run(with_api(prepared, admin=admin))


def _login(http: AsyncClient, client_id: int) -> None:
    secret = get_settings().secret_key.get_secret_value()
    http.cookies.set("cabinet_session", generate_session(client_id, secret))


async def _account(maker: Maker, **values: Any) -> int:
    """Готовый рекламный кабинет с прежним доступом."""
    async with maker() as session:
        row = AdAccount(
            account_id=1,
            title="Прежний",
            external_id="10000001",
            token_encrypted="old",
            health="unauthorized",
            **values,
        )
        session.add(row)
        await session.commit()
        return row.id


async def _accounts(maker: Maker) -> list[AdAccount]:
    async with maker() as session:
        return list((await session.execute(select(AdAccount).order_by(AdAccount.id))).scalars())


def _decrypt(value: str | None) -> str:
    assert value is not None
    return SecretBox(get_settings().vk_ads_secret_key.get_secret_value()).decrypt(value)


def _code(response: httpx.Response) -> tuple[int, str]:
    detail = response.json()["detail"]
    if isinstance(detail, str):
        return response.status_code, detail
    assert detail["message"]
    return response.status_code, detail["code"]


def test_client_connects_and_secrets_stay_hidden(vk: _Vk, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)

    async def scenario(http: AsyncClient, maker: Maker) -> None:
        before = (await http.get(OWN)).json()
        assert (before["state"], before["keys_expected"]) == ("waiting_keys", True)
        async with maker() as session:
            session.add(Brief(id=1, account_id=1, client_id=1, variant="individual", payload={}))
            session.add(
                KeyRequest(
                    id=1, account_id=1, client_id=1, status="sent", message_text="t", random_id=1
                )
            )
            await session.commit()

        response = await http.post(f"{OWN}/keys", json=KEYS)
        assert response.status_code == 200, response.text
        body = response.json()
        assert set(body) == {
            "state",
            "title",
            "hint",
            "method",
            "keys_expected",
            "consent_expected",
            "cabinet_title",
            "cabinet_number",
        }
        assert (body["state"], body["keys_expected"]) == ("connected", False)
        assert body["cabinet_number"] == "10000001"

        [row] = await _accounts(maker)
        assert (row.client_id, row.health) == (1, "healthy")
        assert _decrypt(row.oauth_client_secret_encrypted) == "pair-secret-1"
        assert row.token_expires_at is not None
        async with maker() as session:
            request = await session.get(KeyRequest, 1)
            assert request is not None and request.status == "cancelled"
        assert vk.notices == [
            "✅ Клиент «Иван»: рекламный кабинет подключён, кампания готова к проверке."
        ]
        exposed = response.text + caplog.text + "".join(vk.notices)
        assert not [secret for secret in SECRETS if secret in exposed]

    _run(scenario)


def test_replacement_keeps_binding_and_campaigns(vk: _Vk) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        account_id = await _account(maker, client_id=1)
        async with maker() as session:
            session.add(Brief(id=1, account_id=1, client_id=1, variant="individual", payload={}))
            await session.flush()
            session.add(
                Campaign(
                    id=1,
                    account_id=1,
                    brief_id=1,
                    client_id=1,
                    ad_account_id=account_id,
                    status="launched",
                    objective="x",
                )
            )
            await session.commit()
        state = (await http.get(OWN)).json()
        assert (state["state"], state["keys_expected"]) == ("attention", True)
        assert (await http.post(f"{OWN}/keys", json=KEYS)).json()["state"] == "connected"
        [row] = await _accounts(maker)
        assert (row.id, row.client_id) == (account_id, 1)
        assert _decrypt(row.token_encrypted) == "access-1"
        async with maker() as session:
            campaign = await session.get(Campaign, 1)
            assert campaign is not None and campaign.ad_account_id == account_id
        # Реклама уже идёт: звать запускать её ещё раз нельзя.
        assert vk.notices == ["✅ Клиент «Иван»: рекламный кабинет подключён."]

    _run(scenario)


@pytest.mark.parametrize(("owner", "code"), [(2, "other_client"), (None, "needs_operator")])
def test_client_cannot_take_foreign_or_shared_account(
    vk: _Vk, owner: int | None, code: str
) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _account(maker, client_id=owner)
        # Клиент не может подтвердить передачу общего кабинета за оператора.
        response = await http.post(f"{OWN}/keys", json=KEYS | {"take_shared": True})
        assert _code(response) == (409, code)
        assert "Пётр" not in response.text
        [row] = await _accounts(maker)
        assert (row.client_id, row.token_encrypted) == (owner, "old")
        assert len(vk.notices) == 1 and "Иван" in vk.notices[0] and "10000001" in vk.notices[0]

    _run(scenario)


@pytest.mark.parametrize("base", ["/api/v1/admin", "/api/v1"])
def test_operator_binds_shared_account_only_explicitly(vk: _Vk, base: str) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        account_id = await _account(maker, client_id=None)
        url = f"{base}/clients/1/keys"
        assert _code(await http.post(url, json=KEYS)) == (409, "needs_operator")
        assert vk.notices == []
        bound = await http.post(url, json=KEYS | {"take_shared": True})
        assert bound.status_code == 200, bound.text
        assert bound.json()["ad_account"]["id"] == account_id
        # Чужой кабинет не отдаём и с подтверждением.
        other = await http.post(f"{base}/clients/2/keys", json=KEYS | {"take_shared": True})
        assert _code(other) == (409, "other_client")
        assert (await _accounts(maker))[0].client_id == 1
        assert _code(await http.post(f"{base}/clients/3/keys", json=KEYS)) == (
            404,
            "client_not_found",
        )

    _run(scenario, admin="admin" in base, login=None)


@pytest.mark.parametrize(
    ("issue", "identity", "expected"),
    [
        (VkOAuthInvalidCredentials("x"), None, (422, "bad_keys")),
        (VkOAuthTokenLimit("x"), None, (422, "token_limit")),
        (VkOAuthUnavailable("x"), None, (503, "vk_unavailable")),
        (None, InvalidTokenError("x"), (422, "bad_keys")),
        (None, VkUnreachableError("x"), (503, "vk_unavailable")),
    ],
)
def test_vk_refusals(
    vk: _Vk, issue: Exception | None, identity: Exception | None, expected: tuple[int, str]
) -> None:
    vk.issue_error, vk.identity_error = issue, identity

    async def scenario(http: AsyncClient, maker: Maker) -> None:
        assert _code(await http.post(f"{OWN}/keys", json=KEYS)) == expected
        assert await _accounts(maker) == []

    _run(scenario)


def test_attempts_are_limited_per_client(vk: _Vk) -> None:
    vk.issue_error = VkOAuthInvalidCredentials("x")

    async def scenario(http: AsyncClient, maker: Maker) -> None:
        for _ in range(5):
            assert (await http.post(f"{OWN}/keys", json=KEYS)).status_code == 422
        assert _code(await http.post(f"{OWN}/keys", json=KEYS)) == (429, "too_many_attempts")
        assert len(vk.calls) == 5
        assert (await http.post("/api/v1/clients/1/keys", json=KEYS)).status_code == 422
        _login(http, 2)
        assert (await http.post(f"{OWN}/keys", json=KEYS)).status_code == 422

    _run(scenario)


def test_session_is_required_and_archived_client_is_refused(vk: _Vk) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        assert (await http.get(OWN)).status_code == 401
        assert (await http.post(f"{OWN}/keys", json=KEYS)).status_code == 401
        assert (await http.post("/api/v1/admin/clients/1/keys", json=KEYS)).status_code == 401
        async with maker() as session:
            client = await session.get(Client, 1)
            assert client is not None
            client.archived_at = datetime.now(UTC)
            await session.commit()
        refused = await http.post("/api/v1/clients/1/keys", json=KEYS)
        assert _code(refused) == (409, "client_archived")
        _login(http, 1)
        assert (await http.post(f"{OWN}/keys", json=KEYS)).status_code == 403
        assert vk.calls == []

    _run(scenario, login=None)


def test_keys_do_not_go_to_another_person_of_the_browser(vk: _Vk) -> None:
    """Страница открыта по ссылке Петра, а в соседней вкладке вошёл Иван."""

    async def scenario(http: AsyncClient, maker: Maker) -> None:
        secret = get_settings().secret_key.get_secret_value()
        foreign, own = generate_token(2, secret), generate_token(1, secret)
        for path in (OWN, f"{OWN}/keys"):
            method = "GET" if path == OWN else "POST"
            body = None if path == OWN else KEYS
            refused = await http.request(method, path, params={"token": foreign}, json=body)
            assert refused.status_code == 401
        assert vk.calls == []
        assert (await http.get(OWN, params={"token": own})).status_code == 200
        http.cookies.clear()
        assert (await http.get(OWN, params={"token": own})).status_code == 401

    _run(scenario)


def test_client_archived_while_vk_answers(vk: _Vk, monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        async def slow_identity(_token: str) -> VkIdentity:
            async with maker() as session:
                client = await session.get(Client, 1)
                assert client is not None
                client.archived_at = datetime.now(UTC)
                await session.commit()
            return VkIdentity("10000001", None, "Студия", "active")

        monkeypatch.setattr(client_keys, "fetch_identity", slow_identity)
        response = await http.post("/api/v1/clients/1/keys", json=KEYS)
        assert _code(response) == (409, "client_archived")
        assert await _accounts(maker) == []

    _run(scenario)


@pytest.mark.parametrize(("owner", "status"), [(1, 200), (2, 409)])
def test_simultaneous_submissions(
    vk: _Vk, monkeypatch: pytest.MonkeyPatch, owner: int, status: int
) -> None:
    """Второй запрос успел завести тот же кабинет между нашей проверкой и записью."""

    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _account(maker, client_id=owner)
        real = find_active_ad_account_by_external_id
        looked: list[int] = []

        async def late(*args: Any) -> AdAccount | None:
            looked.append(1)
            return None if len(looked) == 1 else await real(*args)

        monkeypatch.setattr(ad_accounts, "find_active_ad_account_by_external_id", late)
        response = await http.post(f"{OWN}/keys", json=KEYS)
        assert response.status_code == status, response.text
        [row] = await _accounts(maker)
        assert row.client_id == owner
        assert (row.token_encrypted == "old") is (status == 409)

    _run(scenario)


def test_client_view_hides_operator_details() -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        async with maker() as session:
            session.add(
                KeyRequest(
                    account_id=1,
                    client_id=2,
                    status="create_failed",
                    message_text="t",
                    random_id=1,
                    last_error="internal detail",
                )
            )
            await session.commit()
        response = await http.get(OWN)
        body = response.json()
        assert (body["state"], body["method"]) == ("creating", "specialist")
        assert (body["keys_expected"], body["consent_expected"]) == (False, False)
        assert "kotbot" not in response.text and "internal detail" not in response.text

    _run(scenario, login=2)


def test_single_token_answer_warns_about_one_day(vk: _Vk) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        response = await http.post(
            "/api/v1/ad-accounts", json={"token": "access-single", "client_id": 1}
        )
        assert response.status_code == 201, response.text
        assert "сутки" in response.json()["note"]
        assert "access-single" not in response.text
        assert vk.notices == ["✅ Клиент «Иван»: рекламный кабинет подключён."]

    _run(scenario)


# --- «Разрешить» ----------------------------------------------------------------


def test_oauth_routes_are_absent_when_flag_is_off() -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        for logged_in in (True, False):
            if not logged_in:
                http.cookies.clear()
            assert (await http.post(START)).status_code == 404
            assert (await http.get(CALLBACK, params={"code": "c"})).status_code == 404

    _run(scenario)


@pytest.fixture
def oauth_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "vk_oauth_code_enabled", True)


async def _start(http: AsyncClient) -> str:
    response = await http.post(START)
    assert response.status_code == 200, response.text
    url = urlsplit(response.json()["url"])
    query = parse_qs(url.query)
    assert f"{url.scheme}://{url.netloc}{url.path}" == "https://ads.vk.com/hq/settings/access"
    assert query["redirect_uri"] == ["https://site.test/api/v1/vk/callback"]
    assert query["scope"] == ["read_ads,read_payments,create_ads"]
    assert (query["response_type"], query["client_id"]) == (["code"], ["our-app"])
    assert "our-app-secret" not in response.text
    return str(query["state"][0])


async def _return(http: AsyncClient, **params: str) -> str:
    response = await http.get(CALLBACK, params=params)
    assert response.status_code == 303
    target = response.headers["location"]
    prefix = "https://site.test/cabinet.html?connect="
    assert target.startswith(prefix)
    result = str(target.removeprefix(prefix))
    assert result.replace("_", "").isalpha()
    return result


def test_consent_connects_once(vk: _Vk, oauth_on: None) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        # Прежде кабинет был подключён парой клиента: продлевать новый токен ею нельзя.
        await _account(maker, client_id=1, oauth_client_secret_encrypted="old-pair")
        state = await _start(http)
        assert await _return(http, code="code-secret", state=state) == "connected"
        assert await _return(http, code="code-secret", state=state) == "expired"
        assert vk.calls == ["code"]
        [row] = await _accounts(maker)
        assert _decrypt(row.token_encrypted) == "access-1"
        assert row.oauth_client_secret_encrypted is None
        assert len(vk.notices) == 1

    _run(scenario)


def test_consent_token_is_renewed_with_our_application(
    vk: _Vk, oauth_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    used: list[tuple[str, str]] = []

    async def refresh(_refresh: str, app_id: str, app_secret: str) -> VkOAuthToken:
        used.append((app_id, app_secret))
        return vk.token("refresh")

    monkeypatch.setattr(ad_accounts, "refresh_agency_token", refresh)

    async def scenario(http: AsyncClient, maker: Maker) -> None:
        assert await _return(http, code="c", state=await _start(http)) == "connected"
        async with maker() as session:
            await refresh_account_token(session, 1, 1)
        assert used == [("our-app", "our-app-secret")]

    _run(scenario)


def test_consent_state_is_protected(
    vk: _Vk, oauth_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        state = await _start(http)
        http.cookies.clear()
        assert await _return(http, code="c", state=state) == "login"
        _login(http, 2)
        assert await _return(http, code="c", state=state) == "other_session"
        _login(http, 1)
        for broken in ("", "x", "привет", state + "0", state.replace(":1:", ":2:", 1)):
            assert await _return(http, code="c", state=broken) == "expired"

        newer = await _start(http)  # новая попытка гасит прежнюю
        assert await _return(http, code="c", state=state) == "expired"
        now = time.time()
        with monkeypatch.context() as patch:
            patch.setattr(time, "time", lambda: now + 601)
            assert await _return(http, code="c", state=newer) == "expired"
        assert await _return(http, error="access_denied", state=newer) == "denied"
        assert await _return(http, code="c", state=newer) == "expired"
        assert vk.calls == []
        assert await _accounts(maker) == []

    _run(scenario)


@pytest.mark.parametrize(
    ("error", "result"),
    [
        (VkOAuthRejected("x"), "failed"),
        (VkOAuthUnavailable("x"), "vk_unavailable"),
        (VkOAuthTokenLimit("x"), "token_limit"),
    ],
)
def test_consent_exchange_refused(vk: _Vk, oauth_on: None, error: Exception, result: str) -> None:
    vk.issue_error = error

    async def scenario(http: AsyncClient, maker: Maker) -> None:
        assert await _return(http, code="c", state=await _start(http)) == result

    _run(scenario)


def test_consent_does_not_take_shared_account(vk: _Vk, oauth_on: None) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _account(maker, client_id=None)
        assert await _return(http, code="c", state=await _start(http)) == "needs_operator"
        assert (await _accounts(maker))[0].client_id is None

    _run(scenario)


@pytest.mark.parametrize(
    ("path", "query"),
    [(CALLBACK, "code=code-secret&state=s"), ("/api/v1/cabinet", "x=1&token=code-secret")],
)
def test_access_log_hides_secrets_of_the_address(path: str, query: str) -> None:
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        "",
        0,
        '%s - "%s %s HTTP/%s" %d',
        ("ip", "GET", f"{path}?{query}", "1.1", 303),
        None,
    )
    assert logging.getLogger("uvicorn.access").filter(record)
    assert "code-secret" not in record.getMessage()
    assert path in record.getMessage()


def test_exchange_sends_documented_form() -> None:
    seen: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(f"{request.method} {request.url} {request.content.decode()}")
        return httpx.Response(
            200, json={"access_token": "a", "refresh_token": "r", "expires_in": 86400}
        )

    async def scenario() -> None:
        async with AsyncClient(transport=httpx.MockTransport(answer)) as http:
            token = await exchange_code("abc", "app", client=http)
        assert token.access_token.get_secret_value() == "a"

    asyncio.run(scenario())
    assert seen == [
        "POST https://ads.vk.com/api/v2/oauth2/token.json "
        "grant_type=authorization_code&code=abc&client_id=app"
    ]


# --- одновременная работа с одним кабинетом ---------------------------------------


async def _enter_keys(maker: Maker, client_id: int = 1) -> None:
    async with maker() as session:
        await client_keys.connect_by_keys(
            session,
            1,
            client_id,
            oauth_client_id=SecretStr("new-pair"),
            oauth_client_secret=SecretStr("new-secret"),
            by_operator=False,
        )


def _seal(value: str) -> str:
    return SecretBox(get_settings().vk_ads_secret_key.get_secret_value()).encrypt(value)


async def _old_access(maker: Maker, **values: Any) -> int:
    account_id = await _account(maker, client_id=1, **values)
    async with maker() as session:
        row = await session.get(AdAccount, account_id)
        assert row is not None
        row.token_encrypted, row.health = _seal("stale"), "healthy"
        await session.commit()
    return account_id


@pytest.mark.parametrize("answer", ["rejected", "unreachable"])
def test_health_check_of_old_token_does_not_touch_new_keys(
    vk: _Vk, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        account_id = await _old_access(maker)

        async def identity(token: str) -> VkIdentity:
            if token != "stale":
                return VkIdentity("10000001", None, "Студия", "active")
            await _enter_keys(maker)
            raise InvalidTokenError("x") if answer == "rejected" else VkUnreachableError("x")

        monkeypatch.setattr(ad_accounts, "fetch_identity", identity)
        async with maker() as session:
            view = await ad_accounts.check_health(session, 1, account_id)
            await session.commit()
        assert view.health == "healthy"
        [row] = await _accounts(maker)
        assert (row.health, _decrypt(row.token_encrypted)) == ("healthy", "access-1")
        assert vk.notices == ["✅ Клиент «Иван»: рекламный кабинет подключён."]

    _run(scenario)


@pytest.mark.parametrize("refused", [False, True])
def test_refresh_of_old_token_does_not_touch_new_keys(
    vk: _Vk, monkeypatch: pytest.MonkeyPatch, refused: bool
) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        account_id = await _old_access(maker, refresh_encrypted=_seal("stale-refresh"))

        async def identity(token: str) -> VkIdentity:
            if token == "stale":
                raise InvalidTokenError("x")
            return VkIdentity("10000001", None, "Студия", "active")

        async def refresh(_refresh: str, _id: str, _secret: str) -> VkOAuthToken:
            await _enter_keys(maker)
            if refused:
                raise VkOAuthRejected("x")
            return VkOAuthToken(SecretStr("late"), SecretStr("late-r"), datetime.now(UTC))

        monkeypatch.setattr(ad_accounts, "fetch_identity", identity)
        monkeypatch.setattr(ad_accounts, "refresh_agency_token", refresh)
        async with maker() as session:
            await ad_accounts.check_health(session, 1, account_id)
            await session.commit()
        [row] = await _accounts(maker)
        assert row.health == "healthy"
        assert _decrypt(row.token_encrypted) == "access-1"
        assert _decrypt(row.refresh_encrypted) == "refresh-1"
        assert len(vk.notices) == 1

    _run(scenario)


def test_launch_refusal_of_old_token_does_not_kill_new_keys(vk: _Vk) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        account_id = await _old_access(maker)
        await _enter_keys(maker)
        async with maker() as session:
            await ad_accounts.mark_unauthorized(
                session, 1, account_id, "x", used_token=SecretStr("stale")
            )
            await session.commit()
        assert (await _accounts(maker))[0].health == "healthy"
        async with maker() as session:
            await ad_accounts.mark_unauthorized(
                session, 1, account_id, "x", used_token=SecretStr("access-1")
            )
            await session.commit()
        assert (await _accounts(maker))[0].health == "unauthorized"

    _run(scenario)


def test_client_is_locked_before_account_and_after_vk(
    vk: _Vk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Порядок блокировок один для всех путей, и под ними нет походов в VK."""
    steps: list[str] = []

    def spy(name: str) -> None:
        real = getattr(ad_accounts, name)

        async def wrapped(*args: Any, **kwargs: Any) -> Any:
            steps.append(name)
            return await real(*args, **kwargs)

        monkeypatch.setattr(ad_accounts, name, wrapped)

    for name in ("fetch_balance", "lock_client", "lock_ad_account", "create_ad_account"):
        spy(name)

    async def scenario(http: AsyncClient, maker: Maker) -> None:
        async with maker() as session:
            view = await ad_accounts.add_account(session, 1, "manual", client_id=1)
            await session.commit()
        assert steps == ["fetch_balance", "lock_client", "create_ad_account"]
        steps.clear()
        await _enter_keys(maker)
        assert steps == ["fetch_balance", "lock_client", "lock_ad_account"]
        steps.clear()
        async with maker() as session:
            await ad_accounts.set_account_client(session, 1, view.id, 2)
        assert steps == ["lock_client", "lock_ad_account"]

    _run(scenario)


def test_archived_client_gets_no_account(vk: _Vk) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        account_id = await _account(maker, client_id=None)
        async with maker() as session:
            client = await session.get(Client, 1)
            assert client is not None
            client.archived_at = datetime.now(UTC)
            await session.commit()
        vk.cabinet = "10000002"
        added = await http.post("/api/v1/ad-accounts", json={"token": "manual-t", "client_id": 1})
        assert _code(added) == (409, "client_archived")
        bound = await http.patch(f"/api/v1/ad-accounts/{account_id}/client", json={"client_id": 1})
        assert _code(bound) == (409, "client_archived")
        [row] = await _accounts(maker)
        assert row.client_id is None
        assert vk.notices == []

    _run(scenario, login=None)


def test_simultaneous_manual_adding_is_a_duplicate(
    vk: _Vk, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _account(maker)

        async def nothing(*_args: Any) -> None:
            return None

        monkeypatch.setattr(ad_accounts, "find_active_ad_account_by_external_id", nothing)
        response = await http.post("/api/v1/ad-accounts", json={"token": "manual-t"})
        assert _code(response) == (409, "duplicate_account")

    _run(scenario)


def test_rebinding_to_the_same_client_is_silent(vk: _Vk) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        account_id = await _old_access(maker)
        url = f"/api/v1/ad-accounts/{account_id}/client"
        assert (await http.patch(url, json={"client_id": 1})).status_code == 200
        assert vk.notices == []
        assert (await http.patch(url, json={"client_id": 2})).status_code == 200
        assert vk.notices == ["✅ Клиент «Пётр»: рекламный кабинет подключён."]

    _run(scenario)


@pytest.mark.parametrize("by_operator", [False, True])
def test_token_limit_text_does_not_promise_tomorrow(by_operator: bool) -> None:
    text = client_keys.ClientKeysError("token_limit", by_operator=by_operator).message
    assert "завтра" not in text and "новые ключи" in text
    assert "завтра" not in key_requests_client._REASONS["token_limit"]


def test_caddy_drops_consent_code_from_its_logs() -> None:
    """Без `log` в блоке сайта Caddy всё равно пишет адрес запроса, если ядро не ответило."""
    caddyfile = (Path(__file__).resolve().parents[1] / "infra" / "Caddyfile").read_text("utf-8")
    options = caddyfile.split("vk-ads-auto.ru, www", 1)[0]
    rule = options.split("request>uri query {", 1)[1].split("}", 1)[0].split()
    assert rule == ["delete", "code", "delete", "state", "delete", "token"]
