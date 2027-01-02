"""Вход в мини-приложение Telegram: одна страница для оператора и клиента."""

from __future__ import annotations

from typing import Annotated, Literal

from config.settings import get_settings
from db.repositories import get_operator_sessions_valid_from
from db.session import get_session
from db.sign_in import find_client_by_telegram_user
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from services.client_access import CLOSED_MESSAGE, can_log_in
from services.miniapp_auth import InitDataError, verify_init_data
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import JSONResponse

from core.api.rate_limit import miniapp_rate_limit
from core.api.v1.admin import _SESSION_COOKIE as ADMIN_COOKIE
from core.api.v1.admin import DEFAULT_ACCOUNT_ID, _set_admin_cookie
from core.api.v1.cabinet import _SESSION_COOKIE as CABINET_COOKIE
from core.api.v1.cabinet import _set_session_cookie

router = APIRouter(prefix="/miniapp", tags=["miniapp"])


class MiniappAuthIn(BaseModel):
    init_data: str = Field(max_length=8192)


class MiniappAuthOut(BaseModel):
    role: Literal["operator", "client", "guest"]


def _forget_sessions(response: Response) -> None:
    response.delete_cookie(ADMIN_COOKIE, path="/")
    response.delete_cookie(CABINET_COOKIE, path="/")


@router.post("/auth", response_model=MiniappAuthOut, dependencies=[Depends(miniapp_rate_limit)])
async def miniapp_auth(
    data: MiniappAuthIn,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> MiniappAuthOut | JSONResponse:
    """Войти по данным Telegram. Ставит cookie своей роли и стирает вторую (У18).

    401 `init_data_invalid` | `init_data_expired` (открыть приложение заново),
    403 с текстом для архивного клиента, 503 `bot_not_configured`.
    """
    settings = get_settings()
    bot_token = settings.bot_token.get_secret_value()
    if not bot_token:
        raise HTTPException(503, "bot_not_configured")
    try:
        visitor = verify_init_data(data.init_data, bot_token)
    except InitDataError as exc:
        raise HTTPException(401, exc.code) from None

    if settings.is_operator(visitor.user_id):
        boundary = await get_operator_sessions_valid_from(
            session, DEFAULT_ACCOUNT_ID, visitor.user_id
        )
        if visitor.issued_before(boundary):
            raise HTTPException(401, "init_data_expired")
        _set_admin_cookie(response, visitor.user_id)
        response.delete_cookie(CABINET_COOKIE, path="/")
        return MiniappAuthOut(role="operator")

    client = await find_client_by_telegram_user(session, DEFAULT_ACCOUNT_ID, visitor.user_id)
    if client is not None:
        if not can_log_in(client):
            # Не HTTPException: она отбросила бы стирание cookie.
            closed = JSONResponse({"detail": CLOSED_MESSAGE}, status_code=403)
            _forget_sessions(closed)
            return closed
        if visitor.issued_before(client.sessions_valid_from):
            raise HTTPException(401, "init_data_expired")
        _set_session_cookie(response, client.id)
        response.delete_cookie(ADMIN_COOKIE, path="/")
        return MiniappAuthOut(role="client")

    _forget_sessions(response)
    return MiniappAuthOut(role="guest")
