"""Ввод пары ключей за клиента: панель (`/admin/clients/{id}/keys`) и близнец для бота.

Ключи приходят только в теле запроса и обратно не возвращаются. Ошибки отвечают
`detail = {code, message}`, текст готов к показу.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated

from db.repositories import get_client
from db.session import get_session
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, SecretStr
from services.client_errors import ClientError
from services.client_keys import (
    BAD_KEYS,
    NEEDS_OPERATOR,
    OTHER_CLIENT,
    TOKEN_LIMIT,
    VK_UNAVAILABLE,
    ClientKeysError,
    connect_by_keys,
)
from services.connections import get_connection
from services.secret_box import NotConfiguredError
from sqlalchemy.ext.asyncio import AsyncSession

from core.api.rate_limit import check_client_keys_limit
from core.api.v1.admin import require_admin
from core.api.v1.clients import ConnectionOut, raise_client_error

DEFAULT_ACCOUNT_ID = 1

_shared = APIRouter()
admin_router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)])
internal_router = APIRouter(tags=["clients"])

_STATUS = {
    BAD_KEYS: 422,
    TOKEN_LIMIT: 422,
    OTHER_CLIENT: 409,
    NEEDS_OPERATOR: 409,
    VK_UNAVAILABLE: 503,
}


class KeysIn(BaseModel):
    client_id: SecretStr = Field(min_length=1, max_length=512)
    client_secret: SecretStr = Field(min_length=1, max_length=512)


class OperatorKeysIn(KeysIn):
    """`take_shared` — оператор подтвердил, что общий кабинет закрепляется за клиентом."""

    take_shared: bool = False


@contextmanager
def keys_errors() -> Iterator[None]:
    """Отказы подключения → HTTP. Общее для клиента и оператора."""
    try:
        yield
    except ClientKeysError as exc:
        detail = {"code": exc.code, "message": exc.message}
        raise HTTPException(_STATUS[exc.code], detail) from None
    except ClientError as exc:
        raise_client_error(exc)
    except NotConfiguredError:
        raise HTTPException(
            500,
            {
                "code": "encryption_key_missing",
                "message": "Подключение сейчас недоступно: сервис не настроен.",
            },
        ) from None


@_shared.post("/clients/{client_id}/keys")
async def post_client_keys(
    client_id: int,
    data: OperatorKeysIn,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ConnectionOut:
    """Подключить рекламный кабинет клиента парой ключей или заменить доступ."""
    check_client_keys_limit(client_id, by_operator=True)
    with keys_errors():
        await connect_by_keys(
            session,
            DEFAULT_ACCOUNT_ID,
            client_id,
            oauth_client_id=data.client_id,
            oauth_client_secret=data.client_secret,
            by_operator=True,
            take_shared=data.take_shared,
        )
    client = await get_client(session, DEFAULT_ACCOUNT_ID, client_id)
    if client is None:
        raise HTTPException(404, "client_not_found")
    return ConnectionOut.model_validate(await get_connection(session, DEFAULT_ACCOUNT_ID, client))


admin_router.include_router(_shared)
internal_router.include_router(_shared)
