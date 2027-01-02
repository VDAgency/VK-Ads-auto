"""Возврат клиента со страницы согласия VK (`/api/v1/vk/callback`, открыт наружу).

Итог всегда один: переход в личный кабинет с коротким кодом `?connect=...`. Ни код VK,
ни токены в этот адрес не попадают.
"""

from __future__ import annotations

import logging
from typing import Annotated

from config.settings import get_settings
from db.session import get_session
from fastapi import APIRouter, Cookie, Depends, HTTPException, Query
from fastapi.responses import RedirectResponse
from services.vk_oauth_code import CALLBACK_PATH, OAuthCodeError, finish_consent
from sqlalchemy.ext.asyncio import AsyncSession

from core.api.v1.cabinet import _SESSION_COOKIE, DEFAULT_ACCOUNT_ID
from core.api.v1.cabinet_connection import require_oauth_enabled, session_client

router = APIRouter(prefix="/vk", tags=["vk"])


class _HideSecretQuery(logging.Filter):
    """Журнал запросов uvicorn пишет адрес целиком, а в нём бывает пропуск: код VK или
    токен ссылки из письма. Параметры таких адресов не пишем."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(_hide(arg) if isinstance(arg, str) else arg for arg in record.args)
        return True


def _hide(value: str) -> str:
    path, found, query = value.partition("?")
    secret = path == CALLBACK_PATH or "token" in query.lower()
    return f"{path}?[hidden]" if found and secret else value


logging.getLogger("uvicorn.access").addFilter(_HideSecretQuery())


def _back(result: str) -> RedirectResponse:
    return RedirectResponse(
        f"{get_settings().public_base_url}/cabinet.html?connect={result}",
        status_code=303,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


@router.get("/callback", dependencies=[Depends(require_oauth_enabled)])
async def vk_callback(
    session: Annotated[AsyncSession, Depends(get_session)],
    code: Annotated[str, Query()] = "",
    state: Annotated[str, Query()] = "",
    session_cookie: Annotated[str | None, Cookie(alias=_SESSION_COOKIE)] = None,
) -> RedirectResponse:
    """Итоги: `connected`, `login`, `denied`, `expired`, `other_session`, `failed`, а также
    `bad_keys`, `token_limit`, `other_client`, `vk_unavailable`, `needs_operator`."""
    try:
        client = await session_client(session, session_cookie)
    except HTTPException:
        return _back("login")
    try:
        await finish_consent(session, DEFAULT_ACCOUNT_ID, client.id, code=code, state=state)
    except OAuthCodeError as exc:
        return _back(exc.code)
    return _back("connected")
