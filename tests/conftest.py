"""Общие фикстуры pytest.

`core.api.rate_limit` держит лимитеры как модульные синглтоны (скользящее окно
в памяти процесса, см. докстринг модуля). Ключ — IP клиента; и `TestClient`,
и `httpx.AsyncClient` с `ASGITransport` подставляют один и тот же фиксированный
IP, поэтому без сброса тесты из разных файлов, дергающие один и тот же
rate-limited эндпоинт (`/admin/login`, `/cabinet/login`, ...), делят общий
счётчик попыток и могут словить неожиданный 429 из-за чужих вызовов, сделанных
раньше в этом же процессе pytest.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from typing import Any

import pytest
from aiogram.fsm.storage.memory import MemoryStorage
from bot import screen, step_secrets
from config.settings import get_settings
from core.api.rate_limit import (
    _brief_limiter,
    _cabinet_auth_limiter,
    _client_keys_limiter,
    _materials_limiter,
    _miniapp_limiter,
    _password_recovery_limiter,
)
from pydantic import SecretStr

# Telegram ID, которым во множестве тестов подделывают admin-сессию/логин
# (`generate_admin_session(555, ...)`) — сложившаяся конвенция тестов, не
# связанная с реальными ID в `.env`.
_FAKE_ADMIN_TELEGRAM_ID = 555


@pytest.fixture(autouse=True)
def _reset_rate_limiters() -> Iterator[None]:
    """Сбросить лимитеры перед каждым тестом — изоляция от соседних тестов."""
    _brief_limiter.reset()
    _cabinet_auth_limiter.reset()
    _client_keys_limiter.reset()
    _password_recovery_limiter.reset()
    _miniapp_limiter.reset()
    _materials_limiter.reset()
    yield


@pytest.fixture(autouse=True)
def _allow_fake_admin_operator(monkeypatch: pytest.MonkeyPatch) -> None:
    """Разрешить тестовый Telegram ID 555 как оператора на время теста.

    С spec 2026-08-31 `require_admin` и `/admin/login` сверяются со списком
    `OPERATOR_TELEGRAM_IDS` (config/settings.py), а не только с подписью
    токена/паролем — иначе оператор, убранный из списка, продолжал бы
    заходить по старой сессии или паролю. Настоящий список читается из
    `.env` и тестового ID 555 в нём нет — без этой фикстуры сломались бы все
    тесты, подделывающие admin-сессию через `generate_admin_session(555, ...)`.
    Тест, который проверяет именно отзыв доступа, сам сужает список обратно
    (`monkeypatch.setattr(get_settings(), "operator_telegram_ids", ...)`) —
    это применится поверх данной фикстуры и откатится вместе с ней.
    """
    settings = get_settings()
    monkeypatch.setattr(
        settings,
        "operator_telegram_ids",
        settings.operator_telegram_ids | {_FAKE_ADMIN_TELEGRAM_ID},
    )


@pytest.fixture(autouse=True)
def _no_real_notifications(monkeypatch: pytest.MonkeyPatch) -> None:
    """Уведомления клиенту уходят из любого теста с анкетой или запуском: на машине с
    настоящим `.env` это были бы настоящие письма и сообщения."""
    settings = get_settings()
    monkeypatch.setattr(settings, "smtp_host", "")
    monkeypatch.setattr(settings, "bot_token", SecretStr(""))


@pytest.fixture(autouse=True)
def _bot_screens(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Тесты отдельных хендлеров читают показанные экраны из `message.answers` дубля.

    Настоящий слой экранов (правка одного сообщения, кнопки навигации, прерывание
    ввода) проверяют модули с `REAL_SCREEN = True` — через диспетчер целиком.
    """
    screen.configure(MemoryStorage())
    if not getattr(request.module, "REAL_SCREEN", False):

        async def show(target: Any, text: str, reply_markup: Any = None, **kwargs: Any) -> None:
            message = getattr(target, "message", target)
            extra = {"parse_mode": kwargs["parse_mode"]} if kwargs.get("parse_mode") else {}
            await message.answer(text, reply_markup=reply_markup, **extra)
            if message is not target:
                await target.answer()

        def note(target: Any, text: str) -> None:
            # `note` синхронна, а `answer` дубля ничего не ждёт: один шаг — и текст записан.
            with contextlib.suppress(StopIteration):
                getattr(target, "message", target).answer(text).send(None)

        async def busy(target: Any, text: str = "") -> None:
            """«⏳» в дублях не виден: тесты хендлеров смотрят на итоговый ответ."""

        monkeypatch.setattr(screen, "show", show)
        monkeypatch.setattr(screen, "busy", busy)
        monkeypatch.setattr(screen, "note", note)
    yield
    step_secrets._values.clear()
