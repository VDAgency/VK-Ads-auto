"""KotbotAutomation — state machine авторизации kotbot (spec §4, §4.1).

Держит хранилища (креды + storage_state), браузерный бэкенд и pending-попытки
входа с TTL 300с: браузер «паркуется» на странице челленджа, оператор вводит код
в Telegram, бот доносит его через `POST /auth/code`. Флаги `needs_reauth`
взводятся, когда неинтерактивный релогин невозможен (`ensure_logged_in`,
ступень 3), и сбрасываются успешной авторизацией.

Ошибки — `AuthError(code)` (как в userbot): API-слой превращает их в 400.
"""

from __future__ import annotations

import logging
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass

from kotbot.adsvk_flow import FlowError
from kotbot.backend import AutomationBackend, LoginOutcome
from kotbot.store import CredentialStore, StateStore

logger = logging.getLogger(__name__)

# Стратегии входа на kotbot.ru (spec §1: почта+пароль и VK-аккаунт).
STRATEGIES = ("email", "vk")

# Сколько живёт припаркованный браузерный флоу в ожидании кода (spec §4.1).
_ATTEMPT_TTL_SECONDS = 300.0

# Сбой сети kotbot ничего не говорит о пароле: флаг `needs_reauth` по нему не взводим.
_NETWORK_FAILURE = ("email", "flow_failed")


