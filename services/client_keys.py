"""Ключи рекламного кабинета от клиента или оператора (spec 2027-01-02 §6.1, У22).

Пара `client_id` + `client_secret` → токен → чей это кабинет → подключение к клиенту.
Дальше токен продлевается этой же парой (`services.ad_accounts.refresh_account_token`).
"""

from __future__ import annotations

from config.settings import Settings, get_settings
from db.repositories import get_client
from integrations.vk_oauth import (
    VkOAuthError,
    VkOAuthToken,
    VkOAuthTokenLimit,
    VkOAuthUnavailable,
    request_own_account_token,
)
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from services.ad_accounts import (
    AccountBoundToOtherClientError,
    AdAccountView,
    ClientNotFoundError,
    SharedAccountError,
    connect_account,
)
from services.client_errors import ClientError
from services.clients import display_name
from services.connection_done import on_connected
from services.notifier import NotifyButton, notify_operator
from services.secret_box import NotConfiguredError, SecretBox
from services.vk_identity import InvalidTokenError, VkIdentity, VkUnreachableError, fetch_identity

BAD_KEYS = "bad_keys"
TOKEN_LIMIT = "token_limit"
OTHER_CLIENT = "other_client"
VK_UNAVAILABLE = "vk_unavailable"
NEEDS_OPERATOR = "needs_operator"

_CLIENT_TEXTS = {
    BAD_KEYS: "VK не принял ключи. Проверьте, что client_id и client_secret скопированы целиком.",
    TOKEN_LIMIT: "VK больше не выдаёт доступ по этим ключам. Выпустите новые ключи в рекламном "
    "кабинете VK или напишите специалисту.",
    OTHER_CLIENT: "Этот рекламный кабинет уже подключён другому клиенту. Проверьте, что ключи "
    "взяты из вашего рекламного кабинета, или напишите специалисту.",
    VK_UNAVAILABLE: "VK сейчас не отвечает. Попробуйте ещё раз через несколько минут.",
    NEEDS_OPERATOR: "Этот рекламный кабинет должен подключить специалист. Мы ему уже сообщили.",
}
_OPERATOR_TEXTS = _CLIENT_TEXTS | {
    TOKEN_LIMIT: "По этим ключам уже выдано пять токенов, больше VK не даёт. "
    "Выпустите новые ключи.",
    OTHER_CLIENT: "Этот рекламный кабинет закреплён за другим клиентом. Доступ не изменён.",
    NEEDS_OPERATOR: "Это общий рекламный кабинет. Подтвердите, что его нужно закрепить "
    "за этим клиентом: другим клиентам он станет недоступен.",
}


class ClientKeysError(Exception):
    """Кабинет не подключён. `code` — для каналов, `message` можно показать человеку."""

    def __init__(self, code: str, *, by_operator: bool = False) -> None:
        super().__init__(code)
        self.code = code
        self.message = (_OPERATOR_TEXTS if by_operator else _CLIENT_TEXTS)[code]


async def connect_by_keys(
    session: AsyncSession,
    account_id: int,
    client_id: int,
    *,
    oauth_client_id: SecretStr,
    oauth_client_secret: SecretStr,
    by_operator: bool,
    take_shared: bool = False,
    settings: Settings | None = None,
) -> AdAccountView:
    """Подключить кабинет по паре ключей. Коммитит сама и сообщает оператору.

    Повторный ввод для того же кабинета заменяет доступ, привязка и кампании остаются.
    `take_shared` — оператор согласился закрепить общий кабинет за клиентом.

    Бросает `ClientKeysError`, `ClientError` (нет клиента, клиент в архиве) и
    `NotConfiguredError` (не задан ключ шифрования).
    """
    cfg = settings or get_settings()
    # До похода в VK: каждый выпущенный токен занимает место в лимите.
    client = await get_client(session, account_id, client_id)
    if client is None:
        raise ClientError("client_not_found")
    if client.archived_at is not None:
        raise ClientError("client_archived")
    if not SecretBox(cfg.vk_ads_secret_key.get_secret_value()).configured:
        raise NotConfiguredError("VK_ADS_SECRET_KEY is empty")

    pair_id = SecretStr(oauth_client_id.get_secret_value().strip())
    pair_secret = SecretStr(oauth_client_secret.get_secret_value().strip())
    try:
        token = await request_own_account_token(
            pair_id.get_secret_value(), pair_secret.get_secret_value()
        )
    except VkOAuthUnavailable:
        raise ClientKeysError(VK_UNAVAILABLE, by_operator=by_operator) from None
    except VkOAuthTokenLimit:
        raise ClientKeysError(TOKEN_LIMIT, by_operator=by_operator) from None
    except VkOAuthError:
        raise ClientKeysError(BAD_KEYS, by_operator=by_operator) from None
    return await connect_issued_token(
        session,
        account_id,
        client_id,
        token,
        pair=(pair_id, pair_secret),
        by_operator=by_operator,
        take_shared=by_operator and take_shared,
        settings=cfg,
    )


async def connect_issued_token(
    session: AsyncSession,
    account_id: int,
    client_id: int,
    token: VkOAuthToken,
    *,
    pair: tuple[SecretStr, SecretStr] | None,
    by_operator: bool,
    take_shared: bool,
    settings: Settings,
) -> AdAccountView:
    """Подключить кабинет по выпущенному токену: общий конец ввода ключей и «Разрешить».

    `pair=None` — токен выпущен нашим приложением, продлевать его парой из окружения.
    """
    try:
        identity = await fetch_identity(token.access_token.get_secret_value())
    except InvalidTokenError:
        raise ClientKeysError(BAD_KEYS, by_operator=by_operator) from None
    except VkUnreachableError:
        raise ClientKeysError(VK_UNAVAILABLE, by_operator=by_operator) from None

    client = await get_client(session, account_id, client_id)
    if client is None:
        raise ClientError("client_not_found")
    name = display_name(client)
    try:
        view = await connect_account(
            session,
            account_id,
            identity=identity,
            access_token=token.access_token,
            refresh_token=token.refresh_token,
            expires_at=token.expires_at,
            client_id=client_id,
            oauth_client_id=pair[0] if pair else None,
            oauth_client_secret=pair[1] if pair else None,
            allow_shared=take_shared,
            app_token=pair is None,
            settings=settings,
        )
    except ClientNotFoundError:
        raise ClientError("client_not_found") from None
    except (AccountBoundToOtherClientError, SharedAccountError) as exc:
        code = NEEDS_OPERATOR if isinstance(exc, SharedAccountError) else OTHER_CLIENT
        # Отпускаем блокировки до похода в Telegram.
        await session.rollback()
        if not by_operator:
            await notify_operator(
                _refusal_notice(code, name, identity),
                [NotifyButton("👤 Открыть клиента", "client", client_id)],
            )
        raise ClientKeysError(code, by_operator=by_operator) from None
    await session.commit()
    await on_connected(session, account_id, client_id)
    return view


def _refusal_notice(code: str, client_name: str, identity: VkIdentity) -> str:
    cabinet = f"«{identity.title}» (№{identity.external_id})"
    if code == OTHER_CLIENT:
        return (
            f"⚠️ Клиент «{client_name}» подключает рекламный кабинет {cabinet}, но он закреплён "
            "за другим клиентом. Доступ не изменён. Проверьте, чей это рекламный кабинет."
        )
    return (
        f"⚠️ Клиент «{client_name}» подключает рекламный кабинет {cabinet}, а это ваш общий "
        "рекламный кабинет. Доступ не изменён. Если он принадлежит клиенту, закрепите его "
        "за ним."
    )
