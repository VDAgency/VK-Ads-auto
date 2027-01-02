"""Клиенты и настройки: панель управления (`/admin/...`) и внутренние маршруты бота.

Общие операции описаны один раз в `_shared` и подключены к обоим роутерам, поэтому
бот и панель не могут разойтись. Отдельно только то, где различается оператор или
подтверждение. Внутренние маршруты наружу закрыты белым списком `infra/Caddyfile`.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal, NoReturn

from config.settings import get_settings
from db.models import Client
from db.repositories import get_client, get_or_create_operator
from db.session import get_session
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from services import clients as client_service
from services.account_settings import (
    MethodUnavailableError,
    UnknownMethodError,
    connection_methods,
    get_config,
    set_default_method,
)
from services.brief_parser import BriefValidationError, BriefVariant
from services.briefs import OPERATOR_SOURCE, intake_brief
from services.client_errors import ClientError
from services.connections import change_method, get_connection
from services.contact import ContactParseError, detect_contact
from services.delivery.factory import build_delivery_router
from services.invites import create_invite
from services.invites_fallback import offer_email
from services.tours import InvalidTourKeyError, mark_tour_seen
from sqlalchemy.ext.asyncio import AsyncSession

from core.api.v1.admin import OkResponse, require_admin
from core.api.v1.briefs import BriefOut, brief_validation_error
from core.api.v1.cabinet import BankDetailsOut, ToursOut, bank_details_out
from core.api.v1.invites import CreateInviteOut

DEFAULT_ACCOUNT_ID = 1

Session = Annotated[AsyncSession, Depends(get_session)]
Method = Annotated[str, Field(max_length=16)]

_shared = APIRouter()
admin_router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)])
internal_router = APIRouter(tags=["clients"])

_CONFLICTS = frozenset(
    {"client_exists", "client_archived", "client_not_archived", "campaign_running"}
)


class MethodOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    method: str
    title: str
    available: bool
    reason: str | None


class ConnectedAccountOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    external_id: str
    health: str
    health_checked_at: datetime | None
    balance_rub: str | None


class ConnectionRequestOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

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


class ConnectionOut(BaseModel):
    """Подключение рекламного кабинета клиента (`services.connections.ConnectionView`)."""

    model_config = ConfigDict(from_attributes=True)

    state: str
    state_title: str
    method: str
    method_title: str
    method_is_default: bool
    attempt: int
    methods: list[MethodOut]
    ad_account: ConnectedAccountOut | None
    request: ConnectionRequestOut | None


class ClientRow(BaseModel):
    id: int
    full_name: str | None
    email: str | None
    phone: str | None
    telegram: str | None
    brief_count: int
    display_name: str
    archived: bool
    possible_duplicate_of_id: int | None
    connection_state: str
    connection_state_title: str
    created_at: datetime


class ClientsOut(BaseModel):
    """Страница клиентов. Без `per_page` отдаются все: страница одна."""

    items: list[ClientRow]
    total: int
    page: int
    pages: int


class ClientBrief(BaseModel):
    id: int
    variant: str
    status: str
    source: str
    created_at: datetime


class DuplicateOut(BaseModel):
    """Карточка, на которую похож клиент: оператор сравнивает перед объединением."""

    id: int
    display_name: str
    email: str | None
    phone: str | None
    telegram: str | None


class NotificationOut(BaseModel):
    """Последнее уведомление клиенту. `status`: `pending` | `sent` | `failed`."""

    model_config = ConfigDict(from_attributes=True)

    kind: str
    channel: str
    status: str
    created_at: datetime


class ClientDetailOut(BaseModel):
    id: int
    full_name: str | None
    email: str | None
    phone: str | None
    telegram: str | None
    briefs: list[ClientBrief]
    # Реквизиты заполняет сам клиент в личном кабинете, здесь только чтение.
    bank_details: BankDetailsOut | None
    display_name: str
    tax_id: str | None
    email_confirmed: bool
    password_set: bool
    telegram_connected: bool
    archived_at: datetime | None
    created_at: datetime
    possible_duplicate_of: DuplicateOut | None
    connection: ConnectionOut
    last_notification: NotificationOut | None


class ClientCreateIn(BaseModel):
    full_name: str = Field(max_length=1000)
    contact: str = Field(max_length=1000)
    connection_method: Method | None = None


class ClientPatchIn(BaseModel):
    """Меняются только присланные поля, `null` или пустая строка очищает."""

    full_name: str | None = Field(default=None, max_length=1000)
    email: str | None = Field(default=None, max_length=1000)
    phone: str | None = Field(default=None, max_length=1000)
    telegram: str | None = Field(default=None, max_length=1000)
    tax_id: str | None = Field(default=None, max_length=1000)


class MergeIn(BaseModel):
    """`duplicate_id` вливается в клиента из адреса и удаляется."""

    duplicate_id: int
    take_email: bool = False


class ConnectionIn(BaseModel):
    """`null` — способ по умолчанию из настроек."""

    method: Method | None


class ClientBriefIn(BaseModel):
    variant: Literal["individual", "community"]
    payload: dict[str, str]


class ClientInviteIn(BaseModel):
    """Без `contact` берём из карточки: Telegram, затем почта, затем телефон."""

    variant: Literal["individual", "community"]
    contact: str | None = Field(default=None, max_length=1000)


class InternalClientInviteIn(ClientInviteIn):
    operator_telegram_id: int


class DeleteIn(BaseModel):
    """Имя клиента, введённое для подтверждения (`display_name` карточки)."""

    confirm_name: str = Field(max_length=1000)


class SettingsOut(BaseModel):
    default_connection_method: str
    methods: list[MethodOut]


class SettingsIn(BaseModel):
    default_connection_method: Method


def raise_client_error(exc: ClientError) -> NoReturn:
    """`ClientError` → HTTP: 404 нет клиента, 409 мешает состояние, 422 неверные данные."""
    if exc.code == "client_exists":
        raise HTTPException(409, {"code": exc.code, "client_id": exc.client_id}) from exc
    if exc.code == "client_not_found":
        raise HTTPException(404, exc.code) from exc
    raise HTTPException(409 if exc.code in _CONFLICTS else 422, exc.code) from exc


def raise_method_error(exc: UnknownMethodError | MethodUnavailableError) -> NoReturn:
    if isinstance(exc, MethodUnavailableError):
        raise HTTPException(409, {"code": "method_unavailable", "reason": exc.reason}) from exc
    raise HTTPException(422, "unknown_method") from exc


async def _card(session: AsyncSession, client_id: int) -> ClientDetailOut:
    try:
        card = await client_service.get_card(session, DEFAULT_ACCOUNT_ID, client_id)
    except ClientError as exc:
        raise_client_error(exc)
    client, other = card.client, card.possible_duplicate_of
    return ClientDetailOut(
        id=client.id,
        full_name=client.full_name,
        email=client.email,
        phone=client.phone,
        telegram=client.telegram,
        briefs=[
            ClientBrief(
                id=b.id,
                variant=b.variant,
                status=b.status,
                source=b.source,
                created_at=b.created_at,
            )
            for b in card.briefs
        ],
        bank_details=bank_details_out(card.bank_details) if card.bank_details else None,
        display_name=card.display_name,
        tax_id=client.tax_id,
        email_confirmed=client.email_confirmed_at is not None,
        password_set=client.password_hash is not None,
        telegram_connected=client.telegram_user_id is not None,
        archived_at=client.archived_at,
        created_at=client.created_at,
        possible_duplicate_of=(
            DuplicateOut(
                id=other.id,
                display_name=client_service.display_name(other),
                email=other.email,
                phone=other.phone,
                telegram=other.telegram,
            )
            if other is not None
            else None
        ),
        connection=ConnectionOut.model_validate(card.connection),
        last_notification=(
            NotificationOut.model_validate(card.last_notification)
            if card.last_notification is not None
            else None
        ),
    )


# --- общее для панели и бота --------------------------------------------------


@_shared.get("/clients")
async def list_clients(
    session: Session,
    status: Annotated[Literal["active", "archived", "duplicates"], Query()] = "active",
    q: Annotated[str, Query(max_length=100)] = "",
    page: Annotated[int, Query(ge=1, le=100_000)] = 1,
    per_page: Annotated[int | None, Query(ge=1, le=100)] = None,
) -> ClientsOut:
    """Клиенты с поиском по имени и контактам."""
    result = await client_service.list_clients(
        session, DEFAULT_ACCOUNT_ID, status=status, query=q, page=page, per_page=per_page
    )
    return ClientsOut(
        items=[
            ClientRow(
                id=item.client.id,
                full_name=item.client.full_name,
                email=item.client.email,
                phone=item.client.phone,
                telegram=item.client.telegram,
                brief_count=item.brief_count,
                display_name=client_service.display_name(item.client),
                archived=item.client.archived_at is not None,
                possible_duplicate_of_id=item.client.possible_duplicate_of_id,
                connection_state=item.connection.state,
                connection_state_title=item.connection.state_title,
                created_at=item.client.created_at,
            )
            for item in result.items
        ],
        total=result.total,
        page=page if per_page is not None else 1,
        pages=max(1, -(-result.total // per_page)) if per_page is not None else 1,
    )


@_shared.post("/clients", status_code=201)
async def create_client(data: ClientCreateIn, session: Session) -> ClientDetailOut:
    """Завести клиента без анкеты: имя и один контакт."""
    try:
        client = await client_service.create_by_operator(
            session,
            DEFAULT_ACCOUNT_ID,
            full_name=data.full_name,
            contact=data.contact,
            connection_method=data.connection_method,
        )
    except ClientError as exc:
        raise_client_error(exc)
    except (UnknownMethodError, MethodUnavailableError) as exc:
        raise_method_error(exc)
    await session.commit()
    return await _card(session, client.id)


@_shared.get("/clients/{client_id}")
async def get_client_card(client_id: int, session: Session) -> ClientDetailOut:
    """Карточка: контакты, анкеты, реквизиты, подключение, возможный дубль."""
    return await _card(session, client_id)


@_shared.patch("/clients/{client_id}")
async def patch_client(client_id: int, data: ClientPatchIn, session: Session) -> ClientDetailOut:
    try:
        await client_service.update_client(
            session, DEFAULT_ACCOUNT_ID, client_id, data.model_dump(exclude_unset=True)
        )
    except ClientError as exc:
        raise_client_error(exc)
    await session.commit()
    return await _card(session, client_id)


@_shared.post("/clients/{client_id}/archive")
async def archive_client(client_id: int, session: Session) -> ClientDetailOut:
    """В архив: ключи стираются, вход закрывается. 409 `campaign_running` при идущей рекламе."""
    try:
        await client_service.archive_client(session, DEFAULT_ACCOUNT_ID, client_id)
    except ClientError as exc:
        raise_client_error(exc)
    await session.commit()
    return await _card(session, client_id)


@_shared.post("/clients/{client_id}/restore")
async def restore_client(client_id: int, session: Session) -> ClientDetailOut:
    try:
        await client_service.restore_client(session, DEFAULT_ACCOUNT_ID, client_id)
    except ClientError as exc:
        raise_client_error(exc)
    await session.commit()
    return await _card(session, client_id)


@_shared.post("/clients/{client_id}/merge")
async def merge_client(client_id: int, data: MergeIn, session: Session) -> ClientDetailOut:
    """Влить дубль в этого клиента. Ответ — карточка основного."""
    try:
        await client_service.merge_clients(
            session, DEFAULT_ACCOUNT_ID, client_id, data.duplicate_id, take_email=data.take_email
        )
    except ClientError as exc:
        raise_client_error(exc)
    await session.commit()
    return await _card(session, client_id)


@_shared.post("/clients/{client_id}/not-duplicate")
async def not_duplicate(client_id: int, session: Session) -> ClientDetailOut:
    """Снять пометку «возможный дубль»: это разные люди."""
    try:
        await client_service.clear_duplicate_mark(session, DEFAULT_ACCOUNT_ID, client_id)
    except ClientError as exc:
        raise_client_error(exc)
    await session.commit()
    return await _card(session, client_id)


@_shared.get("/clients/{client_id}/connection")
async def client_connection(client_id: int, session: Session) -> ConnectionOut:
    client = await _existing(session, client_id)
    return ConnectionOut.model_validate(await get_connection(session, DEFAULT_ACCOUNT_ID, client))


@_shared.patch("/clients/{client_id}/connection")
async def set_client_connection(
    client_id: int, data: ConnectionIn, session: Session
) -> ConnectionOut:
    """Сменить способ подключения. Незакрытые запросы ключей при этом снимаются."""
    try:
        view = await change_method(session, DEFAULT_ACCOUNT_ID, client_id, data.method)
    except ClientError as exc:
        raise_client_error(exc)
    except (UnknownMethodError, MethodUnavailableError) as exc:
        raise_method_error(exc)
    await session.commit()
    return ConnectionOut.model_validate(view)


@_shared.post("/clients/{client_id}/briefs", status_code=201)
async def fill_brief(client_id: int, data: ClientBriefIn, session: Session) -> BriefOut:
    """Оператор заполняет анкету за клиента. Ссылка на вход не создаётся."""
    try:
        brief, _ = await intake_brief(
            session,
            DEFAULT_ACCOUNT_ID,
            BriefVariant(data.variant),
            data.payload,
            source=OPERATOR_SOURCE,
            client_id=client_id,
        )
    except BriefValidationError as exc:
        raise brief_validation_error(exc) from exc
    except ClientError as exc:
        raise_client_error(exc)
    return BriefOut(brief_id=brief.id, client_id=client_id, status=brief.status, cabinet_url=None)


@_shared.get("/settings")
async def read_settings(session: Session) -> SettingsOut:
    config = await get_config(session, DEFAULT_ACCOUNT_ID)
    await session.commit()
    return _settings_out(config.default_connection_method)


@_shared.patch("/settings")
async def patch_settings(data: SettingsIn, session: Session) -> SettingsOut:
    try:
        await set_default_method(session, DEFAULT_ACCOUNT_ID, data.default_connection_method)
    except (UnknownMethodError, MethodUnavailableError) as exc:
        raise_method_error(exc)
    await session.commit()
    return _settings_out(data.default_connection_method)


def _settings_out(default_method: str) -> SettingsOut:
    return SettingsOut(
        default_connection_method=default_method,
        methods=[MethodOut.model_validate(item) for item in connection_methods()],
    )


async def _existing(session: AsyncSession, client_id: int) -> Client:
    client = await get_client(session, DEFAULT_ACCOUNT_ID, client_id)
    if client is None:
        raise HTTPException(404, "client_not_found")
    return client


# --- различается у панели и бота ----------------------------------------------


async def _invite(
    session: AsyncSession, client_id: int, data: ClientInviteIn, operator_telegram_id: int
) -> CreateInviteOut:
    """Приглашение клиенту: анкета по этой ссылке придёт в его карточку."""
    client = await _existing(session, client_id)
    if client.archived_at is not None:
        raise HTTPException(409, "client_archived")
    raw = data.contact or client.telegram or client.email or client.phone or ""
    try:
        contact = detect_contact(raw)
    except ContactParseError as exc:
        raise HTTPException(422, "invalid_contact") from exc
    result = await create_invite(
        session,
        DEFAULT_ACCOUNT_ID,
        operator_telegram_id,
        BriefVariant(data.variant),
        contact,
        get_settings().public_base_url,
        build_delivery_router(sender_id=operator_telegram_id),
        client_id=client.id,
    )
    await session.commit()
    offer = offer_email(result.status, result.channel, result.error, client.email)
    return CreateInviteOut(
        invite_id=result.invite_id,
        status=result.status,
        channel=result.channel,
        fallback_text=result.fallback_text,
        error=result.error,
        fallback_email=offer.email if offer is not None else None,
    )


async def _delete(session: AsyncSession, client_id: int, confirm_name: str | None) -> OkResponse:
    try:
        await client_service.delete_client(
            session, DEFAULT_ACCOUNT_ID, client_id, confirm_name=confirm_name
        )
    except ClientError as exc:
        raise_client_error(exc)
    return OkResponse()


@admin_router.post("/clients/{client_id}/invites", status_code=201)
async def admin_invite_client(
    client_id: int,
    data: ClientInviteIn,
    session: Session,
    operator_id: Annotated[int, Depends(require_admin)],
) -> CreateInviteOut:
    return await _invite(session, client_id, data, operator_id)


@internal_router.post("/clients/{client_id}/invites", status_code=201)
async def internal_invite_client(
    client_id: int, data: InternalClientInviteIn, session: Session
) -> CreateInviteOut:
    return await _invite(session, client_id, data, data.operator_telegram_id)


@admin_router.delete("/clients/{client_id}")
async def admin_delete_client(client_id: int, data: DeleteIn, session: Session) -> OkResponse:
    """Удалить навсегда. Имя передаём в теле: в адресе оно осело бы в журналах."""
    return await _delete(session, client_id, data.confirm_name)


@internal_router.delete("/clients/{client_id}")
async def internal_delete_client(
    client_id: int, session: Session, confirmed: Annotated[Literal["true"], Query()]
) -> OkResponse:
    """Удалить навсегда. `confirmed=true` бот ставит после второго экрана."""
    return await _delete(session, client_id, None)


@admin_router.post("/tours/{key}")
async def mark_operator_tour(
    key: str, session: Session, operator_id: Annotated[int, Depends(require_admin)]
) -> ToursOut:
    """Отметить набор подсказок панели просмотренным."""
    operator = await get_or_create_operator(session, DEFAULT_ACCOUNT_ID, operator_id)
    try:
        seen = await mark_tour_seen(session, operator, key)
    except InvalidTourKeyError as exc:
        raise HTTPException(422, "invalid_tour_key") from exc
    await session.commit()
    return ToursOut(tours_seen=seen)


admin_router.include_router(_shared)
internal_router.include_router(_shared)
