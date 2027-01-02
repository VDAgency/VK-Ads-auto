"""Вход на kotbot.ru по почте на поддельном транспорте: сеть не используется."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest
from cryptography.fernet import Fernet
from kotbot.backend import LoginOutcome
from kotbot.browser import BrowserHandle, PlaywrightBackend
from kotbot.config import KotbotSettings
from kotbot.service import AuthError, KotbotAutomation
from kotbot.site import KotbotSite, session_cookie
from kotbot.store import CredentialStore, StateStore

MAIL, PASSWORD, JWT = "user@example.com", "fake-pass", "fake-jwt"
FORM = (
    '<form method="post" action="/cabinet/enter"><input type="hidden" name="csrf" value="t1">'
    '<input type="email" name="who"><input type="password" name="pw">'
    '<input type="submit" value="Войти"></form>'
)
SET_COOKIE = {"set-cookie": f"SESSION_JWT={JWT}; Path=/; HttpOnly"}


class FakeSite:
    """kotbot.ru: форма, обработчик входа и кабинет за кукой."""

    def __init__(self, form: str = FORM) -> None:
        self.form = form
        self.requests: list[httpx.Request] = []
        self.answer: httpx.Response | None = None
        self.accepts_cookie = True
        self.offline = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.offline:
            raise httpx.ConnectError("offline", request=request)
        path = request.url.path
        if path == "/cabinet/login":
            return httpx.Response(200, text=f'<a href="/cabinet/login/indep">VK</a>{self.form}')
        if path == "/cabinet":
            if self.accepts_cookie and f"SESSION_JWT={JWT}" in request.headers.get("cookie", ""):
                return httpx.Response(200, text='<a href="/logout">Выйти</a>')
            return httpx.Response(302, headers={"location": "/cabinet/login"})
        assert path == "/cabinet/enter", path
        if self.answer is not None:
            return self.answer
        fields = {key: value[0] for key, value in parse_qs(request.content.decode()).items()}
        if fields == {"csrf": "t1", "who": MAIL, "pw": PASSWORD}:
            return httpx.Response(302, headers={"location": "/cabinet", **SET_COOKIE})
        return httpx.Response(302, headers={"location": "/cabinet/login"})

    def posts(self) -> list[httpx.Request]:
        return [request for request in self.requests if request.method == "POST"]


def _site(fake: FakeSite) -> KotbotSite:
    return KotbotSite("https://kotbot.ru", transport=httpx.MockTransport(fake))


def _login(fake: FakeSite, password: str = PASSWORD) -> LoginOutcome:
    return asyncio.run(_site(fake).login(MAIL, password))


def _automation(tmp_path: Path, fake: FakeSite) -> tuple[KotbotAutomation, StateStore]:
    key = Fernet.generate_key().decode("ascii")
    settings = KotbotSettings(secret_key=key, secrets_dir=str(tmp_path))
    states = StateStore(key, str(tmp_path))
    backend = PlaywrightBackend(settings, _NoBrowser(), _site(fake))
    return KotbotAutomation(CredentialStore(key, str(tmp_path)), states, backend), states


class _NoBrowser:
    async def launch(self, *, headless: bool, channel: str, args: Sequence[str]) -> BrowserHandle:
        raise AssertionError("вход по почте не должен поднимать браузер")


def test_login_stores_readable_session(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    fake = FakeSite()
    outcome = _login(fake)
    assert outcome.status == "ok"
    assert outcome.storage_state is not None
    cookie = session_cookie(outcome.storage_state, "kotbot.ru", 0)
    assert cookie is not None and cookie["value"] == JWT
    assert json.loads(outcome.storage_state)["cookies"][0]["domain"] == "kotbot.ru"
    assert asyncio.run(_site(fake).check(outcome.storage_state, 0)).logged_in is True
    for secret in (PASSWORD, JWT, MAIL, "csrf"):
        assert secret not in caplog.text


def test_wrong_password() -> None:
    outcome = _login(FakeSite(), "wrong")
    assert (outcome.status, outcome.error_code) == ("error", "invalid_credentials")
    assert outcome.storage_state is None


def test_cookie_without_cabinet_is_not_a_success() -> None:
    fake = FakeSite()
    fake.accepts_cookie = False
    assert _login(fake).status == "error"


@pytest.mark.parametrize(
    "form",
    [
        "<p>Обновляемся</p>",
        FORM + FORM,
        FORM.replace('<input type="email" name="who">', '<input name="a"><input name="b">'),
        FORM.replace('name="who"', ""),
        FORM.replace('method="post"', ""),
        FORM.replace("/cabinet/enter", "https://evil.example/enter"),
        FORM.replace("/cabinet/enter", "http://kotbot.ru/cabinet/enter"),
    ],
    ids=["none", "two forms", "two logins", "no name", "get", "other host", "plain http"],
)
def test_unrecognised_form_never_gets_the_password(form: str) -> None:
    fake = FakeSite(form)
    assert _login(fake).error_code == "flow_failed"
    assert fake.posts() == []


def test_captcha_stops_before_the_password() -> None:
    fake = FakeSite(FORM + '<div class="smart-captcha"></div>')
    assert _login(fake).error_code == "captcha_required"
    assert fake.posts() == []
    # Упоминание в скрипте капчей не считается.
    assert _login(FakeSite(FORM + '<script src="/captcha.js">captcha</script>')).status == "ok"


@pytest.mark.parametrize("status", [302, 307, 308])
def test_password_and_cookies_stay_on_the_same_host(status: int) -> None:
    fake = FakeSite()
    target = "https://evil.example/x" if status == 302 else "/cabinet/enter"
    fake.answer = httpx.Response(status, headers={"location": target})
    assert _login(fake).status == "error"
    assert len(fake.posts()) == 1
    assert {request.url.host for request in fake.requests} == {"kotbot.ru"}


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        (httpx.Response(500), "flow_failed"),
        (httpx.Response(403), "login_failed"),
        (httpx.Response(200, text='<div class="g-recaptcha"></div>'), "captcha_required"),
    ],
)
def test_other_failures(answer: httpx.Response, code: str) -> None:
    fake = FakeSite()
    fake.answer = answer
    assert _login(fake).error_code == code


def test_email_login_keeps_vk_session_and_health(tmp_path: Path) -> None:
    automation, states = _automation(tmp_path, FakeSite())
    states.save_raw("vk", b"vk-state")

    asyncio.run(automation.auth_start("email", MAIL, PASSWORD))
    assert states.load_raw("vk") == b"vk-state"
    health = automation.health()["strategies"]
    assert isinstance(health, dict)
    assert health["email"] == {"has_credentials": True, "has_state": True, "needs_reauth": False}


def test_relogin_stops_after_refusal_but_not_after_network_failure(tmp_path: Path) -> None:
    fake = FakeSite()
    automation, _ = _automation(tmp_path, fake)

    async def scenario() -> None:
        assert await automation.relogin_email() is False  # кредов ещё нет
        assert fake.requests == []
        await automation.auth_start("email", MAIL, PASSWORD)
        fake.offline = True
        assert await automation.relogin_email() is False
        fake.offline = False
        assert await automation.relogin_email() is True
        fake.answer = httpx.Response(200, text="Неверный пароль")
        assert await automation.relogin_email() is False
        sent = len(fake.posts())
        # Пароль больше не подходит: до нового входа оператора не повторяем.
        assert await automation.relogin_email() is False
        assert len(fake.posts()) == sent
        with pytest.raises(AuthError) as error:
            await automation.auth_start("email", MAIL, PASSWORD)
        assert error.value.code == "invalid_credentials"

    asyncio.run(scenario())


def test_dead_email_session_without_credentials_needs_operator(tmp_path: Path) -> None:
    automation, states = _automation(tmp_path, FakeSite())
    states.save_raw("email", b'{"cookies": []}')
    assert automation.health()["site_authorized"] is True
    assert asyncio.run(automation.relogin_email()) is False
    assert automation.health()["site_authorized"] is False
