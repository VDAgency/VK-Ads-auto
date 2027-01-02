"""Клиенты оператора: создание, список, карточка, архив, объединение, удаление (spec §5).

Панель управления и бот зовут одни и те же функции. Коммит — на вызывающем, кроме
`delete_client`: файлы можно стирать только после того, как строки точно удалены.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from db.clients import (
    delete_client_rows,
    find_client_by_phone_or_telegram,
    has_running_campaign,
    list_ad_objects,
    list_marked_duplicates,
    list_own_ad_accounts,
    lock_client,
    move_client_rows,
    search_clients,
)
from db.community_tokens import list_community_token_rows
from db.contacts import normalize_email
from db.key_requests import cancel_client_requests
from db.models import Brief, Client, ClientBankDetails, ClientNotification
from db.repositories import (
    archive_ad_account,
    count_briefs_by_client,
    create_client,
    find_client_by_email,
    get_bank_details,
    get_client,
    list_client_briefs,
)
from integrations.vk_creative_formats import remove_media
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from services.account_settings import CLIENT_KEYS, ensure_method_available
from services.client_access import change_email, revoke_access
from services.client_errors import ClientError
from services.client_notify import last_notification, record_keys_needed
from services.connections import ConnectionView, get_connection, get_connections
from services.contact import Contact, ContactParseError, ContactType, detect_contact
from services.launch_service import _community_reference

logger = logging.getLogger(__name__)

STATUS_ACTIVE = "active"
STATUS_ARCHIVED = "archived"
STATUS_DUPLICATES = "duplicates"

_MAX_TEXT = 255
# ИНН 10 или 12 цифр, ОГРН 13, ОГРНИП 15.
_TAX_ID_LENGTHS = (10, 12, 13, 15)


@dataclass(frozen=True, slots=True)
class ClientListItem:
    client: Client
    brief_count: int
    connection: ConnectionView


@dataclass(frozen=True, slots=True)
class ClientPage:
    items: list[ClientListItem]
    total: int


@dataclass(frozen=True, slots=True)
class ClientCard:
    client: Client
    display_name: str
    briefs: list[Brief]
    bank_details: ClientBankDetails | None
    connection: ConnectionView
    possible_duplicate_of: Client | None
    last_notification: ClientNotification | None


def display_name(client: Client) -> str:
    """Как назвать клиента в интерфейсе. Это же имя вводят, подтверждая удаление."""
    return (
        client.full_name or client.email or client.phone or client.telegram or f"Клиент {client.id}"
    )


def _typed(name: str) -> str:
    """Имя для сравнения с введённым: лишние пробелы на экране не видны."""
    return " ".join(name.split()).casefold()


# --- проверка полей -----------------------------------------------------------


def _text(value: str | None, limit: int = _MAX_TEXT) -> str | None:
    cleaned = (value or "").strip()
    if len(cleaned) > limit:
        raise ClientError("value_too_long")
    return cleaned or None


def _name(value: str | None) -> str:
    name = _text(value)
    if name is None:
        raise ClientError("name_required")
    return name


def _contact(raw: str, *expected: ContactType) -> Contact:
    try:
        contact = detect_contact(raw)
    except ContactParseError as exc:
        raise ClientError("invalid_contact") from exc
    if expected and contact.type not in expected:
        raise ClientError("invalid_contact")
    if len(contact.value) > _MAX_TEXT:
        raise ClientError("value_too_long")
    return contact


def normalize_tax_id(value: str | None) -> str | None:
    """ИНН, ОГРН или ОГРНИП цифрами. Пустое — `None`."""
    cleaned = re.sub(r"\s", "", value or "")
    if not cleaned:
        return None
    if not (cleaned.isascii() and cleaned.isdigit() and len(cleaned) in _TAX_ID_LENGTHS):
        raise ClientError("invalid_tax_id")
    return cleaned


async def _locked(session: AsyncSession, account_id: int, client_id: int) -> Client:
    client = await lock_client(session, account_id, client_id)
    if client is None:
        raise ClientError("client_not_found")
    return client


async def _lock_leaving(session: AsyncSession, account_id: int, *client_ids: int) -> list[Client]:
    """Клиенты с блокировкой, последний из них исчезнет.

    Вместе с ним меняются карточки, помеченные его дублями. Блокируем всех по возрастанию
    id, как и приём анкеты, иначе встречные действия ждали бы друг друга.
    """
    marked = await list_marked_duplicates(session, account_id, client_ids[-1])
    locked = {
        client_id: await lock_client(session, account_id, client_id)
        for client_id in sorted({*client_ids, *marked})
    }
    found = [client for client_id in client_ids if (client := locked[client_id]) is not None]
    if len(found) < len(client_ids):
        raise ClientError("client_not_found")
    return found


async def _ensure_email_free(
    session: AsyncSession, account_id: int, email: str, *, own_id: int | None = None
) -> None:
    owner = await find_client_by_email(session, account_id, email)
    if owner is not None and owner.id != own_id:
        raise ClientError("client_exists", client_id=owner.id)


# --- просмотр -----------------------------------------------------------------


def _phone_digits(query: str) -> str:
    """Цифры телефона из запроса: в базе номера вида `+7…`, а ищут и «8 999…»."""
    if not re.fullmatch(r"[\d\s()+\-]+", query):
        return ""
    digits = re.sub(r"\D", "", query)
    return digits[1:] if len(digits) > 3 and digits[0] == "8" else digits


async def list_clients(
    session: AsyncSession,
    account_id: int,
    *,
    status: str = STATUS_ACTIVE,
    query: str = "",
    page: int = 1,
    per_page: int | None = None,
) -> ClientPage:
    """Страница клиентов. Без `per_page` — все под фильтром."""
    search = query.strip()
    rows, total = await search_clients(
        session,
        account_id,
        status=status,
        query=search,
        phone_digits=_phone_digits(search),
        limit=per_page,
        offset=(page - 1) * per_page if per_page is not None else 0,
    )
    counts = await count_briefs_by_client(session, account_id)
    connections = await get_connections(session, account_id, rows)
    return ClientPage(
        items=[ClientListItem(row, counts.get(row.id, 0), connections[row.id]) for row in rows],
        total=total,
    )


async def get_card(session: AsyncSession, account_id: int, client_id: int) -> ClientCard:
    client = await get_client(session, account_id, client_id)
    if client is None:
        raise ClientError("client_not_found")
    original_id = client.possible_duplicate_of_id
    return ClientCard(
        client=client,
        display_name=display_name(client),
        briefs=await list_client_briefs(session, account_id, client_id),
        bank_details=await get_bank_details(session, account_id, client_id),
        connection=await get_connection(session, account_id, client),
        possible_duplicate_of=(
            await get_client(session, account_id, original_id) if original_id is not None else None
        ),
        last_notification=await last_notification(session, client),
    )


# --- создание и правка --------------------------------------------------------


async def create_by_operator(
    session: AsyncSession,
    account_id: int,
    *,
    full_name: str,
    contact: str,
    connection_method: str | None = None,
) -> Client:
    """Создать клиента без анкеты: имя и один контакт.

    Занятая почта — `client_exists` с id владельца. Совпавший телефон или Telegram
    созданию не мешает: новый клиент помечается возможным дублем.
    """
    name = _name(full_name)
    parsed = _contact(contact)
    if connection_method is not None:
        ensure_method_available(connection_method)
    email = parsed.value if parsed.type is ContactType.EMAIL else None
    phone = parsed.value if parsed.type is ContactType.PHONE else None
    telegram = parsed.value if parsed.type is ContactType.TELEGRAM else None
    if email is not None:
        await _ensure_email_free(session, account_id, email)
    same = await find_client_by_phone_or_telegram(session, account_id, phone, telegram)
    try:
        async with session.begin_nested():
            client = await create_client(session, account_id, name, email, phone, telegram)
    except IntegrityError:
        # Та же почта пришла параллельным запросом между проверкой и вставкой.
        if email is not None:
            await _ensure_email_free(session, account_id, email)
        raise
    client.connection_method = connection_method
    client.connection_attempt = int(connection_method is not None)
    client.possible_duplicate_of_id = same.id if same is not None else None
    await session.flush()
    if connection_method == CLIENT_KEYS:
        await record_keys_needed(session, client)
    return client


async def update_client(
    session: AsyncSession, account_id: int, client_id: int, changes: dict[str, str | None]
) -> Client:
    """Правка карточки: `full_name`, `email`, `phone`, `telegram`, `tax_id`.

    Меняются только переданные поля, пустое значение очищает. Имя и хотя бы один контакт
    должны остаться.
    """
    client = await _locked(session, account_id, client_id)
    if "full_name" in changes:
        client.full_name = _name(changes["full_name"])
    if "tax_id" in changes:
        client.tax_id = normalize_tax_id(changes["tax_id"])
    if "phone" in changes:
        raw = _text(changes["phone"])
        client.phone = _contact(raw, ContactType.PHONE).value if raw else None
    if "telegram" in changes:
        raw = _text(changes["telegram"])
        client.telegram = _contact(raw, ContactType.TELEGRAM).value if raw else None
    if "email" in changes:
        raw = _text(changes["email"])
        email = _contact(raw, ContactType.EMAIL).value if raw else None
        if email != client.email:
            if email is not None:
                await _ensure_email_free(session, account_id, email, own_id=client.id)
            try:
                async with session.begin_nested():
                    change_email(client, email, datetime.now(UTC))
            except IntegrityError:
                # Ту же почту записал параллельный запрос.
                await _ensure_email_free(session, account_id, email or "", own_id=client_id)
                raise
    if not (client.email or client.phone or client.telegram):
        raise ClientError("contact_required")
    await session.flush()
    return client


async def clear_duplicate_mark(session: AsyncSession, account_id: int, client_id: int) -> Client:
    """Оператор решил: это разные люди."""
    client = await _locked(session, account_id, client_id)
    client.possible_duplicate_of_id = None
    await session.flush()
    return client


# --- архив --------------------------------------------------------------------


async def archive_client(session: AsyncSession, account_id: int, client_id: int) -> Client:
    """Убрать в архив: стереть ключи рекламных кабинетов, закрыть вход, снять запросы."""
    client = await _locked(session, account_id, client_id)
    if client.archived_at is not None:
        return client
    if await has_running_campaign(session, account_id, client_id):
        raise ClientError("campaign_running")
    for row in await list_own_ad_accounts(session, account_id, [client_id]):
        await archive_ad_account(session, account_id, row.id)
    await cancel_client_requests(session, account_id, client_id)
    now = datetime.now(UTC)
    client.archived_at = now
    revoke_access(client, now)
    client.telegram_link_hash = None
    client.telegram_link_expires_at = None
    client.oauth_state_hash = None
    client.oauth_state_expires_at = None
    await session.flush()
    logger.info("client archived: id=%s", client_id)
    return client


async def restore_client(session: AsyncSession, account_id: int, client_id: int) -> Client:
    """Вернуть из архива. Ключи рекламного кабинета придётся ввести заново."""
    client = await _locked(session, account_id, client_id)
    client.archived_at = None
    await session.flush()
    return client


# --- объединение --------------------------------------------------------------


async def merge_clients(
    session: AsyncSession,
    account_id: int,
    target_id: int,
    source_id: int,
    *,
    take_email: bool = False,
) -> Client:
    """Объединить дубль `source_id` с основным `target_id` (У3). Дубль удаляется.

    Пароль, Telegram-вход и подтверждение почты дубля не переносятся никогда: дубль мог
    завести посторонний. Почта дубля — только с `take_email`, и неподтверждённой.
    """
    if target_id == source_id:
        raise ClientError("same_client")
    target, source = await _lock_leaving(session, account_id, target_id, source_id)
    if target.archived_at is not None:
        raise ClientError("client_archived")

    spare = {name: getattr(source, name) for name in ("full_name", "phone", "telegram", "tax_id")}
    source_email = source.email
    source_attempt = source.connection_attempt
    await session.flush()
    await move_client_rows(session, account_id, source_id=source_id, target_id=target_id)
    await session.refresh(target)

    for name, value in spare.items():
        if not getattr(target, name):
            setattr(target, name, value)
    # Номер попытки участвует в защите от повторных уведомлений: он не должен уменьшиться.
    target.connection_attempt = max(target.connection_attempt, source_attempt)
    if take_email and source_email:
        email = normalize_email(source_email)
        # Старые карточки могли отличаться только регистром: адрес тот же, подтверждение цело.
        if email != normalize_email(target.email or ""):
            change_email(target, email, datetime.now(UTC))
    await session.flush()
    logger.info("clients merged: target=%s source=%s", target_id, source_id)
    return target


# --- удаление -----------------------------------------------------------------


async def delete_client(
    session: AsyncSession, account_id: int, client_id: int, *, confirm_name: str | None = None
) -> None:
    """Удалить навсегда, только из архива: строки во всех таблицах и файлы. Коммитит сама.

    `confirm_name` — имя, введённое в панели управления; `None` — подтверждение уже
    получено другим способом (второй экран бота).
    """
    (client,) = await _lock_leaving(session, account_id, client_id)
    if client.archived_at is None:
        raise ClientError("client_not_archived")
    if confirm_name is not None and (_typed(confirm_name) != _typed(display_name(client))):
        raise ClientError("confirmation_mismatch")
    if await has_running_campaign(session, account_id, client_id):
        raise ClientError("campaign_running")
    await _delete_community_tokens(session, account_id, client_id)
    paths = await delete_client_rows(session, account_id, client)
    await session.commit()
    _remove_files(paths)
    logger.info("client deleted: id=%s files=%s", client_id, len(paths))


async def _delete_community_tokens(session: AsyncSession, account_id: int, client_id: int) -> None:
    """Ключи сообществ, которые рекламировал только этот клиент.

    Прямой связи ключа с клиентом нет, она видна по ссылкам в анкетах. Сообщество,
    которое есть и у другого клиента, не трогаем.
    """
    own: set[str] = set()
    foreign: set[str] = set()
    for owner_id, object_url, community_id in await list_ad_objects(session, account_id):
        number, address = _community_reference(object_url)
        keys = {address, community_id or "", "" if address.startswith("id") else number or ""}
        (own if owner_id == client_id else foreign).update(keys - {""})
    for row in await list_community_token_rows(session, account_id):
        keys = {row.community_id, row.screen_name}
        if keys & own and not keys & foreign:
            await session.delete(row)


def _remove_files(paths: Sequence[str]) -> None:
    for path in paths:
        try:
            remove_media(path)
        except OSError:
            # Строк уже нет, поэтому путь остаётся только в журнале.
            logger.exception("client file was not removed: %s", path)
