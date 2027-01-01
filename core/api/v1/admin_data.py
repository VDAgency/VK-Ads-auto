"""Данные админ-панели оператора (`/api/v1/admin/*`, всё под `require_admin`).

Тонкие роутеры: зовут те же сервисы/репозитории, что и бот (`brief_view`,
`invite_tracking`, `creative_intake`, репозитории), и переиспользуют модели/хелперы
из `briefs.py`. Бизнес-логики/SQL здесь нет. Скоуп — единственный тенант.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from config.settings import get_settings
from db.repositories import (
    count_briefs_by_client,
    count_campaigns,
    count_clients,
    get_client,
    list_ad_accounts,
    list_campaigns,
    list_client_briefs,
    list_clients,
    revoke_client_sessions,
)
from db.session import get_session
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from services.ad_accounts import (
    AccountNotFoundError,
    AmbiguousAdAccountError,
    NoAdAccountError,
    TokenUnavailableError,
)
from services.bank_details import get_client_bank_details
from services.brief_list import BriefListItem
from services.brief_list import list_all as list_all_briefs
from services.brief_parser import BriefValidationError, BriefVariant
from services.brief_view import apply_brief_edits, get_brief_card
from services.contact import ContactParseError, detect_contact
from services.creative_intake import CreativeError, intake_creative
from services.delivery.factory import build_delivery_router
from services.hashtags import HashtagError
from services.invite_tracking import InviteView, list_pending, list_recent
from services.invites import create_invite
from services.launch_service import (
    AdAccountClientMismatchError,
    AdvertiserMismatchError,
    BriefNotFoundError,
    BudgetBelowMinimumError,
    CampaignAlreadyExistsError,
    SenlerNotConnectedError,
    TermNotSetError,
    UnsupportedGoalError,
)
from services.secret_box import NotConfiguredError
from sqlalchemy.ext.asyncio import AsyncSession

from core.api.v1.admin import OkResponse, require_admin
from core.api.v1.briefs import (
    BriefCardOut,
    BriefEditIn,
    BriefEditOut,
    CreativeIn,
    CreativeLaunchOut,
    creative_http_error,
    hashtag_http_error,
    to_card_out,
)
from core.api.v1.cabinet import BankDetailsOut, bank_details_out

# Все эндпоинты требуют admin-сессию.
router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)])

DEFAULT_ACCOUNT_ID = 1


class OverviewOut(BaseModel):
    clients: int
    pending: int
    recent: int
    campaigns: int


class ClientRow(BaseModel):
    id: int
    full_name: str | None
    email: str | None
    phone: str | None
    telegram: str | None
    brief_count: int


class ClientsOut(BaseModel):
    items: list[ClientRow]


class ClientBrief(BaseModel):
    id: int
    variant: str
    status: str


class ClientDetailOut(BaseModel):
    id: int
    full_name: str | None
    email: str | None
    phone: str | None
    telegram: str | None
    briefs: list[ClientBrief]
    # Реквизиты клиента (spec 2026-09-19 §E) — только на чтение, заполняет сам
    # клиент в своём кабинете. `None` — ещё не заполнены.
    bank_details: BankDetailsOut | None


class AdminBriefItem(BaseModel):
    contact: str
    contact_name: str | None
    variant: str
    channel: str
    sent_at: datetime | None
    received_at: datetime | None
    waiting_days: int
    brief_id: int | None


class AdminBriefsOut(BaseModel):
    items: list[AdminBriefItem]


class AdminBriefAllItem(BaseModel):
    """Строка полного списка брифов тенанта (`status=all`) — включая пришедшие
    без приглашения (реферальная ссылка клиента или холодный трафик с лендинга)."""

    brief_id: int
    variant: str
    status: str
    source: str  # web | bot
    created_at: datetime
    client_id: int | None
    client_name: str | None


class AdminBriefsAllOut(BaseModel):
    items: list[AdminBriefAllItem]


class CampaignRow(BaseModel):
    id: int
    brief_id: int
    client_id: int | None
    client_name: str | None
    # Кабинет, которым оплачена кампания (spec 2026-08-25 §3): без этого поля
    # найти его можно было только запросом в базу задним числом. `None` — старые
    # кампании, заведённые до появления `AdAccount` (миграция 0010).
    ad_account_title: str | None
    ad_account_external_id: str | None
    status: str
    objective: str
    created_at: datetime


class CampaignsOut(BaseModel):
    items: list[CampaignRow]


class AdminInviteIn(BaseModel):
    """Отправка брифа клиенту из веб-админки: вариант + контакт (email/telegram/телефон)."""

    variant: Literal["individual", "community"]
    contact: str


class AdminInviteOut(BaseModel):
    """Итог отправки инвайта (зеркало `CreateInviteOut`, сценарии §8.1)."""

    invite_id: int
    status: str  # sent | failed
    channel: str  # telegram | email | manual
    fallback_text: str | None = None
    error: str | None = None


def _brief_item(view: InviteView) -> AdminBriefItem:
    return AdminBriefItem(
        contact=view.contact,
        contact_name=view.contact_name,
        variant=view.variant,
        channel=view.channel,
        sent_at=view.sent_at,
        received_at=view.received_at,
        waiting_days=view.waiting_days,
        brief_id=view.brief_id,
    )


def _brief_all_item(item: BriefListItem) -> AdminBriefAllItem:
    return AdminBriefAllItem(
        brief_id=item.brief_id,
        variant=item.variant,
        status=item.status,
        source=item.source,
        created_at=item.created_at,
        client_id=item.client_id,
        client_name=item.client_name,
    )


@router.get("/overview")
async def overview(session: Annotated[AsyncSession, Depends(get_session)]) -> OverviewOut:
    """Счётчики для дашборда: клиенты / ждём / пришли за неделю / кампании."""
    pending = await list_pending(session, DEFAULT_ACCOUNT_ID)
    recent = await list_recent(session, DEFAULT_ACCOUNT_ID)
    return OverviewOut(
        clients=await count_clients(session, DEFAULT_ACCOUNT_ID),
        pending=len(pending),
        recent=len(recent),
        campaigns=await count_campaigns(session, DEFAULT_ACCOUNT_ID),
    )


@router.get("/clients")
async def clients(session: Annotated[AsyncSession, Depends(get_session)]) -> ClientsOut:
    """Список клиентов оператора с числом их брифов."""
    rows = await list_clients(session, DEFAULT_ACCOUNT_ID)
    counts = await count_briefs_by_client(session, DEFAULT_ACCOUNT_ID)
    return ClientsOut(
        items=[
            ClientRow(
                id=c.id,
                full_name=c.full_name,
                email=c.email,
                phone=c.phone,
                telegram=c.telegram,
                brief_count=counts.get(c.id, 0),
            )
            for c in rows
        ]
    )


@router.get("/clients/{client_id}")
async def client_detail(
    client_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ClientDetailOut:
    """Клиент + его брифы (статусы)."""
    client = await get_client(session, DEFAULT_ACCOUNT_ID, client_id)
    if client is None:
        raise HTTPException(status_code=404, detail="client_not_found")
    briefs = await list_client_briefs(session, DEFAULT_ACCOUNT_ID, client_id)
    bank_details = await get_client_bank_details(session, DEFAULT_ACCOUNT_ID, client_id)
    return ClientDetailOut(
        id=client.id,
        full_name=client.full_name,
        email=client.email,
        phone=client.phone,
        telegram=client.telegram,
        briefs=[ClientBrief(id=b.id, variant=b.variant, status=b.status) for b in briefs],
        bank_details=bank_details_out(bank_details) if bank_details is not None else None,
    )


@router.post("/clients/{client_id}/revoke-access")
async def revoke_client_access(
    client_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> OkResponse:
    """Отозвать доступ клиенту: сессии кабинета и выданные magic-ссылки разом.

    Нужно, когда ссылка или устройство клиента могли утечь. Клиент после этого
    заходит заново — по паролю или по новой ссылке.
    """
    revoked = await revoke_client_sessions(session, DEFAULT_ACCOUNT_ID, client_id)
    if not revoked:
        raise HTTPException(status_code=404, detail="client_not_found")
    await session.commit()
    return OkResponse()


@router.get("/briefs")
async def briefs(
    session: Annotated[AsyncSession, Depends(get_session)],
    status: Annotated[Literal["pending", "recent", "all"], Query()] = "recent",
) -> AdminBriefsOut | AdminBriefsAllOut:
    """Трекинг брифов: кого ждём (`pending`), кто прислал за неделю (`recent`) —
    оба варианта строятся из `BriefInvite` и не видят брифы без приглашения — или
    все брифы тенанта (`all`, включая пришедшие по реферальной ссылке/с лендинга)."""
    if status == "pending":
        views = await list_pending(session, DEFAULT_ACCOUNT_ID)
        return AdminBriefsOut(items=[_brief_item(v) for v in views])
    if status == "all":
        items = await list_all_briefs(session, DEFAULT_ACCOUNT_ID)
        return AdminBriefsAllOut(items=[_brief_all_item(i) for i in items])
    views = await list_recent(session, DEFAULT_ACCOUNT_ID)
    return AdminBriefsOut(items=[_brief_item(v) for v in views])


@router.get("/briefs/{brief_id}")
async def brief_detail(
    brief_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> BriefCardOut:
    """Карточка брифа (нумерованные поля + контакты + статусы)."""
    view = await get_brief_card(session, DEFAULT_ACCOUNT_ID, brief_id)
    if view is None:
        raise HTTPException(status_code=404, detail="brief_not_found")
    return to_card_out(view)


@router.patch("/briefs/{brief_id}")
async def edit_brief(
    brief_id: int,
    data: BriefEditIn,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> BriefEditOut:
    """Правки `номер → значение` к брифу."""
    view, unknown = await apply_brief_edits(session, DEFAULT_ACCOUNT_ID, brief_id, data.edits)
    if view is None:
        raise HTTPException(status_code=404, detail="brief_not_found")
    await session.commit()
    card = to_card_out(view)
    return BriefEditOut(**card.model_dump(), unknown=unknown)


@router.post("/briefs/{brief_id}/creative", status_code=201)
async def upload_creative(
    brief_id: int,
    data: CreativeIn,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> CreativeLaunchOut:
    """Приём креатива (триггер запуска РК) из админки."""
    try:
        outcome = await intake_creative(
            session,
            DEFAULT_ACCOUNT_ID,
            brief_id,
            media_b64=data.media_b64,
            media_type=data.media_type,
            width=data.width,
            height=data.height,
            title=data.title,
            body=data.body,
            hashtags=data.hashtags,
            ad_account_id=data.ad_account_id,
            goal=data.goal,
            allow_relaunch=data.allow_relaunch,
        )
    except CreativeError as exc:
        raise creative_http_error(exc) from exc
    except HashtagError as exc:
        raise hashtag_http_error(exc) from exc
    except BriefNotFoundError as exc:
        raise HTTPException(status_code=404, detail="brief_not_found") from exc
    except BriefValidationError as exc:
        raise HTTPException(status_code=422, detail={"missing": exc.missing}) from exc
    except UnsupportedGoalError as exc:
        raise HTTPException(status_code=422, detail="goal_not_supported") from exc
    except SenlerNotConnectedError as exc:
        raise HTTPException(status_code=422, detail="senler_not_connected") from exc
    except TermNotSetError as exc:
        raise HTTPException(status_code=422, detail="term_not_set") from exc
    except BudgetBelowMinimumError as exc:
        raise HTTPException(status_code=422, detail="budget_below_minimum") from exc
    except AdAccountClientMismatchError as exc:
        raise HTTPException(status_code=409, detail="ad_account_client_mismatch") from exc
    except AdvertiserMismatchError as exc:
        raise HTTPException(status_code=409, detail="advertiser_mismatch") from exc
    except CampaignAlreadyExistsError as exc:
        raise HTTPException(status_code=409, detail="campaign_already_exists") from exc
    except NoAdAccountError as exc:
        raise HTTPException(status_code=409, detail="no_ad_account") from exc
    except AmbiguousAdAccountError as exc:
        raise HTTPException(status_code=409, detail="ambiguous_ad_account") from exc
    except AccountNotFoundError as exc:
        raise HTTPException(status_code=404, detail="ad_account_not_found") from exc
    except (TokenUnavailableError, NotConfiguredError) as exc:
        raise HTTPException(status_code=409, detail="ad_account_token_unavailable") from exc
    await session.commit()
    return CreativeLaunchOut(
        campaign_status=outcome.campaign_status,
        campaign_id=outcome.campaign_id,
        message=outcome.message,
    )


@router.post("/invites", status_code=201)
async def send_invite(
    data: AdminInviteIn,
    session: Annotated[AsyncSession, Depends(get_session)],
    operator_id: Annotated[int, Depends(require_admin)],
) -> AdminInviteOut:
    """Отправить бриф клиенту из веба (зеркало бот-`/send_brief`).

    Отправитель в Telegram — оператор из admin-сессии (его сессия юзербота). Веб-канал
    полезен, когда Telegram недоступен: доставка идёт email/manual при неавторизованном юзерботе.
    """
    try:
        contact = detect_contact(data.contact)
    except ContactParseError as exc:
        raise HTTPException(
            status_code=422, detail="Не распознан контакт (email/телефон/@username)."
        ) from exc
    result = await create_invite(
        session,
        DEFAULT_ACCOUNT_ID,
        operator_id,
        BriefVariant(data.variant),
        contact,
        get_settings().public_base_url,
        build_delivery_router(sender_id=operator_id),
    )
    await session.commit()
    return AdminInviteOut(
        invite_id=result.invite_id,
        status=result.status,
        channel=result.channel,
        fallback_text=result.fallback_text,
        error=result.error,
    )


@router.get("/campaigns")
async def campaigns(session: Annotated[AsyncSession, Depends(get_session)]) -> CampaignsOut:
    """Список кампаний (клиент, кабинет-плательщик, статус, цель, дата)."""
    rows = await list_campaigns(session, DEFAULT_ACCOUNT_ID)
    names = {c.id: c.full_name for c in await list_clients(session, DEFAULT_ACCOUNT_ID)}
    # `include_archived=True`: кабинет могли удалить уже после запуска кампании —
    # история не должна из-за этого терять кабинет-плательщика.
    ad_accounts = {
        a.id: a for a in await list_ad_accounts(session, DEFAULT_ACCOUNT_ID, include_archived=True)
    }
    return CampaignsOut(
        items=[
            CampaignRow(
                id=c.id,
                brief_id=c.brief_id,
                client_id=c.client_id,
                client_name=names.get(c.client_id) if c.client_id is not None else None,
                ad_account_title=(
                    ad_accounts[c.ad_account_id].title if c.ad_account_id in ad_accounts else None
                ),
                ad_account_external_id=(
                    ad_accounts[c.ad_account_id].external_id
                    if c.ad_account_id in ad_accounts
                    else None
                ),
                status=c.status,
                objective=c.objective,
                created_at=c.created_at,
            )
            for c in rows
        ]
    )
