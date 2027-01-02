"""Ход работы и анкеты клиента: личный кабинет и близнецы для оператора.

Клиент определяется только сессией или ссылкой на вход (`current_client`).
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from config.settings import get_settings
from db.models import Client
from db.repositories import get_client
from db.session import get_session
from fastapi import APIRouter, Cookie, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from services.brief_parser import BriefValidationError, BriefVariant
from services.briefs import intake_brief
from services.client_errors import ClientError
from services.client_progress import get_progress, list_client_brief_answers
from sqlalchemy.ext.asyncio import AsyncSession

from core.api.rate_limit import brief_rate_limit
from core.api.v1.admin import require_admin
from core.api.v1.briefs import BriefOut, Id, brief_validation_error
from core.api.v1.cabinet import _SESSION_COOKIE, _authenticated_client
from core.api.v1.clients import ClientBriefIn, raise_client_error

DEFAULT_ACCOUNT_ID = 1

Session = Annotated[AsyncSession, Depends(get_session)]

cabinet_router = APIRouter(prefix="/cabinet", tags=["cabinet"])
admin_router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)])
internal_router = APIRouter(tags=["clients"])


class ProgressStepOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    key: str
    title: str
    status: str  # done | current | pending


class ProgressOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    stage: str  # received | connecting | preparing | running | stopped
    stage_title: str
    next_step: str
    steps: list[ProgressStepOut]


class BriefAnswerOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    label: str
    value: str


class CabinetBriefOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    variant: str
    status: str
    created_at: datetime
    answers: list[BriefAnswerOut]


class CabinetBriefsOut(BaseModel):
    items: list[CabinetBriefOut]


async def current_client(
    session: Session,
    token: Annotated[str | None, Query()] = None,
    session_cookie: Annotated[str | None, Cookie(alias=_SESSION_COOKIE)] = None,
) -> Client:
    """Вошедший клиент. Номер клиента из запроса не принимается нигде."""
    secret = get_settings().secret_key.get_secret_value()
    return await _authenticated_client(session, secret, session_cookie, token)


CurrentClient = Annotated[Client, Depends(current_client)]


@cabinet_router.get("/progress")
async def cabinet_progress(client: CurrentClient, session: Session) -> ProgressOut:
    """Этап работы, что дальше и пять шагов."""
    return ProgressOut.model_validate(await get_progress(session, DEFAULT_ACCOUNT_ID, client))


@cabinet_router.get("/briefs")
async def cabinet_briefs(client: CurrentClient, session: Session) -> CabinetBriefsOut:
    """Свои анкеты с ответами, свежие первыми."""
    views = await list_client_brief_answers(session, DEFAULT_ACCOUNT_ID, client.id)
    return CabinetBriefsOut(items=[CabinetBriefOut.model_validate(view) for view in views])


@cabinet_router.post("/briefs", status_code=201, dependencies=[Depends(brief_rate_limit)])
async def cabinet_submit_brief(
    data: ClientBriefIn, client: CurrentClient, session: Session
) -> BriefOut:
    """Ещё одна анкета вошедшего клиента. Файлы к ней — `POST /cabinet/materials`."""
    try:
        brief, _ = await intake_brief(
            session,
            DEFAULT_ACCOUNT_ID,
            BriefVariant(data.variant),
            data.payload,
            source="web",
            client_id=client.id,
        )
    except BriefValidationError as exc:
        raise brief_validation_error(exc) from exc
    except ClientError as exc:
        raise_client_error(exc)
    return BriefOut(brief_id=brief.id, client_id=client.id, status=brief.status, cabinet_url=None)


@admin_router.get("/clients/{client_id}/progress")
@internal_router.get("/clients/{client_id}/progress")
async def client_progress(client_id: Id, session: Session) -> ProgressOut:
    """То же, что видит клиент, для карточки оператора."""
    client = await get_client(session, DEFAULT_ACCOUNT_ID, client_id)
    if client is None:
        raise HTTPException(404, "client_not_found")
    return ProgressOut.model_validate(await get_progress(session, DEFAULT_ACCOUNT_ID, client))
