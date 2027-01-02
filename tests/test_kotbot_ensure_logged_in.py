"""`ensure_logged_in()`: живая сессия ads.vk.ru перед каждым действием (spec §4.2).

1. сохранённая сессия VK;
2. протухла → вход по сохранённым кредам (код или капча → НЕ повторяем);
3. не вышло → `ReauthRequired`.

Почта сюда не входит: она открывает kotbot.ru, а не ads.vk.ru. Браузера нет.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from kotbot.adsvk_flow import FlowError
from kotbot.backend import LoginOutcome, SessionCheck
from kotbot.service import AuthError, KotbotAutomation, ReauthRequired
from kotbot.store import CredentialStore, StateStore


class FakeBackend:
    """Бэкенд с настраиваемыми исходами проверки сессии и релогина по стратегиям."""

    def __init__(
        self,
        checks: dict[str, SessionCheck] | None = None,
        logins: dict[str, LoginOutcome] | None = None,
    ) -> None:
        self._checks = checks or {}
        self._logins = logins or {}
        self.check_calls: list[tuple[str, bytes]] = []
        self.login_calls: list[tuple[str, str, str]] = []
        self.closed: list[object] = []

    async def check_session(self, strategy: str, storage_state: bytes) -> SessionCheck:
        self.check_calls.append((strategy, storage_state))
        return self._checks.get(strategy, SessionCheck(logged_in=False))

    async def login(self, strategy: str, login: str, password: str) -> LoginOutcome:
        self.login_calls.append((strategy, login, password))
        return self._logins.get(strategy, LoginOutcome(status="error", error_code="login_failed"))

    async def submit_code(self, attempt: object, code: str) -> LoginOutcome:
        raise AssertionError("ensure_logged_in не должен спрашивать код")

    async def close_attempt(self, attempt: object) -> None:
        self.closed.append(attempt)


def _make(
    tmp_path: Path, backend: FakeBackend, *, key: str | None = None
) -> tuple[KotbotAutomation, CredentialStore, StateStore]:
    secret = Fernet.generate_key().decode("ascii") if key is None else key
    credentials = CredentialStore(secret, str(tmp_path))
    states = StateStore(secret, str(tmp_path))
    return KotbotAutomation(credentials, states, backend), credentials, states


def _vk_flag(automation: KotbotAutomation) -> bool:
    strategies = automation.health()["strategies"]
    assert isinstance(strategies, dict)
    return bool(strategies["vk"]["needs_reauth"])


def test_saved_vk_session_is_used_and_refreshed(tmp_path: Path) -> None:
    backend = FakeBackend(checks={"vk": SessionCheck(logged_in=True, storage_state=b"fresh-vk")})
    automation, _, states = _make(tmp_path, backend)
    states.save_raw("vk", b"stored-vk")
    automation.mark_reauth_needed("vk")

    asyncio.run(automation.ensure_logged_in())
    assert backend.check_calls == [("vk", b"stored-vk")]
    assert states.load_raw("vk") == b"fresh-vk"
    assert backend.login_calls == []
    assert _vk_flag(automation) is False


def test_alive_email_session_does_not_open_ads_cabinet(tmp_path: Path) -> None:
    backend = FakeBackend(
        checks={"email": SessionCheck(logged_in=True)}, logins={"email": LoginOutcome(status="ok")}
    )
    automation, credentials, states = _make(tmp_path, backend)
    states.save_raw("email", b"stored-email")
    credentials.save("email", "user@example.com", "secret")

    with pytest.raises(ReauthRequired):
        asyncio.run(automation.ensure_logged_in())
    assert backend.check_calls == []
    assert backend.login_calls == []


def test_newer_login_is_not_overwritten_by_checked_state(tmp_path: Path) -> None:
    automation, _, states = _make(tmp_path, backend := FakeBackend())
    states.save_raw("vk", b"stored-vk")

    async def check(strategy: str, storage_state: bytes) -> SessionCheck:
        states.save_raw("vk", b"newer-login")
        return SessionCheck(logged_in=True, storage_state=b"refreshed-old")

    backend.check_session = check  # type: ignore[method-assign]
    asyncio.run(automation.ensure_logged_in())
    assert states.load_raw("vk") == b"newer-login"


def test_relogin_with_saved_credentials(tmp_path: Path) -> None:
    backend = FakeBackend(logins={"vk": LoginOutcome(status="ok", storage_state=b"vk-state")})
    automation, credentials, states = _make(tmp_path, backend)
    states.save_raw("vk", b"stored-vk")
    credentials.save("vk", "+79990000000", "secret")

    asyncio.run(automation.ensure_logged_in())
    assert backend.login_calls == [("vk", "+79990000000", "secret")]
    assert states.load_raw("vk") == b"vk-state"


@pytest.mark.parametrize(
    "outcome",
    [
        LoginOutcome(status="code_required", attempt="parked-flow"),
        LoginOutcome(status="error", error_code="captcha_required"),
    ],
)
def test_refused_relogin_is_not_repeated(tmp_path: Path, outcome: LoginOutcome) -> None:
    # Код спросить некому, а повторы грозят блокировкой аккаунта.
    backend = FakeBackend(logins={"vk": outcome})
    automation, credentials, _ = _make(tmp_path, backend)
    credentials.save("vk", "+79990000000", "secret")

    for _ in range(2):
        with pytest.raises(ReauthRequired):
            asyncio.run(automation.ensure_logged_in())
    assert len(backend.login_calls) == 1
    assert backend.closed == ([outcome.attempt] if outcome.attempt else [])
    assert _vk_flag(automation) is True


def test_busy_browser_is_not_a_lost_session(tmp_path: Path) -> None:
    backend = FakeBackend(logins={"vk": LoginOutcome(status="error", error_code="browser_busy")})
    automation, credentials, _ = _make(tmp_path, backend)
    credentials.save("vk", "+79990000000", "secret")

    with pytest.raises(FlowError) as error:
        asyncio.run(automation.ensure_logged_in())
    assert error.value.step == "browser_busy"
    assert _vk_flag(automation) is False


def test_nothing_saved_needs_operator(tmp_path: Path) -> None:
    backend = FakeBackend()
    automation, _, _ = _make(tmp_path, backend)
    with pytest.raises(ReauthRequired):
        asyncio.run(automation.ensure_logged_in())
    assert (backend.check_calls, backend.login_calls) == ([], [])


def test_ensure_logged_in_requires_configured_service(tmp_path: Path) -> None:
    backend = FakeBackend()
    automation, _, _ = _make(tmp_path, backend, key="")

    with pytest.raises(AuthError) as exc:
        asyncio.run(automation.ensure_logged_in())
    assert exc.value.code == "not_configured"
