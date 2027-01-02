"""Способ «Разрешить»: согласие клиента на странице VK (spec 2027-01-02 §6.2, У19).

Выключен флагом `VK_OAUTH_CODE_ENABLED`. VERIFY: вживую схема не проверена.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from datetime import UTC, datetime, timedelta

from config.settings import Settings, get_settings
from db.clients import lock_client
from db.models import Client
from integrations.vk_oauth import (
    VkOAuthError,
    VkOAuthTokenLimit,
    VkOAuthUnavailable,
    consent_url,
    exchange_code,
)
from sqlalchemy.ext.asyncio import AsyncSession

from services.ad_accounts import AdAccountView
from services.client_errors import ClientError
from services.client_keys import (
    TOKEN_LIMIT,
    VK_UNAVAILABLE,
    ClientKeysError,
    connect_issued_token,
)
from services.secret_box import NotConfiguredError, SecretBox

CALLBACK_PATH = "/api/v1/vk/callback"
STATE_TTL_SECONDS = 600
_PURPOSE = "vkoauth"

DENIED = "denied"
EXPIRED = "expired"
OTHER_SESSION = "other_session"
FAILED = "failed"


class OAuthCodeError(Exception):
    """Подключить не вышло. `code` — короткий итог для страницы личного кабинета."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _sign(payload: str, secret: str) -> str:
    return hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()


def _hash(state: str) -> str:
    return hashlib.sha256(state.encode()).hexdigest()


def _state_client(state: str, secret: str) -> int | None:
    """Какому клиенту выдан `state`. `None` — подделан или просрочен."""
    payload, _, signature = state.rpartition(":")
    # Байты: `compare_digest` со строками падает на не-ASCII из адреса.
    if not hmac.compare_digest(signature.encode(), _sign(payload, secret).encode()):
        return None
    purpose, client_id, expires, _nonce = payload.split(":")
    if purpose != _PURPOSE or int(expires) < int(time.time()):
        return None
    return int(client_id)


async def start_consent(
    session: AsyncSession, client: Client, *, settings: Settings | None = None
) -> str:
    """Адрес страницы согласия VK. Прежний незавершённый `state` клиента гаснет. Коммитит.

    `NotConfiguredError` — не заданы ключи нашего приложения или ключ шифрования.
    """
    cfg = settings or get_settings()
    app_id = cfg.vk_ads_client_id.get_secret_value().strip()
    if (
        not app_id
        or not cfg.vk_ads_client_secret.get_secret_value().strip()
        or not SecretBox(cfg.vk_ads_secret_key.get_secret_value()).configured
    ):
        raise NotConfiguredError("VK application keys are not configured")
    now = int(time.time())
    payload = f"{_PURPOSE}:{client.id}:{now + STATE_TTL_SECONDS}:{secrets.token_urlsafe(16)}"
    state = f"{payload}:{_sign(payload, cfg.secret_key.get_secret_value())}"
    client.oauth_state_hash = _hash(state)
    client.oauth_state_expires_at = datetime.now(UTC) + timedelta(seconds=STATE_TTL_SECONDS)
    await session.commit()
    return consent_url(app_id, f"{cfg.public_base_url}{CALLBACK_PATH}", state)


async def _consume_state(
    session: AsyncSession, account_id: int, client_id: int, state: str, secret: str
) -> None:
    """Погасить `state`. Второй возврат с ним же получит `expired`."""
    owner = _state_client(state, secret)
    if owner is None:
        raise OAuthCodeError(EXPIRED)
    if owner != client_id:
        raise OAuthCodeError(OTHER_SESSION)
    # Блокировка строки: из двух одновременных возвратов пройдёт один.
    client = await lock_client(session, account_id, client_id)
    if client is None or not hmac.compare_digest(client.oauth_state_hash or "", _hash(state)):
        raise OAuthCodeError(EXPIRED)
    client.oauth_state_hash = None
    client.oauth_state_expires_at = None
    await session.commit()


async def finish_consent(
    session: AsyncSession,
    account_id: int,
    client_id: int,
    *,
    code: str,
    state: str,
    settings: Settings | None = None,
) -> AdAccountView:
    """Клиент вернулся из VK: проверить `state`, обменять код, подключить кабинет.

    `client_id` — только из сессии вернувшегося. Бросает `OAuthCodeError`.
    """
    cfg = settings or get_settings()
    await _consume_state(session, account_id, client_id, state, cfg.secret_key.get_secret_value())
    # VERIFY: с какими параметрами VK возвращает после отказа, в документации не сказано.
    # Отказом считаем любой возврат без кода.
    if not code:
        raise OAuthCodeError(DENIED)
    try:
        token = await exchange_code(code, cfg.vk_ads_client_id.get_secret_value().strip())
        return await connect_issued_token(
            session,
            account_id,
            client_id,
            token,
            pair=None,
            by_operator=False,
            take_shared=False,
            settings=cfg,
        )
    except VkOAuthUnavailable:
        raise OAuthCodeError(VK_UNAVAILABLE) from None
    except VkOAuthTokenLimit:
        raise OAuthCodeError(TOKEN_LIMIT) from None
    except ClientKeysError as exc:
        raise OAuthCodeError(exc.code) from None
    except (VkOAuthError, ClientError, NotConfiguredError):
        raise OAuthCodeError(FAILED) from None
