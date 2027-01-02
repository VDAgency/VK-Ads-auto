"""Материалы клиента: анкета (по пропуску), личный кабинет, панель управления и бот.

Тело загрузки — сам файл, без base64 и multipart (spec 2027-01-02, У16). Правила — в
`services/materials.py`.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, NoReturn

from db.session import get_session
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, ConfigDict
from services import materials as service
from services.materials import MaterialError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import ClientDisconnect

from core.api.rate_limit import materials_rate_limit
from core.api.v1.admin import OkResponse, require_admin
from core.api.v1.briefs import Id
from core.api.v1.cabinet_progress import CurrentClient

DEFAULT_ACCOUNT_ID = 1

Session = Annotated[AsyncSession, Depends(get_session)]
# Имя только для показа, поэтому длинное обрезаем, а не отклоняем.
Name = Annotated[str, Query(max_length=2000)]

public_router = APIRouter(prefix="/briefs", tags=["briefs"])
cabinet_router = APIRouter(prefix="/cabinet/materials", tags=["cabinet"])
admin_router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)])
internal_router = APIRouter(tags=["clients"])

_STATUS = {
    "client_not_found": 404,
    "brief_not_found": 404,
    "material_not_found": 404,
    "client_archived": 409,
    "brief_limit": 409,
    "client_quota": 409,
    "material_used": 409,
    "too_large": 413,
    "unsupported_type": 415,
    "no_space": 507,
}


class MaterialOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    media_type: str  # photo | video
    name: str
    size_bytes: int
    created_at: datetime
    brief_id: int | None
    # Уже взят в рекламу: удалить нельзя.
    used: bool


class MaterialsOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    items: list[MaterialOut]
    used_bytes: int
    limit_bytes: int


def _raise(exc: MaterialError) -> NoReturn:
    detail = {"code": exc.code, "issues": exc.issues} if exc.issues else exc.code
    raise HTTPException(_STATUS.get(exc.code, 422), detail) from exc


def _declared_size(request: Request) -> int | None:
    raw = request.headers.get("content-length", "")
    return int(raw) if raw.isascii() and raw.isdigit() else None


async def _upload(
    request: Request,
    session: AsyncSession,
    name: str,
    *,
    client_id: int | None = None,
    brief_id: int | None = None,
    by_operator: bool = False,
) -> MaterialOut:
    try:
        view = await service.upload_material(
            session,
            DEFAULT_ACCOUNT_ID,
            request.stream(),
            name=name,
            client_id=client_id,
            brief_id=brief_id,
            declared_size=_declared_size(request),
            by_operator=by_operator,
        )
    except MaterialError as exc:
        _raise(exc)
    except ClientDisconnect as exc:
        raise HTTPException(400, "upload_interrupted") from exc
    return MaterialOut.model_validate(view)


async def _list(session: AsyncSession, client_id: Id) -> MaterialsOut:
    try:
        result = await service.get_materials(session, DEFAULT_ACCOUNT_ID, client_id)
    except MaterialError as exc:
        _raise(exc)
    return MaterialsOut.model_validate(result)


async def _file(
    request: Request, session: AsyncSession, client_id: Id, material_id: Id
) -> Response:
    """Файл или 304, если у браузера он уже есть. Доступ проверен до ответа в обоих случаях."""
    try:
        file = await service.get_material_file(session, DEFAULT_ACCOUNT_ID, client_id, material_id)
    except MaterialError as exc:
        _raise(exc)
    # Сессия живёт до конца ответа: не держим соединение с базой, пока качают видео.
    await session.commit()
    # `no-cache`: перед каждым показом браузер спрашивает нас, поэтому после выхода или
    # отзыва доступа файл из его кэша не откроется.
    caching = {"Cache-Control": "private, no-cache", "Vary": "Cookie"}
    response = FileResponse(
        file.path,
        stat_result=file.stat,
        media_type=file.content_type,
        filename=file.download_name,
        content_disposition_type="inline",
        headers={
            **caching,
            "X-Content-Type-Options": "nosniff",
            # Иначе GZipMiddleware сожмёт кусок видео, и перемотка сломается.
            "Content-Encoding": "identity",
        },
    )
    etag = response.headers["etag"]
    known = request.headers.get("if-none-match", "").split(",")
    if etag in (tag.strip().removeprefix("W/") for tag in known):
        return Response(status_code=304, headers={**caching, "ETag": etag})
    return response


async def _delete(session: AsyncSession, client_id: Id, material_id: Id) -> OkResponse:
    try:
        await service.delete_material(session, DEFAULT_ACCOUNT_ID, client_id, material_id)
    except MaterialError as exc:
        _raise(exc)
    return OkResponse()


# --- анкета -------------------------------------------------------------------


@public_router.post("/materials", status_code=201, dependencies=[Depends(materials_rate_limit)])
async def upload_brief_material(
    request: Request,
    session: Session,
    name: Name = "",
    upload_token: Annotated[str | None, Header(alias="X-Upload-Token")] = None,
) -> MaterialOut:
    """Файл к только что отправленной анкете по `upload_token` из ответа `POST /briefs`."""
    brief_id = service.verify_upload_token(upload_token) if upload_token else None
    if brief_id is None:
        raise HTTPException(401, "upload_token_invalid")
    return await _upload(request, session, name, brief_id=brief_id)


# --- личный кабинет -----------------------------------------------------------


@cabinet_router.get("")
async def cabinet_materials(client: CurrentClient, session: Session) -> MaterialsOut:
    return await _list(session, client.id)


@cabinet_router.post("", status_code=201, dependencies=[Depends(materials_rate_limit)])
async def cabinet_upload_material(
    request: Request,
    client: CurrentClient,
    session: Session,
    name: Name = "",
    brief_id: Id | None = None,
) -> MaterialOut:
    """Загрузить файл. `brief_id` — своя анкета, к которой он относится."""
    return await _upload(request, session, name, client_id=client.id, brief_id=brief_id)


@cabinet_router.get("/{material_id}/file")
async def cabinet_material_file(
    request: Request, material_id: Id, client: CurrentClient, session: Session
) -> Response:
    return await _file(request, session, client.id, material_id)


@cabinet_router.delete("/{material_id}")
async def cabinet_delete_material(
    material_id: Id, client: CurrentClient, session: Session
) -> OkResponse:
    """Удалить свой материал, пока он не использован в рекламе."""
    return await _delete(session, client.id, material_id)


# --- панель управления и бот --------------------------------------------------


@admin_router.get("/clients/{client_id}/materials")
@internal_router.get("/clients/{client_id}/materials")
async def client_materials(client_id: Id, session: Session) -> MaterialsOut:
    return await _list(session, client_id)


# У бота один адрес на всех, поэтому ограничение по IP только у панели.
@admin_router.post(
    "/clients/{client_id}/materials",
    status_code=201,
    dependencies=[Depends(materials_rate_limit)],
)
@internal_router.post("/clients/{client_id}/materials", status_code=201)
async def upload_client_material(
    client_id: Id,
    request: Request,
    session: Session,
    name: Name = "",
    brief_id: Id | None = None,
) -> MaterialOut:
    """Оператор добавляет файл клиента (например, присланный в переписке)."""
    return await _upload(
        request, session, name, client_id=client_id, brief_id=brief_id, by_operator=True
    )


@admin_router.get("/clients/{client_id}/materials/{material_id}/file")
@internal_router.get("/clients/{client_id}/materials/{material_id}/file")
async def client_material_file(
    request: Request, client_id: Id, material_id: Id, session: Session
) -> Response:
    return await _file(request, session, client_id, material_id)


@admin_router.delete("/clients/{client_id}/materials/{material_id}")
@internal_router.delete("/clients/{client_id}/materials/{material_id}")
async def delete_client_material(client_id: Id, material_id: Id, session: Session) -> OkResponse:
    return await _delete(session, client_id, material_id)
