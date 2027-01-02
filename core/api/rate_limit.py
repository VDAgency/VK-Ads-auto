"""Лёгкий rate-limit для публичных эндпоинтов (напр. приём брифа).

Скользящее окно в памяти процесса: достаточно для single-instance деплоя ядра
(один контейнер API). При переходе на несколько реплик — заменить на Redis
(инкремент с TTL). Ключ — IP клиента; при отсутствии IP лимит не применяется.
"""

from __future__ import annotations

import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request


class SlidingWindowLimiter:
    """Ограничитель «N запросов за окно секунд» по ключу (обычно IP)."""

    def __init__(self, max_requests: int, window_seconds: float) -> None:
        self._max = max_requests
        self._window = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str, now: float | None = None) -> bool:
        """True — запрос разрешён (и учтён); False — лимит превышен."""
        current = time.monotonic() if now is None else now
        hits = self._hits[key]
        threshold = current - self._window
        while hits and hits[0] <= threshold:
            hits.popleft()
        if len(hits) >= self._max:
            return False
        hits.append(current)
        return True

    def reset(self) -> None:
        """Сбросить накопленные попытки.

        Нужен тестам: лимитер — модульный синглтон, без сброса тесты из разных
        файлов делят один и тот же счётчик по IP (см. `tests/conftest.py`).
        """
        self._hits.clear()


# 30 запросов в минуту на IP — приём брифа (см. plan PR#4).
_brief_limiter = SlidingWindowLimiter(max_requests=30, window_seconds=60.0)


def brief_rate_limit(request: Request) -> None:
    """FastAPI-зависимость: 429, если IP превысил лимит приёма брифа."""
    client = request.client
    if client is None:  # TestClient без host — не лимитируем
        return
    if not _brief_limiter.check(client.host):
        raise HTTPException(status_code=429, detail="Слишком много запросов, попробуйте позже.")


# Ввод ключей рекламного кабинета: 5 попыток за 15 минут на клиента (У22). У VK не больше
# пяти живых токенов на пару ключей, лишние попытки их съедают.
_client_keys_limiter = SlidingWindowLimiter(max_requests=5, window_seconds=15 * 60.0)


def check_client_keys_limit(client_id: int, *, by_operator: bool) -> None:
    """429 на шестую попытку. У клиента и оператора счёт раздельный: ошибки клиента не
    должны мешать оператору ввести ключи за него."""
    if not _client_keys_limiter.check(f"{'operator' if by_operator else 'client'}:{client_id}"):
        raise HTTPException(
            status_code=429,
            detail={
                "code": "too_many_attempts",
                "message": "Слишком много попыток. Попробуйте снова через 15 минут.",
            },
        )


# 30 открытий мини-приложения в минуту на IP. Счётчик отдельный: за одним адресом
# мобильной сети сидят многие, и их открытия не должны съедать попытки входа в формах.
_miniapp_limiter = SlidingWindowLimiter(max_requests=30, window_seconds=60.0)


def miniapp_rate_limit(request: Request) -> None:
    """FastAPI-зависимость: 429 на частые входы из Telegram."""
    client = request.client
    if client is None:
        return
    if not _miniapp_limiter.check(client.host):
        raise HTTPException(status_code=429, detail="Слишком много попыток, попробуйте позже.")


# 5 запросов за 15 минут на IP — письмо со ссылкой на новый пароль оператора.
_password_recovery_limiter = SlidingWindowLimiter(max_requests=5, window_seconds=900.0)


def password_recovery_rate_limit(request: Request) -> None:
    """FastAPI-зависимость: 429 на частые запросы письма для восстановления пароля."""
    client = request.client
    if client is None:
        return
    if not _password_recovery_limiter.check(client.host):
        raise HTTPException(status_code=429, detail="Слишком много попыток, попробуйте позже.")


# 60 файлов за 10 минут на IP — загрузка материалов.
_materials_limiter = SlidingWindowLimiter(max_requests=60, window_seconds=600.0)


def materials_rate_limit(request: Request) -> None:
    """FastAPI-зависимость: 429, если с одного IP загружают слишком много файлов."""
    client = request.client
    if client is None:
        return
    if not _materials_limiter.check(client.host):
        raise HTTPException(status_code=429, detail="Слишком много файлов, попробуйте позже.")


# 10 запросов в минуту на IP — вход/установка пароля кабинета (защита от перебора).
_cabinet_auth_limiter = SlidingWindowLimiter(max_requests=10, window_seconds=60.0)


def cabinet_auth_rate_limit(request: Request) -> None:
    """FastAPI-зависимость: 429 на частые попытки логина/установки пароля кабинета."""
    client = request.client
    if client is None:
        return
    if not _cabinet_auth_limiter.check(client.host):
        raise HTTPException(status_code=429, detail="Слишком много попыток, попробуйте позже.")
