"""Подключение Telegram к личному кабинету клиента (spec 2027-01-02, раздел 7, У7).

Клиент берёт в кабинете ссылку `t.me/<бот>?start=c_<код>`. Код случайный, в базе только
хеш, живёт 15 минут, одноразовый. Бот сначала показывает, к чьему кабинету подключает
(`preview_link`, код не тратится), и только после согласия зовёт `connect_telegram`.

Функции не коммитят: это делает роутер.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from config.settings import get_settings
from db.clients import lock_client
from db.models import Client
from db.sign_in import find_client_by_telegram_user, lock_client_by_link_hash
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from services.client_access import can_log_in
from services.notifier import mask_pii

LINK_TTL = timedelta(minutes=15)
# По приставке бот отличает этот код от других параметров /start.
START_PREFIX = "c_"


class TelegramLinkError(Exception):
    """`code`: `bot_not_configured` | `link_code_invalid` | `telegram_taken` | `access_revoked`."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class LinkPreview:
    """Чей это кабинет, без полных данных: ссылку мог открыть посторонний."""

    name: str | None
    email: str | None


def _hash(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


async def _lock_still_allowed(session: AsyncSession, client: Client) -> None:
    """Заблокировать клиента и убедиться, что доступ не отозвали, пока шёл запрос.

    Иначе новый код или новая cookie вернули бы отозванный доступ.
    """
    boundary = client.sessions_valid_from
    locked = await lock_client(session, client.account_id, client.id)
    if locked is None or locked.sessions_valid_from != boundary or not can_log_in(locked):
        raise TelegramLinkError("access_revoked")


async def create_link(session: AsyncSession, client: Client) -> str:
    """Выдать ссылку на бота. Прежний код клиента перестаёт действовать."""
    username = get_settings().bot_username
    if not username:
        raise TelegramLinkError("bot_not_configured")
    await _lock_still_allowed(session, client)
    # 32 символа из [A-Za-z0-9_-]; вместе с приставкой укладывается в 64 символа /start.
    code = secrets.token_urlsafe(24)
    client.telegram_link_hash = _hash(code)
    client.telegram_link_expires_at = datetime.now(UTC) + LINK_TTL
    await session.flush()
    return f"https://t.me/{username}?start={START_PREFIX}{code}"


async def disconnect_telegram(session: AsyncSession, client: Client) -> datetime:
    """Отключить Telegram и завершить все сессии: часть их открыта через него.

    Возвращает границу отзыва. Она в следующей секунде: время выпуска в токенах хранится
    в секундах, иначе уцелела бы сессия, открытая в ту же секунду. Cookie этого
    устройства выпускайте с этим же временем, и она заработает сразу.
    """
    await _lock_still_allowed(session, client)
    boundary = datetime.now(UTC).replace(microsecond=0) + timedelta(seconds=1)
    client.sessions_valid_from = boundary
    client.telegram_user_id = None
    _spend_code(client)
    await session.flush()
    return boundary


def _spend_code(client: Client) -> None:
    client.telegram_link_hash = None
    client.telegram_link_expires_at = None


async def _client_by_code(session: AsyncSession, account_id: int, code: str) -> Client:
    now = datetime.now(UTC)
    client = await lock_client_by_link_hash(
        session, account_id, _hash(code.removeprefix(START_PREFIX)), now
    )
    # Отзыв доступа код стирает, отдельно сверять его с границей сессий не нужно.
    if client is None or not can_log_in(client):
        raise TelegramLinkError("link_code_invalid")
    return client


async def preview_link(session: AsyncSession, account_id: int, code: str) -> LinkPreview:
    """Кого показать в вопросе «Подключить этот Telegram?». Код остаётся действующим."""
    client = await _client_by_code(session, account_id, code)
    first, *rest = (client.full_name or "").split() or [""]
    name = f"{first} {rest[0][0]}." if rest else first
    return LinkPreview(name=name or None, email=mask_pii(client.email) if client.email else None)


async def connect_telegram(
    session: AsyncSession, account_id: int, code: str, telegram_user_id: int
) -> None:
    """Связать Telegram с клиентом и потратить код. При отказе код не тратится."""
    client = await _client_by_code(session, account_id, code)
    owner = await find_client_by_telegram_user(session, account_id, telegram_user_id)
    if owner is not None and owner.id != client.id:
        raise TelegramLinkError("telegram_taken")
    try:
        async with session.begin_nested():
            client.telegram_user_id = telegram_user_id
            _spend_code(client)
    except IntegrityError:
        # Тот же Telegram параллельно подключили к другому клиенту.
        raise TelegramLinkError("telegram_taken") from None
