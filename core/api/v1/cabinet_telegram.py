"""Подключение Telegram к личному кабинету: кнопка в кабинете и маршруты бота.

Внутренние маршруты наружу закрыты белым списком `infra/Caddyfile`.
"""

from __future__ import annotations

from typing import Annotated, NoReturn

from config.settings import get_settings
from db.models import Client
from db.session import get_session
from fastapi import APIRouter, Cookie, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field
from services.telegram_link import (
    TelegramLinkError,
    connect_telegram,
    create_link,
    disconnect_telegram,
    preview_link,
)
from sqlalchemy.ext.asyncio import AsyncSession

from core.api.v1.cabinet import (
    _SESSION_COOKIE,
    DEFAULT_ACCOUNT_ID,
    OkResponse,
    _authenticated_client,
    _set_session_cookie,
)

router = APIRouter(prefix="/cabinet/telegram", tags=["cabinet"])
internal_router = APIRouter(prefix="/clients/telegram-link", tags=["clients"])

Session = Annotated[AsyncSession, Depends(get_session)]

_STATUS = {
    "access_revoked": 401,
    "bot_not_configured": 503,
    "link_code_invalid": 404,
    "telegram_taken": 409,
}


class TelegramStatusOut(BaseModel):
    connected: bool


class TelegramLinkOut(BaseModel):
    url: str


class LinkCodeIn(BaseModel):
    """Код можно прислать вместе с приставкой `c_`, как он пришёл в /start."""

    code: str = Field(min_length=1, max_length=64)


class LinkPreviewOut(BaseModel):
    name: str | None
    email: str | None


class ConnectIn(LinkCodeIn):
    telegram_user_id: int = Field(gt=0, lt=2**63)


def _raise(exc: TelegramLinkError) -> NoReturn:
    raise HTTPException(_STATUS[exc.code], exc.code) from exc


async def _current_client(
    session: Session,
    session_cookie: Annotated[str | None, Cookie(alias=_SESSION_COOKIE)] = None,
    token: Annotated[str | None, Query()] = None,
) -> Client:
    secret = get_settings().secret_key.get_secret_value()
    return await _authenticated_client(session, secret, session_cookie, token)


CurrentClient = Annotated[Client, Depends(_current_client)]


@router.get("")
async def telegram_status(client: CurrentClient) -> TelegramStatusOut:
    return TelegramStatusOut(connected=client.telegram_user_id is not None)


@router.post("/link")
async def telegram_link(client: CurrentClient, session: Session) -> TelegramLinkOut:
    """Ссылка на бота, 15 минут. 503 `bot_not_configured`, если не задан `BOT_USERNAME`."""
    try:
        url = await create_link(session, client)
    except TelegramLinkError as exc:
        _raise(exc)
    await session.commit()
    return TelegramLinkOut(url=url)


@router.delete("")
async def telegram_disconnect(
    client: CurrentClient, session: Session, response: Response
) -> OkResponse:
    """Отключить Telegram. Остальные сессии гаснут, на этом устройстве вход остаётся."""
    try:
        boundary = await disconnect_telegram(session, client)
    except TelegramLinkError as exc:
        _raise(exc)
    await session.commit()
    _set_session_cookie(response, client.id, issued_at=boundary)
    return OkResponse()


@internal_router.post("/preview")
async def link_preview(data: LinkCodeIn, session: Session) -> LinkPreviewOut:
    """Чей кабинет подключаем: имя и почта замаскированы. Код не тратится."""
    try:
        preview = await preview_link(session, DEFAULT_ACCOUNT_ID, data.code)
    except TelegramLinkError as exc:
        _raise(exc)
    return LinkPreviewOut(name=preview.name, email=preview.email)


@internal_router.post("")
async def link_connect(data: ConnectIn, session: Session) -> OkResponse:
    """Подключить Telegram. 404 `link_code_invalid`, 409 `telegram_taken`."""
    try:
        await connect_telegram(session, DEFAULT_ACCOUNT_ID, data.code, data.telegram_user_id)
    except TelegramLinkError as exc:
        _raise(exc)
    await session.commit()
    return OkResponse()
