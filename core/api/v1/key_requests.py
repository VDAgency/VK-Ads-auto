"""Внутренний API запросов ключей у kotbot (`/api/v1/key-requests`, spec 2026-12-22).

Тонкий роутер: состояния, сверка кабинета и работа с VK — в `services/key_requests`.
Ни один ответ не содержит ключей или токенов. Снаружи путь закрыт белым списком
`infra/Caddyfile`: сюда ходят только бот и n8n внутри compose-сети.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Annotated

from db.session import get_session
from fastapi import APIRouter, Depends, HTTPException, Response
from integrations.vk_community import VkCommunityUnreachable
from integrations.vk_messages import VkMessagesRejected, VkMessagesUnavailable
from integrations.vk_oauth import VkOAuthUnavailable
from pydantic import BaseModel, ConfigDict, Field
from services import key_requests as service
from services import kotbot_cabinets
from services.key_file_parser import MAX_FILE_BYTES, UnsupportedKeyFile
from services.notifier import NotifyButton, notify_operator
from services.secret_box import InvalidToken, NotConfiguredError
from services.vk_identity import VkUnreachableError
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter(prefix="/key-requests", tags=["key-requests"])

DEFAULT_ACCOUNT_ID = 1

Session = Annotated[AsyncSession, Depends(get_session)]


class KeyRequestIn(BaseModel):
    brief_id: int
    cabinet_ref: str = Field(min_length=1, max_length=200)


class CredentialsIn(BaseModel):
    """Ключи текстом или файлом. Обратно не возвращаются и в логи не попадают."""

    text: str = Field(default="", max_length=20_000, repr=False)
    file_b64: str | None = Field(default=None, max_length=MAX_FILE_BYTES * 4 // 3 + 4, repr=False)
    filename: str = Field(default="", max_length=255)


class ConfirmIn(BaseModel):
    """Какой кабинет подтверждает оператор: номер, показанный ему на экране."""

    external_id: str = Field(min_length=1, max_length=64)


class ChatTokenIn(BaseModel):
    token: str = Field(min_length=8, max_length=512, repr=False)


class ChatPeerIn(BaseModel):
    peer_id: int


class KeyRequestOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    brief_id: int | None
    client_id: int
    client_name: str | None
    cabinet_ref: str | None
    cabinet_title: str | None
    status: str
    channel: str
    message_text: str
    sent_at: datetime | None
    found_external_id: str | None
    found_title: str | None
    ad_account_id: int | None
    last_error: str | None
    created_at: datetime


class ChatOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    community_name: str
    peer_id: int | None
    peer_title: str | None
    last_error: str | None


class KeyRequestsOut(BaseModel):
    """Открытые и недавно готовые запросы плюс состояние чата — всё, что нужно экрану `/keys`."""

    items: list[KeyRequestOut]
    chat: ChatOut | None


class ConversationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    peer_id: int
    title: str


class ConversationsOut(BaseModel):
    items: list[ConversationOut]


class PollOut(BaseModel):
    messages: int
    connected: int
    review: int
    reminded: int
    error: str | None


@contextmanager
def _http_errors() -> Iterator[None]:
    """Отказы сервиса → HTTP с кодом, который бот превращает в понятный текст."""
    try:
        yield
    except service.KeyRequestNotFound:
        raise HTTPException(404, "not_found") from None
    except service.InvalidCabinetRef:
        raise HTTPException(422, "invalid_cabinet_ref") from None
    except service.KeysNotFound:
        raise HTTPException(422, "keys_not_found") from None
    except UnsupportedKeyFile:
        raise HTTPException(422, "unsupported_file") from None
    except service.KeysRejected as exc:
        raise HTTPException(422, exc.reason) from None
    except VkCommunityUnreachable:
        raise HTTPException(422, "community_unreachable") from None
    except service.DuplicateKeyRequest:
        raise HTTPException(409, "duplicate_request") from None
    except service.WrongStatus:
        raise HTTPException(409, "wrong_status") from None
    except service.ChatNotConnected:
        raise HTTPException(409, "chat_not_connected") from None
    except VkMessagesRejected:
        raise HTTPException(409, "chat_rejected") from None
    except (VkMessagesUnavailable, VkOAuthUnavailable, VkUnreachableError):
        raise HTTPException(503, "vk_unavailable") from None
    except (NotConfiguredError, InvalidToken):
        raise HTTPException(500, "encryption_key_missing") from None


@router.get("")
async def list_key_requests(session: Session) -> KeyRequestsOut:
    """Открытые запросы и подключённый чат."""
    chat = await service.get_chat(session, DEFAULT_ACCOUNT_ID)
    return KeyRequestsOut(
        items=[
            KeyRequestOut.model_validate(item)
            for item in await service.list_requests(session, DEFAULT_ACCOUNT_ID)
        ],
        chat=ChatOut.model_validate(chat) if chat is not None else None,
    )


@router.post("", status_code=201)
async def create_key_request(payload: KeyRequestIn, session: Session) -> KeyRequestOut:
    """Подготовить запрос по брифу (без отправки)."""
    with _http_errors():
        view = await service.create_request(
            session, DEFAULT_ACCOUNT_ID, payload.brief_id, payload.cabinet_ref
        )
    await session.commit()
    return KeyRequestOut.model_validate(view)


# Служебные пути объявлены раньше `/{request_id}/…`, чтобы не спорить с ним.


@router.post("/poll")
async def poll_key_requests(session: Session) -> PollOut:
    """Проверить чаты и сроки: бот раз в 2 минуты, n8n про запас."""
    with _http_errors():
        report = await service.poll(session, DEFAULT_ACCOUNT_ID)
    for notice in report.notices:
        await notify_operator(notice, [NotifyButton("🔑 Открыть запросы ключей", "keys")])
    await kotbot_cabinets.announce_connected(session, DEFAULT_ACCOUNT_ID, report.connected_clients)
    personal = await kotbot_cabinets.poll(session, DEFAULT_ACCOUNT_ID)
    report.add(personal)
    report.error = report.error or personal.error
    return PollOut(
        messages=report.messages,
        connected=report.connected,
        review=report.review,
        reminded=report.reminded,
        error=report.error,
    )


@router.put("/chat")
async def connect_chat(payload: ChatTokenIn, session: Session) -> ConversationsOut:
    """Подключить сообщество по его ключу и показать чаты на выбор."""
    with _http_errors():
        chats = await service.save_chat_token(session, DEFAULT_ACCOUNT_ID, payload.token)
    await session.commit()
    return ConversationsOut(items=[ConversationOut.model_validate(chat) for chat in chats])


@router.put("/chat/peer")
async def choose_chat(payload: ChatPeerIn, session: Session) -> ChatOut:
    """Выбрать чат с kotbot."""
    with _http_errors():
        chat = await service.choose_chat(session, DEFAULT_ACCOUNT_ID, payload.peer_id)
    await session.commit()
    return ChatOut.model_validate(chat)


@router.delete("/chat", status_code=204)
async def disconnect_chat(session: Session) -> Response:
    """Отключить чат и стереть ключ сообщества."""
    await service.disconnect_chat(session, DEFAULT_ACCOUNT_ID)
    await session.commit()
    return Response(status_code=204)


@router.post("/{request_id}/send")
async def send_key_request(request_id: int, session: Session) -> KeyRequestOut:
    """Отправить запрос в чат kotbot."""
    with _http_errors():
        view = await service.send_request(session, DEFAULT_ACCOUNT_ID, request_id)
    await session.commit()
    return KeyRequestOut.model_validate(view)


@router.post("/{request_id}/sent")
async def mark_key_request_sent(request_id: int, session: Session) -> KeyRequestOut:
    """Оператор отправил текст сам."""
    with _http_errors():
        view = await service.mark_sent(session, DEFAULT_ACCOUNT_ID, request_id)
    await session.commit()
    return KeyRequestOut.model_validate(view)


@router.post("/{request_id}/credentials")
async def submit_key_request_credentials(
    request_id: int, payload: CredentialsIn, session: Session
) -> KeyRequestOut:
    """Принять ключи, присланные оператором."""
    data: bytes | None = None
    if payload.file_b64 is not None:
        try:
            data = base64.b64decode(payload.file_b64, validate=True)
        except (binascii.Error, ValueError):
            raise HTTPException(422, "unsupported_file") from None
    with _http_errors():
        view = await service.submit_credentials(
            session,
            DEFAULT_ACCOUNT_ID,
            request_id,
            text=payload.text,
            data=data,
            filename=payload.filename,
        )
    await session.commit()
    await kotbot_cabinets.announce_done(session, DEFAULT_ACCOUNT_ID, view)
    return KeyRequestOut.model_validate(view)


@router.post("/{request_id}/confirm")
async def confirm_key_request(
    request_id: int, payload: ConfirmIn, session: Session
) -> KeyRequestOut:
    """Подтвердить кабинет, номер которого не совпал с запросом."""
    with _http_errors():
        view = await service.confirm_review(
            session, DEFAULT_ACCOUNT_ID, request_id, payload.external_id
        )
    await session.commit()
    await kotbot_cabinets.announce_done(session, DEFAULT_ACCOUNT_ID, view)
    return KeyRequestOut.model_validate(view)


@router.post("/{request_id}/reject")
async def reject_key_request(request_id: int, session: Session) -> KeyRequestOut:
    """Отклонить присланные ключи и ждать дальше."""
    with _http_errors():
        view = await service.reject_review(session, DEFAULT_ACCOUNT_ID, request_id)
    await session.commit()
    return KeyRequestOut.model_validate(view)


@router.post("/{request_id}/cancel")
async def cancel_key_request(request_id: int, session: Session) -> KeyRequestOut:
    """Снять запрос."""
    with _http_errors():
        view = await service.cancel_request(session, DEFAULT_ACCOUNT_ID, request_id)
    await session.commit()
    return KeyRequestOut.model_validate(view)
