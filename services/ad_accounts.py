"""Рекламные кабинеты оператора: добавление, health-check, выбор, удаление.

Спека: docs/superpowers/specs/2026-07-27-multi-cabinet-design.md §8.

Единственное место в системе, где токен кабинета расшифровывается. Наружу
(в API, бота, веб и логи) уходит только `AdAccountView` — там вместо токена
хвост из четырёх символов.

Проверено живыми запросами 2026-07-27: параметр `sudo` работает только в
веб-интерфейсе VK, через API игнорируется. Поэтому кабинетов много и у каждого
свой токен, а не один агентский на всех.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import TypeVar

from config.settings import Settings, get_settings
from db.clients import lock_client
from db.key_requests import cancel_client_requests
from db.models import AdAccount
from db.repositories import (
    archive_ad_account,
    count_active_ad_accounts,
    create_ad_account,
    find_active_ad_account_by_external_id,
    get_ad_account,
    get_client,
    list_ad_accounts,
    list_ad_accounts_for_client,
    lock_ad_account,
    set_ad_account_client,
    set_ad_account_health,
    set_ad_account_oauth_pair,
    set_ad_account_tokens,
)
from integrations.vk_oauth import (
    VkOAuthError,
    VkOAuthRejected,
    VkOAuthToken,
    VkOAuthUnavailable,
    refresh_agency_token,
    request_own_account_token,
)
from pydantic import SecretStr
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from services.client_errors import ClientError
from services.notifier import NotifyButton, notify_operator
from services.secret_box import NotConfiguredError, SecretBox, token_tail
from services.vk_identity import (
    InvalidTokenError,
    VkIdentity,
    VkUnreachableError,
    fetch_balance,
    fetch_identity,
)

logger = logging.getLogger(__name__)

T = TypeVar("T")

# Чью рекламу размещаем в кабинете (spec §5). Признак информационный:
# маркировку (erid/ЕРИР) присваивает сама площадка, через API её не задать.
ADVERTISER_OWNER = "owner"
ADVERTISER_THIRD_PARTY = "third_party"
ADVERTISER_KINDS = (ADVERTISER_OWNER, ADVERTISER_THIRD_PARTY)

# Состояния health-check. `unauthorized` и `error` разведены намеренно: первое
# означает «токен точно не годится», второе — «мы не дозвонились до VK».
HEALTH_UNKNOWN = "unknown"
HEALTH_HEALTHY = "healthy"
HEALTH_UNAUTHORIZED = "unauthorized"
HEALTH_ERROR = "error"

# За сколько до истечения обновляем токен: запас на сам запуск кампании.
_RENEW_BEFORE = timedelta(minutes=10)
# Срок жизни токена VK, если файл его не назвал.
_TOKEN_LIFETIME = timedelta(hours=24)


class AdAccountError(Exception):
    """Базовая ошибка работы с рекламными кабинетами."""


class DuplicateAccountError(AdAccountError):
    """Кабинет с таким VK-id уже добавлен и активен."""

    def __init__(self, external_id: str) -> None:
        super().__init__(external_id)
        self.external_id = external_id


class AccountBoundToOtherClientError(AdAccountError):
    """Кабинет уже закреплён за другим клиентом — перехватывать его нельзя."""


class SharedAccountError(AdAccountError):
    """Кабинет общий: закрепить его за клиентом может только оператор (У22)."""


class AccountNotFoundError(AdAccountError):
    """Кабинета нет у этого тенанта."""


class TokenUnavailableError(AdAccountError):
    """У кабинета нет пригодного токена (архивный или ключ шифрования сменился)."""


class TokenRefreshUnavailableError(AdAccountError):
    """У кабинета нет ключа обновления — обновить токен нечем (B3).

    Отличать от `TokenRefreshFailedError`: здесь `refresh_encrypted` попросту
    пуст (старый кабинет, добавленный без него, либо архивный), запрос к VK
    даже не уходит.
    """


class TokenRefreshFailedError(AdAccountError):
    """VK отказал в обновлении токена по ключу обновления (B3).

    Причина — в `__cause__` (`VkOAuthInvalidCredentials`/`VkOAuthRejected`/
    `VkOAuthUnavailable` после повтора, см. `integrations.vk_oauth`).
    """


class NoAdAccountError(AdAccountError):
    """Нет ни одного активного рекламного кабинета."""


class AmbiguousAdAccountError(AdAccountError):
    """Кабинетов несколько, а оператор не выбрал ни одного."""


class ClientNotFoundError(AdAccountError):
    """Клиент, которому хотят привязать кабинет, не найден у этого тенанта."""

    def __init__(self, client_id: str) -> None:
        super().__init__(client_id)
        self.client_id = client_id


@dataclass(frozen=True, slots=True)
class AdAccountView:
    """Кабинет, каким его можно показывать наружу. Токена здесь нет и быть не может."""

    id: int
    title: str
    external_id: str
    username: str | None
    token_tail: str
    advertiser_kind: str
    advertiser_name: str | None
    advertiser_inn: str | None
    client_id: int | None
    client_name: str | None
    status: str
    health: str
    health_checked_at: datetime | None
    health_error: str | None
    balance_rub: str | None
    # Заполняет только `set_account_client`: сменился ли клиент на самом деле.
    client_changed: bool = False

    @property
    def is_usable(self) -> bool:
        """Можно ли запускать в этот кабинет. `error` не запрещаем: VK мог просто моргнуть."""
        return self.status == "active" and self.health != HEALTH_UNAUTHORIZED


def _view(row: AdAccount, *, client_name: str | None = None) -> AdAccountView:
    return AdAccountView(
        id=row.id,
        title=row.title,
        external_id=row.external_id,
        username=row.username,
        token_tail=row.token_tail,
        advertiser_kind=row.advertiser_kind,
        advertiser_name=row.advertiser_name,
        advertiser_inn=row.advertiser_inn,
        client_id=row.client_id,
        client_name=client_name,
        status=row.status,
        health=row.health,
        health_checked_at=row.health_checked_at,
        health_error=row.health_error,
        balance_rub=row.balance_rub,
    )


async def _view_with_client(
    session: AsyncSession, account_id: int, row: AdAccount
) -> AdAccountView:
    """Представление кабинета с именем привязанного клиента (`Client.full_name`).

    Кабинет без привязки — `client_name=None`, и это не заглушка, а корректное
    значение «общий кабинет» (решение проекта — не выдумывать «Без имени» на
    уровне сервиса, это дело интерфейса).
    """
    name: str | None = None
    if row.client_id is not None:
        client = await get_client(session, account_id, row.client_id)
        name = client.full_name if client is not None else None
    return _view(row, client_name=name)


async def _resolve_client_name(
    session: AsyncSession, account_id: int, client_id: int | None
) -> str | None:
    """Проверить, что клиент существует у тенанта, и вернуть его имя.

    `client_id=None` — кабинет остаётся общим, проверять нечего. Иначе клиент
    обязан существовать: привязка к чужому/несуществующему id — опечатка
    оператора, а не новый клиент.
    """
    if client_id is None:
        return None
    client = await get_client(session, account_id, client_id)
    if client is None:
        raise ClientNotFoundError(str(client_id))
    return client.full_name


async def _lock_open_client(
    session: AsyncSession, account_id: int, client_id: int | None
) -> str | None:
    """Заблокировать клиента, которому достаётся кабинет, и вернуть его имя.

    Порядок блокировок везде один: клиент, кабинет, запросы ключей. Иначе два пути
    подключения ждут друг друга. Звать после ответа VK: за это время клиента могли
    удалить (`ClientNotFoundError`) или убрать в архив (`ClientError`).
    """
    if client_id is None:
        return None
    client = await lock_client(session, account_id, client_id)
    if client is None:
        raise ClientNotFoundError(str(client_id))
    if client.archived_at is not None:
        raise ClientError("client_archived")
    return client.full_name


def _box(settings: Settings) -> SecretBox:
    return SecretBox(settings.vk_ads_secret_key.get_secret_value())


def _normalize_kind(kind: str | None) -> str:
    """Неизвестное значение трактуем как «реклама владельца» — безопасный дефолт."""
    return kind if kind in ADVERTISER_KINDS else ADVERTISER_OWNER


async def add_account(
    session: AsyncSession,
    account_id: int,
    token: str,
    *,
    title: str | None = None,
    refresh_token: str | None = None,
    advertiser_kind: str = ADVERTISER_OWNER,
    advertiser_name: str | None = None,
    advertiser_inn: str | None = None,
    client_id: int | None = None,
    token_expires_at: datetime | None = None,
    settings: Settings | None = None,
) -> AdAccountView:
    """Добавить кабинет по токену.

    Токен проверяется живым запросом ДО записи в БД: иначе оператор увидел бы
    «кабинет добавлен» и узнал правду только при запуске кампании. Название, id
    и логин берутся из ответа VK — вводить их руками не нужно.

    `client_id` — необязательная привязка к клиенту (spec 2026-08-25 §1.1):
    пусто заводит общий кабинет (текущее поведение), заполнено — закрепляет
    кабинет за клиентом, и он перестаёт быть виден чужим брифам.

    Бросает `InvalidTokenError`, `VkUnreachableError`, `DuplicateAccountError`,
    `ClientNotFoundError` (указанного клиента нет у тенанта), `ClientError`
    (клиент в архиве) и `NotConfiguredError` (не задан ключ шифрования). Коммит — на вызывающем.
    """
    cfg = settings or get_settings()
    box = _box(cfg)
    if not box.configured:
        raise NotConfiguredError("VK_ADS_SECRET_KEY is empty")
    await _resolve_client_name(session, account_id, client_id)

    token = token.strip()
    identity = await fetch_identity(token)
    balance = await fetch_balance(token)
    client_name = await _lock_open_client(session, account_id, client_id)

    existing = await find_active_ad_account_by_external_id(
        session, account_id, identity.external_id
    )
    if existing is not None:
        raise DuplicateAccountError(identity.external_id)

    kind = _normalize_kind(advertiser_kind)
    try:
        async with session.begin_nested():
            row = await create_ad_account(
                session,
                account_id,
                title=(title or identity.title).strip() or identity.title,
                external_id=identity.external_id,
                username=identity.username,
                token_encrypted=box.encrypt(token),
                refresh_encrypted=box.encrypt(refresh_token.strip()) if refresh_token else None,
                token_tail=token_tail(token),
                advertiser_kind=kind,
                advertiser_name=advertiser_name if kind == ADVERTISER_THIRD_PARTY else None,
                advertiser_inn=advertiser_inn if kind == ADVERTISER_THIRD_PARTY else None,
                client_id=client_id,
                health=HEALTH_HEALTHY,
                balance_rub=balance,
                token_expires_at=token_expires_at,
            )
    except IntegrityError:
        # Тот же кабинет одновременно добавил другой запрос.
        raise DuplicateAccountError(identity.external_id) from None
    if client_id is not None:
        await cancel_client_requests(session, account_id, client_id)
    logger.info(
        "ad account added: id=%s external_id=%s kind=%s client_id=%s",
        row.id,
        row.external_id,
        row.advertiser_kind,
        row.client_id,
    )
    return _view(row, client_name=client_name)


async def _lock_active_account(
    session: AsyncSession, account_id: int, external_id: str
) -> AdAccount | None:
    """Активный кабинет с этим VK-id под блокировкой: привязку решаем по свежим данным."""
    found = await find_active_ad_account_by_external_id(session, account_id, external_id)
    row = await lock_ad_account(session, account_id, found.id) if found is not None else None
    return row if row is not None and row.status == "active" else None


async def connect_account(
    session: AsyncSession,
    account_id: int,
    *,
    identity: VkIdentity,
    access_token: SecretStr,
    client_id: int,
    refresh_token: SecretStr | None = None,
    expires_at: datetime | None = None,
    oauth_client_id: SecretStr | None = None,
    oauth_client_secret: SecretStr | None = None,
    allow_shared: bool = True,
    app_token: bool = False,
    settings: Settings | None = None,
) -> AdAccountView:
    """Подключить кабинет клиента по полученным ключам (spec 2026-12-22 §6, 2027-01-02 §6).

    В отличие от `add_account`, уже заведённый кабинет — не ошибка: у него
    обновляется доступ, а общий кабинет закрепляется за клиентом. Кабинет другого
    клиента не трогаем (`AccountBoundToOtherClientError`). Пришёл готовый токен без
    пары — сохранённую ранее пару не стираем: ею токен и будет обновляться.

    `allow_shared=False` — общий кабинет не закреплять (`SharedAccountError`).
    `app_token=True` — токен выпущен нашим приложением («Разрешить»): обновлять его
    надо парой из окружения, поэтому прежняя пара кабинета стирается.

    `identity` — ответ VK по этому же токену; вызывающий уже сверил его с запросом.
    Незакрытые запросы ключей клиента снимаются (У8); свой вызывающий закрывает сам.
    Клиента блокирует сама; нет его или он в архиве — `ClientNotFoundError`/`ClientError`.
    """
    cfg = settings or get_settings()
    box = _box(cfg)
    if not box.configured:
        raise NotConfiguredError("VK_ADS_SECRET_KEY is empty")

    def seal(value: SecretStr | None) -> str | None:
        raw = value.get_secret_value() if value is not None else ""
        return box.encrypt(raw) if raw else None

    token = access_token.get_secret_value()
    balance = await fetch_balance(token)
    client_name = await _lock_open_client(session, account_id, client_id)
    row = await _lock_active_account(session, account_id, identity.external_id)
    created: AdAccount | None = None
    if row is None:
        try:
            async with session.begin_nested():
                created = await create_ad_account(
                    session,
                    account_id,
                    title=identity.title,
                    external_id=identity.external_id,
                    username=identity.username,
                    token_encrypted=box.encrypt(token),
                    refresh_encrypted=seal(refresh_token),
                    token_tail=token_tail(token),
                    advertiser_kind=ADVERTISER_OWNER,
                    client_id=client_id,
                    health=HEALTH_HEALTHY,
                    balance_rub=balance,
                    oauth_client_id_encrypted=seal(oauth_client_id),
                    oauth_client_secret_encrypted=seal(oauth_client_secret),
                    token_expires_at=expires_at,
                )
        except IntegrityError:
            # Тот же кабинет одновременно подключил другой запрос: дальше как с готовым.
            row = await _lock_active_account(session, account_id, identity.external_id)
            if row is None:
                raise
    if row is not None:
        if row.client_id not in (None, client_id):
            raise AccountBoundToOtherClientError(str(row.id))
        if row.client_id is None and not allow_shared:
            raise SharedAccountError(str(row.id))
        new_pair = bool(oauth_client_id and oauth_client_secret)
        keeps_old_pair = not new_pair and not app_token and bool(row.oauth_client_secret_encrypted)
        if keeps_old_pair and expires_at is None:
            expires_at = datetime.now(UTC) + _TOKEN_LIFETIME
        await set_ad_account_tokens(
            session,
            account_id,
            row.id,
            token_encrypted=box.encrypt(token),
            refresh_encrypted=seal(refresh_token)
            or (row.refresh_encrypted if keeps_old_pair else None),
            token_tail=token_tail(token),
            token_expires_at=expires_at,
        )
        if new_pair or app_token:
            await set_ad_account_oauth_pair(
                session,
                account_id,
                row.id,
                oauth_client_id_encrypted=seal(oauth_client_id),
                oauth_client_secret_encrypted=seal(oauth_client_secret),
            )
        await set_ad_account_client(session, account_id, row.id, client_id)
        await set_ad_account_health(
            session, account_id, row.id, HEALTH_HEALTHY, balance_rub=balance
        )
    connected = row or created
    assert connected is not None
    await cancel_client_requests(session, account_id, client_id)
    logger.info("ad account connected: id=%s client_id=%s", connected.id, client_id)
    return _view(connected, client_name=client_name)


def _is_stale(row: AdAccount, ttl_minutes: int) -> bool:
    """Пора ли перепроверять кабинет (кеш вместо фонового опроса — VK держит 3 rps)."""
    if row.health == HEALTH_UNKNOWN or row.health_checked_at is None:
        return True
    checked = row.health_checked_at
    if checked.tzinfo is None:
        checked = checked.replace(tzinfo=UTC)
    return datetime.now(UTC) - checked > timedelta(minutes=ttl_minutes)


async def _build_views(
    session: AsyncSession,
    account_id: int,
    rows: Sequence[AdAccount],
    *,
    refresh_stale: bool,
    settings: Settings,
) -> list[AdAccountView]:
    """Представления по строкам: общая часть `list_accounts`/`list_accounts_for_client`."""
    if not refresh_stale:
        return [await _view_with_client(session, account_id, row) for row in rows]

    views: list[AdAccountView] = []
    for row in rows:
        if _is_stale(row, settings.ad_account_health_ttl_minutes):
            views.append(await check_health(session, account_id, row.id, settings=settings))
        else:
            views.append(await _view_with_client(session, account_id, row))
    return views


async def list_accounts(
    session: AsyncSession,
    account_id: int,
    *,
    refresh_stale: bool = True,
    settings: Settings | None = None,
) -> list[AdAccountView]:
    """Кабинеты тенанта без токенов; устаревшие health-check обновляются по пути."""
    cfg = settings or get_settings()
    rows = await list_ad_accounts(session, account_id)
    return await _build_views(session, account_id, rows, refresh_stale=refresh_stale, settings=cfg)


async def list_accounts_for_client(
    session: AsyncSession,
    account_id: int,
    client_id: int,
    *,
    refresh_stale: bool = True,
    settings: Settings | None = None,
) -> list[AdAccountView]:
    """Кабинеты, пригодные клиенту (spec 2026-08-25 §1.1): общие плюс закреплённые за ним.

    Фундамент для сверки при запуске (Т2) и для выбора кабинета в карточке
    подтверждения (Т3): список сужен до того, чем клиенту действительно можно
    запускать рекламу — общий кабинет без привязки виден всем, закреплённый
    доступен только своему.
    """
    cfg = settings or get_settings()
    rows = await list_ad_accounts_for_client(session, account_id, client_id)
    # Собственный кабинет клиента предлагаем раньше общего.
    rows = sorted(rows, key=lambda row: row.client_id is None)
    return await _build_views(session, account_id, rows, refresh_stale=refresh_stale, settings=cfg)


async def get_account(
    session: AsyncSession, account_id: int, ad_account_id: int
) -> AdAccountView | None:
    """Один кабинет тенанта (без токена). `None` — нет такого."""
    row = await get_ad_account(session, account_id, ad_account_id)
    return None if row is None else await _view_with_client(session, account_id, row)


async def set_account_client(
    session: AsyncSession,
    account_id: int,
    ad_account_id: int,
    client_id: int | None,
    *,
    settings: Settings | None = None,
) -> AdAccountView:
    """Изменить привязку существующего кабинета к клиенту.

    `client_id=None` снова делает кабинет общим. Бросает `ClientNotFoundError`,
    если указанный клиент не найден у тенанта, `ClientError`, если он в архиве, и
    `AccountNotFoundError`, если нет такого кабинета.
    """
    await _lock_open_client(session, account_id, client_id)
    row = await lock_ad_account(session, account_id, ad_account_id)
    if row is None:
        raise AccountNotFoundError(str(ad_account_id))
    changed = row.client_id != client_id
    await set_ad_account_client(session, account_id, ad_account_id, client_id)
    if client_id is not None and row.status == "active" and row.health != HEALTH_UNAUTHORIZED:
        await cancel_client_requests(session, account_id, client_id)
    logger.info("ad account client binding changed: id=%s client_id=%s", ad_account_id, client_id)
    return replace(await _view_with_client(session, account_id, row), client_changed=changed)


async def _retry_once(operation: Callable[[], Awaitable[T]], *, retry_on: type[Exception]) -> T:
    """Ровно одна повторная попытка при моргнувшей сети (план B2/B3 §3): «две
    попытки, не больше». Отказ по существу (любой другой тип исключения) здесь
    не перехватывается вовсе и улетает с первой попытки — повторять его
    бессмысленно.
    """
    try:
        return await operation()
    except retry_on:
        logger.warning("VK request failed, retrying once: %s", retry_on.__name__)
        return await operation()


async def _probe(token: str) -> tuple[str, str | None, str | None]:
    """Живой опрос VK по токену → (health, error, balance). Общая часть
    `check_health` — вынесена, чтобы после обновления токена (B3) перепроверить
    новым токеном, не дублируя логику разбора ответа."""
    try:
        identity = await fetch_identity(token)
        balance = await fetch_balance(token)
        if identity.status not in ("active", "unknown"):
            return HEALTH_ERROR, f"VK account status: {identity.status}", balance
        return HEALTH_HEALTHY, None, balance
    except InvalidTokenError:
        return HEALTH_UNAUTHORIZED, "VK отклонил токен — выпустите новый", None
    except VkUnreachableError as exc:
        return HEALTH_ERROR, str(exc)[:255], None


def _access_of(row: AdAccount) -> tuple[str | None, ...]:
    """Сохранённый доступ как есть. Шифротекст новый при каждой записи, его и сравниваем."""
    return (
        row.token_encrypted,
        row.refresh_encrypted,
        row.oauth_client_id_encrypted,
        row.oauth_client_secret_encrypted,
    )


async def _lock_if_unchanged(
    session: AsyncSession, account_id: int, ad_account_id: int, used: tuple[str | None, ...]
) -> bool:
    """Заблокировать кабинет и проверить, что доступ тот же, с которым ходили в VK.

    Пока VK отвечал, клиент мог ввести новые ключи. Ответ про старые к ним не относится:
    записать его значило бы погасить или затереть рабочий доступ. Строка в сессии после
    вызова свежая.
    """
    row = await lock_ad_account(session, account_id, ad_account_id)
    return row is not None and _access_of(row) == used


async def check_health(
    session: AsyncSession,
    account_id: int,
    ad_account_id: int,
    *,
    settings: Settings | None = None,
) -> AdAccountView:
    """Проверить кабинет живым запросом и записать результат.

    Архивный кабинет не проверяем: токена у него уже нет (стёрт при удалении).

    Отказ авторизации (401/403) с сохранённым ключом обновления — не сразу
    приговор (B3, план 2026-08-25-agency-cabinets.md): токен VK живёт сутки,
    так что «протух» — обычное дело. Пробуем обновить его РОВНО ОДИН раз
    (`refresh_account_token`) и перепроверяем новым токеном; если обновление
    не удалось или новый токен тоже отклонён — честно помечаем `unauthorized`,
    без дальнейших попыток (иначе риск зациклиться на VK).

    Ключи за время проверки заменили — результат отбрасываем, возвращаем свежий кабинет.
    """
    cfg = settings or get_settings()
    row = await get_ad_account(session, account_id, ad_account_id)
    if row is None:
        raise AccountNotFoundError(str(ad_account_id))
    if row.status != "active" or not row.token_encrypted:
        return await _view_with_client(session, account_id, row)

    box = _box(cfg)
    try:
        token = box.decrypt(row.token_encrypted)
    except Exception:  # noqa: BLE001 — сменился ключ: честно помечаем, но не падаем
        logger.exception("cannot decrypt token of ad account %s", ad_account_id)
        updated = await set_ad_account_health(
            session, account_id, ad_account_id, HEALTH_ERROR, error="cannot decrypt stored token"
        )
        return await _view_with_client(session, account_id, updated or row)

    used = _access_of(row)
    health, error, balance = await _probe(token)
    if health == HEALTH_UNAUTHORIZED and _can_renew(row):
        try:
            await refresh_account_token(session, account_id, ad_account_id, settings=cfg)
        except (
            TokenRefreshUnavailableError,
            TokenRefreshFailedError,
            NotConfiguredError,
            TokenUnavailableError,
        ) as exc:
            logger.warning(
                "token refresh after 401 failed for ad account %s: %s",
                ad_account_id,
                type(exc).__name__,
            )
        else:
            # Не `resolve_token`: он открыл бы вторую транзакцию и ждал бы строку,
            # которую держит эта. Токена нет — кабинет за это время убрали в архив.
            if not row.token_encrypted:
                return await _view_with_client(session, account_id, row)
            used = _access_of(row)
            health, error, balance = await _probe(box.decrypt(row.token_encrypted))

    if not await _lock_if_unchanged(session, account_id, ad_account_id, used):
        logger.info("ad account access replaced during the check: id=%s", ad_account_id)
        return await _view_with_client(session, account_id, row)
    if health == HEALTH_UNAUTHORIZED:
        await mark_unauthorized(session, account_id, ad_account_id, error or "")
        return await _view_with_client(session, account_id, row)
    updated = await set_ad_account_health(
        session, account_id, ad_account_id, health, error=error, balance_rub=balance
    )
    return await _view_with_client(session, account_id, updated or row)


def _can_renew(row: AdAccount) -> bool:
    """Есть ли чем обновить токен: ключ обновления или собственная пара ключей."""
    return bool(row.refresh_encrypted or row.oauth_client_secret_encrypted)


async def _issue_new_token(
    refresh_token: str, oauth_client_id: str, oauth_client_secret: str, *, own_pair: bool
) -> VkOAuthToken:
    """Новый токен: ключом обновления, а при отказе — собственной парой кабинета.

    Порядок важен: выпуск по паре занимает место в лимите живых токенов VK,
    обновление — нет. Общей паре из окружения запасной путь запрещён: она выпустила
    бы токен своего аккаунта, а не кабинета клиента.
    """
    if refresh_token:
        try:
            return await _retry_once(
                lambda: refresh_agency_token(refresh_token, oauth_client_id, oauth_client_secret),
                retry_on=VkOAuthUnavailable,
            )
        except VkOAuthRejected:
            if not own_pair:
                raise
            logger.info("refresh token rejected, issuing a new token with the cabinet key pair")
    return await _retry_once(
        lambda: request_own_account_token(oauth_client_id, oauth_client_secret),
        retry_on=VkOAuthUnavailable,
    )


async def refresh_account_token(
    session: AsyncSession,
    account_id: int,
    ad_account_id: int,
    *,
    settings: Settings | None = None,
) -> AdAccountView:
    """Обновить токен кабинета ключом обновления (B3): токен VK живёт сутки,
    `refresh_encrypted` до сих пор заполнялся, но нигде не читался — мёртвое
    поле. Читает его, просит VK новую пару access+refresh
    (`integrations.vk_oauth.refresh_agency_token`, `grant_type=refresh_token`,
    одна повторная попытка при сетевом сбое) и сохраняет обе зашифрованными.
    Кабинет помечается снова `healthy` — как и должно быть после успешного
    обновления живого токена.

    У кабинета, подключённого через kotbot, пара ключей своя (spec 2026-12-22 §8):
    обновляем ею, а если ключ обновления отклонён — выпускаем токен заново.

    Бросает `AccountNotFoundError`, `TokenRefreshUnavailableError` (обновить
    нечем либо кабинет архивный), `TokenUnavailableError`
    (расшифровать `refresh_encrypted` не удалось — сменился ключ),
    `NotConfiguredError` (не задан `VK_ADS_SECRET_KEY`) и
    `TokenRefreshFailedError` (VK отказал — причина в `__cause__`). Успех и
    отказ различимы явно: полусостояния (обновили, но не сохранили) здесь нет,
    сохранение — последний шаг перед возвратом. Доступ за это время заменили —
    полученный токен не сохраняем, новые ключи важнее.
    """
    cfg = settings or get_settings()
    row = await get_ad_account(session, account_id, ad_account_id)
    if row is None:
        raise AccountNotFoundError(str(ad_account_id))
    if row.status != "active" or not _can_renew(row):
        raise TokenRefreshUnavailableError(f"ad account {ad_account_id} has no refresh token")

    box = _box(cfg)
    if not box.configured:
        raise NotConfiguredError("VK_ADS_SECRET_KEY is empty")
    own_pair = bool(row.oauth_client_id_encrypted and row.oauth_client_secret_encrypted)
    oauth_client_id = cfg.vk_ads_client_id.get_secret_value()
    oauth_client_secret = cfg.vk_ads_client_secret.get_secret_value()
    try:
        refresh_token = box.decrypt(row.refresh_encrypted) if row.refresh_encrypted else ""
        if row.oauth_client_id_encrypted and row.oauth_client_secret_encrypted:
            oauth_client_id = box.decrypt(row.oauth_client_id_encrypted)
            oauth_client_secret = box.decrypt(row.oauth_client_secret_encrypted)
    except Exception as exc:  # noqa: BLE001 — сменился ключ шифрования
        raise TokenUnavailableError(
            f"cannot decrypt refresh token of ad account {ad_account_id}"
        ) from exc

    used = _access_of(row)
    try:
        new_token = await _issue_new_token(
            refresh_token, oauth_client_id, oauth_client_secret, own_pair=own_pair
        )
    except VkOAuthError as exc:
        raise TokenRefreshFailedError(
            f"VK refused to refresh the token of ad account {ad_account_id}"
        ) from exc

    if not await _lock_if_unchanged(session, account_id, ad_account_id, used):
        logger.info("ad account access replaced during the refresh: id=%s", ad_account_id)
        return await _view_with_client(session, account_id, row)
    access_value = new_token.access_token.get_secret_value()
    updated = await set_ad_account_tokens(
        session,
        account_id,
        ad_account_id,
        token_encrypted=box.encrypt(access_value),
        refresh_encrypted=box.encrypt(new_token.refresh_token.get_secret_value()),
        token_tail=token_tail(access_value),
        token_expires_at=new_token.expires_at,
    )
    if updated is None:
        raise AccountNotFoundError(str(ad_account_id))
    healthy = await set_ad_account_health(session, account_id, ad_account_id, HEALTH_HEALTHY)
    logger.info("ad account token refreshed: id=%s", ad_account_id)
    return await _view_with_client(session, account_id, healthy or updated)


def _expires_soon(row: AdAccount) -> bool:
    """Истекает ли токен вот-вот. Неизвестный срок — нет: о нём скажет health-check."""
    expires_at = row.token_expires_at
    if expires_at is None:
        return False
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    return expires_at - datetime.now(UTC) < _RENEW_BEFORE


async def _renew_early(
    session: AsyncSession, account_id: int, row: AdAccount, settings: Settings
) -> None:
    """Обновить истекающий токен и сразу сохранить — отдельной транзакцией.

    Вызывающий может не закоммитить (предпросмотр запуска, отказ по бюджету), и тогда
    новый токен пропал бы, а каждый следующий вызов выпускал бы ещё один — у VK их
    не больше пяти. Коммитить чужую сессию нельзя: это сняло бы блокировку брифа.
    Блокировка строки не даёт двум вызовам обновить токен одновременно.
    """
    try:
        async with AsyncSession(session.bind, expire_on_commit=False) as own:
            locked = await lock_ad_account(own, account_id, row.id)
            if locked is not None and _expires_soon(locked):
                await refresh_account_token(own, account_id, row.id, settings=settings)
            await own.commit()
    except (TokenRefreshFailedError, TokenRefreshUnavailableError, TokenUnavailableError) as exc:
        logger.warning(
            "early token renewal failed for ad account %s: %s", row.id, type(exc).__name__
        )
        return
    await session.refresh(row)


async def resolve_token(
    session: AsyncSession,
    account_id: int,
    ad_account_id: int,
    *,
    settings: Settings | None = None,
) -> SecretStr:
    """Токен кабинета для адаптера. Единственная расшифровка в системе.

    Результат сразу заворачивается в `SecretStr`, чтобы он не всплыл в repr,
    логах и трейсбеках.

    Токен с известным сроком обновляется заранее: иначе запуск и статистика на
    второй день упёрлись бы в просроченный. Обновить не вышло — отдаём прежний:
    откажет ли ему VK, решит боевой вызов.
    """
    cfg = settings or get_settings()
    row = await get_ad_account(session, account_id, ad_account_id)
    if row is None:
        raise AccountNotFoundError(str(ad_account_id))
    if not row.token_encrypted:
        raise TokenUnavailableError(f"ad account {ad_account_id} has no token")
    box = _box(cfg)
    if not box.configured:
        raise NotConfiguredError("VK_ADS_SECRET_KEY is empty")
    if row.status == "active" and _can_renew(row) and _expires_soon(row):
        await _renew_early(session, account_id, row, cfg)
    if not row.token_encrypted:
        raise TokenUnavailableError(f"ad account {ad_account_id} has no token")
    try:
        return SecretStr(box.decrypt(row.token_encrypted))
    except NotConfiguredError:
        raise
    except Exception as exc:  # noqa: BLE001 — сменился ключ шифрования
        raise TokenUnavailableError(f"cannot decrypt token of ad account {ad_account_id}") from exc


async def resolve_default_account(
    session: AsyncSession,
    account_id: int,
    *,
    settings: Settings | None = None,
) -> tuple[AdAccountView, SecretStr]:
    """Кабинет по умолчанию и его токен: единственный активный, иначе явная ошибка.

    Health-check намеренно не обновляем (`refresh_stale=False`): запуск кампании не
    должен ждать похода в VK, а протухший статус здесь ничего не решает.
    """
    cfg = settings or get_settings()
    views = await list_accounts(session, account_id, refresh_stale=False, settings=cfg)
    if not views:
        raise NoAdAccountError("no active ad accounts")
    if len(views) > 1:
        raise AmbiguousAdAccountError(f"{len(views)} active ad accounts, none chosen")
    view = views[0]
    return view, await resolve_token(session, account_id, view.id, settings=cfg)


async def mark_unauthorized(
    session: AsyncSession,
    account_id: int,
    ad_account_id: int,
    reason: str,
    *,
    used_token: SecretStr | None = None,
) -> None:
    """Пометить кабинет мёртвым: ключи отклонены и продлить их не вышло.

    Единственное место, где появляется `unauthorized`, поэтому отсюда же оператор
    узнаёт о потере доступа, один раз, кто бы её ни заметил (У15). Блокировка
    строки нужна, чтобы две проверки сразу не сообщили дважды.

    `used_token` — токен, который VK отклонил. Сейчас сохранён другой — не трогаем.
    """
    row = await lock_ad_account(session, account_id, ad_account_id)
    if row is None or (used_token is not None and not _still_stored(row, used_token)):
        return
    lost_now = row.health != HEALTH_UNAUTHORIZED
    await set_ad_account_health(
        session, account_id, ad_account_id, HEALTH_UNAUTHORIZED, error=reason[:255]
    )
    if lost_now:
        await notify_operator(
            f"⚠️ Рекламный кабинет «{row.title}» (№{row.external_id}): доступ перестал "
            "работать, продлить ключи не удалось. Обновите ключи, иначе кампании этого "
            "кабинета не запустить и не остановить отсюда.",
            [NotifyButton("💼 Открыть рекламные кабинеты", "adacc", row.id)],
        )


def _still_stored(row: AdAccount, token: SecretStr) -> bool:
    if not row.token_encrypted:
        return False
    try:
        return _box(get_settings()).decrypt(row.token_encrypted) == token.get_secret_value()
    except Exception:  # noqa: BLE001 — сменился ключ шифрования: сравнить не с чем
        return True


async def delete_account(session: AsyncSession, account_id: int, ad_account_id: int) -> None:
    """Удалить кабинет: убрать из выбора и стереть секреты (решение — мягкое удаление)."""
    row = await archive_ad_account(session, account_id, ad_account_id)
    if row is None:
        raise AccountNotFoundError(str(ad_account_id))
    logger.info("ad account archived: id=%s", ad_account_id)


async def seed_from_env(
    session: AsyncSession,
    account_id: int,
    *,
    settings: Settings | None = None,
) -> AdAccountView | None:
    """Одноразовый посев кабинета из `VK_ADS_ACCESS_TOKEN` (spec §8.4).

    Смысл — переезд без простоя: пока таблица пуста, запуск идёт по токену из
    `.env`, а при первом старте с ключом шифрования кабинет заводится сам.
    Любая ошибка — не падаем: вернём `None` и попробуем на следующем старте.
    """
    cfg = settings or get_settings()
    token = cfg.vk_ads_access_token.get_secret_value().strip()
    if not token:
        return None
    if not _box(cfg).configured:
        logger.warning("VK_ADS_SECRET_KEY is not set — ad account seeding skipped")
        return None
    if await count_active_ad_accounts(session, account_id) > 0:
        return None

    refresh = cfg.vk_ads_refresh_token.get_secret_value().strip() or None
    try:
        view = await add_account(session, account_id, token, refresh_token=refresh, settings=cfg)
    except DuplicateAccountError:
        return None
    except (InvalidTokenError, VkUnreachableError) as exc:
        logger.warning("ad account seeding skipped: %s", type(exc).__name__)
        return None
    logger.info("ad account seeded from environment: id=%s", view.id)
    return view


__all__ = [
    "ADVERTISER_KINDS",
    "ADVERTISER_OWNER",
    "ADVERTISER_THIRD_PARTY",
    "HEALTH_ERROR",
    "HEALTH_HEALTHY",
    "HEALTH_UNAUTHORIZED",
    "HEALTH_UNKNOWN",
    "AccountBoundToOtherClientError",
    "AccountNotFoundError",
    "AdAccountError",
    "AdAccountView",
    "AmbiguousAdAccountError",
    "ClientNotFoundError",
    "DuplicateAccountError",
    "NoAdAccountError",
    "SharedAccountError",
    "TokenRefreshFailedError",
    "TokenRefreshUnavailableError",
    "TokenUnavailableError",
    "add_account",
    "check_health",
    "connect_account",
    "delete_account",
    "get_account",
    "list_accounts",
    "list_accounts_for_client",
    "mark_unauthorized",
    "refresh_account_token",
    "resolve_default_account",
    "resolve_token",
    "seed_from_env",
    "set_account_client",
]
