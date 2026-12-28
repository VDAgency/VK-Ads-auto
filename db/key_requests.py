"""Выборки для запросов ключей у kotbot (spec 2026-12-22 §7).

Строки блокируются (`FOR UPDATE`) на время работы с VK: двойное нажатие кнопки или
опрос, совпавший с ручной отправкой файла, не должны обработать запрос дважды.
SQLite в тестах блокировку игнорирует.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from db.models import KeyRequest, KotbotChat

DRAFT = "draft"
SENT = "sent"
REVIEW = "review"
DONE = "done"
CANCELLED = "cancelled"
OPEN_STATUSES = (DRAFT, SENT, REVIEW)


async def create_key_request(
    session: AsyncSession,
    account_id: int,
    *,
    client_id: int,
    brief_id: int,
    cabinet_ref: str,
    channel: str,
    message_text: str,
    random_id: int,
) -> KeyRequest:
    row = KeyRequest(
        account_id=account_id,
        client_id=client_id,
        brief_id=brief_id,
        cabinet_ref=cabinet_ref,
        status=DRAFT,
        channel=channel,
        message_text=message_text,
        random_id=random_id,
    )
    session.add(row)
    await session.flush()
    return row


async def lock_key_request(
    session: AsyncSession, account_id: int, request_id: int
) -> KeyRequest | None:
    """Запрос тенанта с блокировкой строки; данные перечитываются из БД."""
    stmt = (
        select(KeyRequest)
        .where(KeyRequest.account_id == account_id, KeyRequest.id == request_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def list_open_key_requests(
    session: AsyncSession, account_id: int, *, lock: bool = False
) -> Sequence[KeyRequest]:
    """Незавершённые запросы, старые первыми."""
    stmt = (
        select(KeyRequest)
        .where(KeyRequest.account_id == account_id, KeyRequest.status.in_(OPEN_STATUSES))
        .order_by(KeyRequest.id)
    )
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return list((await session.execute(stmt)).scalars().all())


async def list_completed_key_requests(
    session: AsyncSession, account_id: int, since: datetime
) -> Sequence[KeyRequest]:
    """Запросы, по которым кабинет подключён не раньше `since`, свежие первыми."""
    stmt = (
        select(KeyRequest)
        .where(
            KeyRequest.account_id == account_id,
            KeyRequest.status == DONE,
            KeyRequest.completed_at >= since,
        )
        .order_by(KeyRequest.id.desc())
    )
    return list((await session.execute(stmt)).scalars().all())


async def get_kotbot_chat(
    session: AsyncSession, account_id: int, *, lock: bool = False
) -> KotbotChat | None:
    stmt = select(KotbotChat).where(KotbotChat.account_id == account_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return (await session.execute(stmt)).scalar_one_or_none()


async def replace_kotbot_chat(
    session: AsyncSession,
    account_id: int,
    *,
    token_encrypted: str,
    community_id: str,
    community_name: str,
) -> KotbotChat:
    """Подключить сообщество заново. Чат после этого выбирается ещё раз."""
    await delete_kotbot_chat(session, account_id)
    row = KotbotChat(
        account_id=account_id,
        token_encrypted=token_encrypted,
        community_id=community_id,
        community_name=community_name,
        last_seen_cmid=0,
        stuck_polls=0,
    )
    session.add(row)
    await session.flush()
    return row


async def delete_kotbot_chat(session: AsyncSession, account_id: int) -> None:
    """Забыть чат вместе с ключом сообщества."""
    await session.execute(delete(KotbotChat).where(KotbotChat.account_id == account_id))