class AuthError(Exception):
    """Ошибка авторизации; `code` — короткий машинный код для API-ответа."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code


class ReauthRequired(Exception):
    """Все ступени `ensure_logged_in` мимо: нужна ручная авторизация оператором.

    API-слой отвечает на неё 409 `{detail: "reauth_required"}` (spec §4.2 п.4).
    """


@dataclass(frozen=True, slots=True)
class AuthResult:
    """Успешный итог шага авторизации (ошибки идут исключением `AuthError`)."""

    status: str  # "ok" | "code_required"
    attempt_id: str | None = None
    hint: str = ""


@dataclass(slots=True)
class _PendingAttempt:
    """Припаркованный флоу входа: ждём код от оператора до дедлайна."""

    attempt: object | None
    deadline: float
    strategy: str
    login: str
    password: str


class KotbotAutomation:
    """Фасад авторизации: хранилища + бэкенд + pending-попытки + needs_reauth."""

    def __init__(
        self,
        credentials: CredentialStore,
        states: StateStore,
        backend: AutomationBackend,
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._credentials = credentials
        self._states = states
        self._backend = backend
        self._clock = clock
        self._pending: dict[str, _PendingAttempt] = {}
        self._needs_reauth: dict[str, bool] = {}

    async def auth_start(self, strategy: str, login: str, password: str) -> AuthResult:
        """Начать вход стратегией: ok | code_required(attempt_id) | AuthError."""
        if strategy not in STRATEGIES:
            raise AuthError("invalid_strategy")
        self._require_configured()
        # Брошенный на экране кода вход держит браузер: без этого новый вход ждал бы зря.
        await self.prune_expired()
        outcome = await self._backend.login(strategy, login, password)
        if outcome.status == "ok":
            self._persist_success(strategy, login, password, outcome)
            return AuthResult(status="ok")
        if outcome.status == "code_required":
            attempt_id = secrets.token_urlsafe(16)
            self._pending[attempt_id] = _PendingAttempt(
                attempt=outcome.attempt,
                deadline=self._clock() + _ATTEMPT_TTL_SECONDS,
                strategy=strategy,
                login=login,
                password=password,
            )
            return AuthResult(status="code_required", attempt_id=attempt_id, hint=outcome.hint)
        raise AuthError(outcome.error_code or "login_failed")

    async def auth_code(self, attempt_id: str, code: str) -> AuthResult:
        """Донести код подтверждения до припаркованного флоу."""
        self._require_configured()
        await self.prune_expired()
        pending = self._pending.get(attempt_id)
        if pending is None:
            # Неизвестный или уже вычищенный по TTL attempt — для оператора одно и то же.
            raise AuthError("attempt_expired")
        outcome = await self._backend.submit_code(pending.attempt, code)
        if outcome.status == "ok":
            self._pending.pop(attempt_id, None)
            self._persist_success(pending.strategy, pending.login, pending.password, outcome)
            return AuthResult(status="ok")
        error_code = outcome.error_code or "code_invalid"
        if error_code != "code_invalid":
            # Невосстановимая ошибка — освобождаем браузерный флоу.
            self._pending.pop(attempt_id, None)
            await self._backend.close_attempt(pending.attempt)
        # code_invalid — оставляем попытку живой: оператор может ввести код ещё раз.
        raise AuthError(error_code)

    async def ensure_logged_in(self) -> None:
        """Гарантировать живую сессию ads.vk.ru перед действием с кампаниями.

        Сохранённая сессия VK → вход по сохранённым кредам → `ReauthRequired`. Почта сюда
        не входит: она открывает kotbot.ru. Занятый браузер: `FlowError("browser_busy")`.
        """
        self._require_configured()
        await self.prune_expired()
        state = self._states.load_raw("vk")
        if state is not None:
            check = await self._backend.check_session("vk", state)
            if check.logged_in:
                # Пока проверяли, оператор мог войти заново: его сессию не затираем.
                if check.storage_state is not None and self._states.load_raw("vk") == state:
                    self._states.save_raw("vk", check.storage_state)
                self._needs_reauth["vk"] = False
                return
        if await self._relogin("vk"):
            return
        logger.warning("kotbot: сессии ads.vk.ru нет, нужна ручная авторизация")
        raise ReauthRequired("reauth_required")

    async def relogin_email(self) -> bool:
        """Войти в kotbot.ru заново сохранёнными почтой и паролем, без оператора.

        Зовут, когда сессия уже не принята: без кредов помочь может только оператор.
        """
        if not self._credentials.has("email"):
            self.mark_reauth_needed("email")
        return await self._relogin("email")

    async def _relogin(self, strategy: str) -> bool:
        """Одна попытка входа сохранёнными кредами; после отказа ждём оператора."""
        if self._needs_reauth.get(strategy, False):
            return False
        credentials = self._credentials.load(strategy)
        if credentials is None:
            return False
        login, password = credentials
        outcome = await self._backend.login(strategy, login, password)
        if outcome.status == "ok":
            self._persist_success(strategy, login, password, outcome)
            logger.info("kotbot: скриптовый релогин стратегией %s удался", strategy)
            return True
        if outcome.status == "code_required":
            # Кода спросить некому — освобождаем припаркованный флоу.
            await self._backend.close_attempt(outcome.attempt)
        logger.warning(
            "kotbot: релогин стратегией %s невозможен неинтерактивно (%s)",
            strategy,
            outcome.error_code or outcome.status,
        )
        if outcome.error_code == "browser_busy":
            raise FlowError("browser_busy")
        if (strategy, outcome.error_code) != _NETWORK_FAILURE:
            self.mark_reauth_needed(strategy)
        return False

    def health(self) -> dict[str, object]:
        """Состояние стратегий (spec §4.1): дёшево — файлы + кеш-флаги, без браузера."""
        strategies: dict[str, dict[str, bool]] = {}
        for strategy in STRATEGIES:
            strategies[strategy] = {
                "has_credentials": self._credentials.has(strategy),
                "has_state": self._states.has(strategy),
                "needs_reauth": self._needs_reauth.get(strategy, False),
            }
        alive = {
            name: flags["has_state"] and not flags["needs_reauth"]
            for name, flags in strategies.items()
        }
        # По `healthy` ядро выбирает канал кампаний, а они живут в ads.vk.ru, куда
        # пускает только вход VK. Почта открывает kotbot.ru, это отдельный признак.
        return {
            "healthy": alive["vk"],
            "site_authorized": alive["email"],
            "strategies": strategies,
        }

    async def shutdown(self) -> None:
        """Освободить ресурсы бэкенда на остановке сервиса (закрыть браузер).

        Бэкенд без `close` (заглушка, фейк в тестах) — ничего не делаем.
        """
        close = getattr(self._backend, "close", None)
        if close is not None:
            await close()

    def mark_reauth_needed(self, strategy: str) -> None:
        """Взвести флаг «нужна повторная авторизация» (ensure_logged_in, K-PR3)."""
        self._needs_reauth[strategy] = True

    def _persist_success(
        self, strategy: str, login: str, password: str, outcome: LoginOutcome
    ) -> None:
        """Успешный вход: сохранить креды и storage_state (если бэкенд его вернул).

        `NullBackend` каркаса storage_state не отдаёт — файл состояния появится
        с реальным Playwright-бэкендом (K-PR3).
        """
        self._credentials.save(strategy, login, password)
        if outcome.storage_state is not None:
            self._states.save_raw(strategy, outcome.storage_state)
        self._needs_reauth[strategy] = False

    async def prune_expired(self) -> None:
        """Вычистить просроченные попытки и освободить их браузерные флоу."""
        now = self._clock()
        expired = [key for key, pending in self._pending.items() if pending.deadline <= now]
        for key in expired:
            pending = self._pending.pop(key)
            await self._backend.close_attempt(pending.attempt)

    def _require_configured(self) -> None:
        """Пустой KOTBOT_SECRET_KEY → 400 `not_configured` (spec §4)."""
        if not (self._credentials.configured and self._states.configured):
            raise AuthError("not_configured")
