"""Автомат kotbot и решения по ключам: панель управления и внутренние маршруты бота.

`POST /clients/{id}/connection/kotbot/create|wait|repeat|cancel`, у панели то же под
`/admin`. `/admin/key-requests/{id}/confirm|reject|sent` зовут те же функции, что и бот.
"""

from __future__ import annotations

from typing import Annotated

from db.repositories import get_client
from db.session import get_session
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from services import kotbot_cabinets as service
from services.client_errors import ClientError
from services.connections import get_connection
from sqlalchemy.ext.asyncio import AsyncSession

from core.api.v1.admin import require_admin
from core.api.v1.clients import ConnectionOut, raise_client_error
from core.api.v1.key_requests import (
    ConfirmIn,
    KeyRequestOut,
    confirm_key_request,
    mark_key_request_sent,
    reject_key_request,
)

DEFAULT_ACCOUNT_ID = 1

Session = Annotated[AsyncSession, Depends(get_session)]
CabinetRef = Annotated[
    str, Field(pattern=r"^#?(vkads_[0-9]+@vk@[0-9]+|[0-9A-Za-z]+@agency_client)$", max_length=100)
]

_shared = APIRouter()
admin_router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)])
internal_router = APIRouter(tags=["clients"])


class CabinetChoiceIn(BaseModel):
    """Ответ на `confirm_cabinet`: наш кабинет либо номера чужих."""

    confirm_ref: CabinetRef | None = None
    reject_refs: list[CabinetRef] = Field(default=[], max_length=50)


class CandidateOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    external_ref: str
    title: str


class KotbotActionOut(BaseModel):
    """`outcome`: `sent`, `queued`, `confirm_cabinet`, `copy_text`, `failed`, `cancelled`,
    `in_progress`, `unchanged`. Причина отказа в `connection.request.last_error`, текст для
    ручной отправки в `connection.request.message_text`.
    """

    outcome: str
    candidates: list[CandidateOut]
    connection: ConnectionOut


async def _result(
    session: AsyncSession, client_id: int, step: service.KotbotStep
) -> KotbotActionOut:
    client = await get_client(session, DEFAULT_ACCOUNT_ID, client_id)
    if client is None:
        raise HTTPException(404, "client_not_found")
    connection = await get_connection(session, DEFAULT_ACCOUNT_ID, client)
    return KotbotActionOut(
        outcome=step.outcome,
        candidates=[CandidateOut.model_validate(item) for item in step.candidates],
        connection=ConnectionOut.model_validate(connection),
    )


@_shared.post("/clients/{client_id}/connection/kotbot/create")
async def create_cabinet(
    client_id: int, session: Session, choice: CabinetChoiceIn | None = None
) -> KotbotActionOut:
    """Создать рекламный кабинет в kotbot и попросить ключи. Может идти до нескольких минут."""
    picked = choice or CabinetChoiceIn()
    try:
        step = await service.create_cabinet(
            session,
            DEFAULT_ACCOUNT_ID,
            client_id,
            confirm_ref=picked.confirm_ref,
            reject_refs=picked.reject_refs,
        )
    except ClientError as exc:
        raise_client_error(exc)
    except service.KotbotActionError as exc:
        raise HTTPException(409, exc.code) from exc
    return await _result(session, client_id, step)


@_shared.post("/clients/{client_id}/connection/kotbot/repeat")
async def repeat_request(
    client_id: int, session: Session, choice: CabinetChoiceIn | None = None
) -> KotbotActionOut:
    """Продолжить создание после сбоя либо один раз напомнить в чате."""
    picked = choice or CabinetChoiceIn()
    try:
        step = await service.repeat(
            session,
            DEFAULT_ACCOUNT_ID,
            client_id,
            confirm_ref=picked.confirm_ref,
            reject_refs=picked.reject_refs,
        )
    except ClientError as exc:
        raise_client_error(exc)
    except service.KotbotActionError as exc:
        raise HTTPException(409, exc.code) from exc
    return await _result(session, client_id, step)


@_shared.post("/clients/{client_id}/connection/kotbot/wait")
async def wait_for_keys(client_id: int, session: Session) -> KotbotActionOut:
    """Ждать дальше: в чат ничего не отправляется."""
    try:
        step = await service.wait(session, DEFAULT_ACCOUNT_ID, client_id)
    except ClientError as exc:
        raise_client_error(exc)
    except service.KotbotActionError as exc:
        raise HTTPException(409, exc.code) from exc
    return await _result(session, client_id, step)


@_shared.post("/clients/{client_id}/connection/kotbot/cancel")
async def cancel_requests(client_id: int, session: Session) -> KotbotActionOut:
    """Снять незакрытые запросы ключей клиента."""
    try:
        step = await service.cancel(session, DEFAULT_ACCOUNT_ID, client_id)
    except ClientError as exc:
        raise_client_error(exc)
    return await _result(session, client_id, step)


@admin_router.post("/key-requests/{request_id}/confirm")
async def admin_confirm(request_id: int, payload: ConfirmIn, session: Session) -> KeyRequestOut:
    """Ключи от другого номера: это всё равно кабинет нашего клиента."""
    return await confirm_key_request(request_id, payload, session)


@admin_router.post("/key-requests/{request_id}/reject")
async def admin_reject(request_id: int, session: Session) -> KeyRequestOut:
    """Ключи не те: стереть и ждать дальше."""
    return await reject_key_request(request_id, session)


@admin_router.post("/key-requests/{request_id}/sent")
async def admin_mark_sent(request_id: int, session: Session) -> KeyRequestOut:
    """Оператор сам отправил текст в чат kotbot: начинаем ждать ответа."""
    return await mark_key_request_sent(request_id, session)


admin_router.include_router(_shared)
internal_router.include_router(_shared)
