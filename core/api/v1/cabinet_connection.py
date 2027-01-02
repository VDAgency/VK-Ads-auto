"""Рекламный кабинет в личном кабинете клиента: состояние, ввод ключей, «Разрешить».

Клиент определяется только сессией: ссылка из письма здесь не принимается.
"""

from __future__ import annotations

from typing import Annotated

from config.settings import get_settings
from db.models import Client
from db.session import get_session
from fastapi import APIRouter, Cookie, Depends, HTTPException
from pydantic import BaseModel, ConfigDict
from services.client_connection import client_connection
from services.client_keys import connect_by_keys
from services.connections import get_connection
from services.vk_oauth_code import start_consent
from sqlalchemy.ext.asyncio import AsyncSession

from core.api.rate_limit import check_client_keys_limit
from core.api.v1.cabinet import _SESSION_COOKIE, DEFAULT_ACCOUNT_ID, _authenticated_client
from core.api.v1.client_keys import KeysIn, keys_errors

router = APIRouter(prefix="/cabinet/connection", tags=["cabinet"])

Session = Annotated[AsyncSession, Depends(get_session)]


def require_oauth_enabled() -> None:
    """Способ выключен: маршрута как будто нет, даже без проверки входа."""
    if not get_settings().vk_oauth_code_enabled:
        raise HTTPException(status_code=404, detail="Not Found")


async def session_client(
    session: Session,
    session_cookie: Annotated[str | None, Cookie(alias=_SESSION_COOKIE)] = None,
) -> Client:
    secret = get_settings().secret_key.get_secret_value()
    return await _authenticated_client(session, secret, session_cookie, None)


SessionClient = Annotated[Client, Depends(session_client)]


class ClientConnectionOut(BaseModel):
    """`services.client_connection.ClientConnection`: только то, что видно клиенту."""

    model_config = ConfigDict(from_attributes=True)

    state: str
    title: str
    hint: str
    method: str
    keys_expected: bool
    consent_expected: bool
    cabinet_title: str | None
    cabinet_number: str | None


class ConsentOut(BaseModel):
    url: str


async def _state(session: AsyncSession, client: Client) -> ClientConnectionOut:
    view = await get_connection(session, DEFAULT_ACCOUNT_ID, client)
    return ClientConnectionOut.model_validate(client_connection(view))


@router.get("")
async def get_client_connection(client: SessionClient, session: Session) -> ClientConnectionOut:
    return await _state(session, client)


@router.post("/keys")
async def post_own_keys(
    data: KeysIn, client: SessionClient, session: Session
) -> ClientConnectionOut:
    """Подключить свой рекламный кабинет парой ключей или обновить доступ к нему."""
    check_client_keys_limit(client.id, by_operator=False)
    with keys_errors():
        await connect_by_keys(
            session,
            DEFAULT_ACCOUNT_ID,
            client.id,
            oauth_client_id=data.client_id,
            oauth_client_secret=data.client_secret,
            by_operator=False,
        )
    return await _state(session, client)


@router.post("/oauth/start", dependencies=[Depends(require_oauth_enabled)])
async def start_oauth(client: SessionClient, session: Session) -> ConsentOut:
    """Адрес страницы согласия VK. Открывать в обычном браузере, где клиент вошёл."""
    with keys_errors():
        return ConsentOut(url=await start_consent(session, client))
