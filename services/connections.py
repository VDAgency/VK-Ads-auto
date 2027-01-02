"""Состояние подключения рекламного кабинета клиента и смена способа (spec §4, У8, У9).

Состояние нигде не хранится и считается только здесь: бот, панель управления и личный
кабинет показывают один и тот же ответ.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from db.clients import list_own_ad_accounts, lock_client
from db.key_requests import (
    CREATE_FAILED,
    CREATING,
    DRAFT,
    REVIEW,
    cancel_client_requests,
    list_unfinished_client_requests,
)
from db.models import AdAccount, Client, KeyRequest
from sqlalchemy.ext.asyncio import AsyncSession

from services.account_settings import (
    CLIENT_KEYS,
    METHOD_TITLES,
    MethodAvailability,
    connection_methods,
    ensure_method_available,
    get_default_method,
)
from services.ad_accounts import HEALTH_UNAUTHORIZED
from services.client_errors import ClientError
from services.client_notify import record_keys_needed

CONNECTED = "connected"
NEEDS_REVIEW = "review"
CABINET_CREATING = "creating"
WAITING_KEYS = "waiting_keys"
ATTENTION = "attention"
NOT_STARTED = "not_started"

STATE_TITLES = {
    CONNECTED: "Подключён",
    NEEDS_REVIEW: "Нужна проверка",
    CABINET_CREATING: "Создаём рекламный кабинет",
    WAITING_KEYS: "Ждём ключи",
    ATTENTION: "Доступ перестал работать",
    NOT_STARTED: "Не подключён",
}
_DRAFT_TITLE = "Нужно отправить запрос ключей"
_CREATE_FAILED_TITLE = "Не получилось создать рекламный кабинет"


@dataclass(frozen=True, slots=True)
class ConnectedAccount:
    """Рекламный кабинет клиента для показа. Токена здесь нет."""

    id: int
    title: str
    external_id: str
    health: str
    health_checked_at: datetime | None
    balance_rub: str | None


@dataclass(frozen=True, slots=True)
class ConnectionRequest:
    """Незакрытый запрос ключей, от которого зависит состояние."""

    id: int
    status: str
    cabinet_ref: str | None
    cabinet_title: str | None
    sent_at: datetime | None
    last_error: str | None
    channel: str
    message_text: str
    found_external_id: str | None
    found_title: str | None
    warned_at: datetime | None
    repeated_at: datetime | None


@dataclass(frozen=True, slots=True)
class ConnectionView:
    """Подключение клиента. `method_is_default` — свой способ у клиента не выбран."""

    state: str
    state_title: str
    method: str
    method_title: str
    method_is_default: bool
    attempt: int
    methods: list[MethodAvailability]
    ad_account: ConnectedAccount | None
    request: ConnectionRequest | None


def _usable_first(accounts: Sequence[AdAccount]) -> list[AdAccount]:
    return sorted(accounts, key=lambda row: row.health == HEALTH_UNAUTHORIZED)


def _main_request(requests: Sequence[KeyRequest]) -> KeyRequest | None:
    """Запрос, определяющий состояние: сначала требующий решения, потом создание."""

    def rank(row: KeyRequest) -> int:
        if row.status == REVIEW:
            return 0
        return 1 if row.status in (CREATING, CREATE_FAILED) else 2

    return min(requests, key=rank, default=None)


def resolve_state(
    method: str, accounts: Sequence[AdAccount], requests: Sequence[KeyRequest]
) -> str:
    """Порядок состояний по У9. `accounts` — активные кабинеты самого клиента."""
    if any(row.health != HEALTH_UNAUTHORIZED for row in accounts):
        # `error` значит «VK не ответил»: доступ при этом считаем рабочим.
        return CONNECTED
    request = _main_request(requests)
    if request is not None:
        if request.status == REVIEW:
            return NEEDS_REVIEW
        if request.status in (CREATING, CREATE_FAILED):
            return CABINET_CREATING
        return WAITING_KEYS
    if accounts:
        return ATTENTION
    return WAITING_KEYS if method == CLIENT_KEYS else NOT_STARTED


async def get_connections(
    session: AsyncSession, account_id: int, clients: Sequence[Client]
) -> dict[int, ConnectionView]:
    """Подключения сразу для списка клиентов: `client_id → ConnectionView`."""
    ids = [client.id for client in clients]
    default_method = await get_default_method(session, account_id)
    methods = connection_methods()
    accounts = await list_own_ad_accounts(session, account_id, ids)
    requests = await list_unfinished_client_requests(session, account_id, ids)

    result: dict[int, ConnectionView] = {}
    for client in clients:
        own = _usable_first([row for row in accounts if row.client_id == client.id])
        waiting = [row for row in requests if row.client_id == client.id]
        method = client.connection_method or default_method
        state = resolve_state(method, own, waiting)
        request = _main_request(waiting)
        title = STATE_TITLES[state]
        if request is not None and state == CABINET_CREATING and request.status == CREATE_FAILED:
            title = _CREATE_FAILED_TITLE
        elif request is not None and state == WAITING_KEYS and request.status == DRAFT:
            # Ждать пока нечего: просьбу ещё никто не отправил.
            title = _DRAFT_TITLE
        result[client.id] = ConnectionView(
            state=state,
            state_title=title,
            method=method,
            method_title=METHOD_TITLES.get(method, method),
            method_is_default=client.connection_method is None,
            attempt=client.connection_attempt,
            methods=methods,
            ad_account=_account_view(own[0]) if own else None,
            request=_request_view(request) if request is not None else None,
        )
    return result


def _account_view(row: AdAccount) -> ConnectedAccount:
    return ConnectedAccount(
        id=row.id,
        title=row.title,
        external_id=row.external_id,
        health=row.health,
        health_checked_at=row.health_checked_at,
        balance_rub=row.balance_rub,
    )


def _request_view(row: KeyRequest) -> ConnectionRequest:
    return ConnectionRequest(
        id=row.id,
        status=row.status,
        cabinet_ref=row.cabinet_ref,
        cabinet_title=row.cabinet_title,
        sent_at=row.sent_at,
        last_error=row.last_error,
        channel=row.channel,
        message_text=row.message_text,
        found_external_id=row.found_external_id,
        found_title=row.found_title,
        warned_at=row.warned_at,
        repeated_at=row.repeated_at,
    )


async def get_connection(session: AsyncSession, account_id: int, client: Client) -> ConnectionView:
    return (await get_connections(session, account_id, [client]))[client.id]


async def change_method(
    session: AsyncSession, account_id: int, client_id: int, method: str | None
) -> ConnectionView:
    """Выбрать способ подключения. `None` — способ по умолчанию из настроек.

    Новый выбор увеличивает `connection_attempt`, повторное нажатие той же кнопки ничего
    не меняет. Незакрытые запросы снимаются, только если способ на деле стал другим:
    закрепить за клиентом способ, который и так действует, не повод терять запрос.

    Бросает `UnknownMethodError`, `MethodUnavailableError`, `ClientError`.
    """
    if method is not None:
        ensure_method_available(method)
    client = await lock_client(session, account_id, client_id)
    if client is None:
        raise ClientError("client_not_found")
    if client.archived_at is not None:
        raise ClientError("client_archived")
    if method != client.connection_method:
        default_method = await get_default_method(session, account_id)
        previous = client.connection_method or default_method
        client.connection_method = method
        client.connection_attempt += 1
        current = method or default_method
        if current != previous:
            await cancel_client_requests(session, account_id, client_id)
        await session.flush()
        # Сброс на «по умолчанию», который и так был «ключи от клиента», не новый выбор.
        if current == CLIENT_KEYS and (method is not None or previous != CLIENT_KEYS):
            await record_keys_needed(session, client)
    return await get_connection(session, account_id, client)
