"""Проверка данных, с которыми Telegram открывает мини-приложение (`initData`).

Алгоритм: https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app
Подпись доказывает, что строку выдал Telegram нашему боту. Повтор той же строки в течение
часа допустим: одноразовых меток в ней нет, а страница может перезагрузиться. Поэтому
срок жизни ограничен, а отзыв сессий гасит и более ранние строки (`issued_before`).

Саму строку в журнал не пишем: она работает как пропуск.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import parse_qsl

MAX_AGE_SECONDS = 3600
# Часы сервера и Telegram могут немного расходиться.
_FUTURE_SKEW_SECONDS = 60


class InitDataError(ValueError):
    """Строке нельзя верить. `code`: `init_data_invalid` | `init_data_expired`."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class TelegramVisitor:
    user_id: int
    auth_date: int

    def issued_before(self, boundary: datetime | None) -> bool:
        """Строка выдана до отзыва сессий: новый вход по ней обошёл бы отзыв."""
        if boundary is None:
            return False
        aware = boundary if boundary.tzinfo is not None else boundary.replace(tzinfo=UTC)
        return self.auth_date < int(aware.timestamp())


def verify_init_data(init_data: str, bot_token: str, *, now: int | None = None) -> TelegramVisitor:
    """Проверить подпись и возраст, вернуть, кто открыл приложение."""
    # Пустым токеном подпись посчитает кто угодно.
    if not bot_token:
        raise InitDataError("init_data_invalid")
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True)
    except ValueError:
        raise InitDataError("init_data_invalid") from None
    fields = dict(pairs)
    signature = fields.pop("hash", "")
    if len(fields) + 1 != len(pairs) or not signature:
        raise InitDataError("init_data_invalid")
    check_string = "\n".join(f"{key}={fields[key]}" for key in sorted(fields))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected.encode(), signature.encode()):
        raise InitDataError("init_data_invalid")

    try:
        auth_date = int(fields["auth_date"])
        user = json.loads(fields["user"])
        user_id = user["id"]
    except (KeyError, TypeError, ValueError):
        raise InitDataError("init_data_invalid") from None
    if type(user_id) is not int or user_id <= 0:
        raise InitDataError("init_data_invalid")
    current = int(time.time()) if now is None else now
    if auth_date > current + _FUTURE_SKEW_SECONDS:
        raise InitDataError("init_data_invalid")
    if current - auth_date > MAX_AGE_SECONDS:
        raise InitDataError("init_data_expired")
    return TelegramVisitor(user_id=user_id, auth_date=auth_date)
