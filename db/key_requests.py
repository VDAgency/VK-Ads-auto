"""Выборки для запросов ключей у kotbot (spec 2026-12-22 §7).

Порядок блокировок один на весь проект: чат, затем клиент, затем его запросы по
возрастанию id, несколько клиентов тоже по возрастанию. Иначе приём ключей и смена
способа, архив или объединение ждали бы друг друга. Запросы к VK и kotbot идут без
блокировок: прочитать, сходить наружу, занять строку и проверить её состояние заново.
SQLite в тестах блокировку игнорирует.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime

from sqlalchemy import delete, func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from db.models import Client, KeyRequest, KotbotChat

DRAFT = "draft"
SENT = "sent"
REVIEW = "review"
DONE = "done"
CANCELLED = "cancelled"
# Автомат kotbot: рекламный кабинет ещё создаётся или создать его не вышло.
CREATING = "creating"
CREATE_FAILED = "create_failed"
OPEN_STATUSES = (DRAFT, SENT, REVIEW)
UNFINISHED_STATUSES = (*OPEN_STATUSES, CREATING, CREATE_FAILED)

COMMUNITY_CHAT = "community"
PERSONAL_CHAT = "personal"

logger = logging.getLogger(__name__)

_held: set[str] = set()


@asynccontextmanager
async def exclusive(session: AsyncSession, name: str) -> AsyncIterator[bool]:
    """Занять дело `name` на время долгих внешних вызовов; `False` — им уже заняты.

    Строки и транзакцию не держит. Между процессами действует блокировка PostgreSQL на
    своём соединении: после падения процесса она снимается сама. В SQLite (тесты) и
    внутри процесса хватает множества занятых имён.
    """
    if name in _held:
        yield False
        return
    _held.add(name)
    try:
        bind = session.bind
        if not isinstance(bind, AsyncEngine) or bind.dialect.name != "postgresql":
            yield True
            return
        key = int.from_bytes(hashlib.sha256(name.encode()).digest()[:8], "big", signed=True)
        async with bind.connect() as raw:
            connection = await raw.execution_options(isolation_level="AUTOCOMMIT")
            free = bool(await connection.scalar(select(func.pg_try_advisory_lock(key))))
            try:
                yield free
            finally:
                if free:
                    try:
                        await connection.scalar(select(func.pg_advisory_unlock(key)))
                    except SQLAlchemyError:
                        # Закрытое соединение отпускает блокировку, вернувшееся в пул нет.
                        logger.warning("advisory lock was not released cleanly")
                        await connection.invalidate()
    finally:
        _held.discard(name)


async def create_key_request(
    session: AsyncSession,
    account_id: int,
    *,
    client_id: int,
    brief_id: int | None,
    cabinet_ref: str | None,
    channel: str,
    message_text: str,
    random_id: int,
    status: str = DRAFT,
    cabinet_title: str | None = None,
) -> KeyRequest:
    row = KeyRequest(
        account_id=account_id,
        client_id=client_id,
        brief_id=brief_id,
        cabinet_ref=cabinet_ref,
        cabinet_title=cabinet_title,
        status=status,
        channel=channel,
        message_text=message_text,
        random_id=random_id,
    )
    session.add(row)
    await session.flush()
    return row


# Сколько раз перечитываем владельца запроса, если клиентов в это время объединяют.
_LOCK_ATTEMPTS = 5


async def _lock_clients(session: AsyncSession, account_id: int, client_ids: set[int]) -> None:
    await session.execute(
        select(Client.id)
        .where(Client.account_id == account_id, Client.id.in_(client_ids))
        .order_by(Client.id)
        .with_for_update()
    )


async def get_key_request(
    session: AsyncSession, account_id: int, request_id: int
) -> KeyRequest | None:
    """Запрос тенанта без блокировки; данные перечитываются из БД."""
    stmt = (
        select(KeyRequest)
        .where(KeyRequest.account_id == account_id, KeyRequest.id == request_id)
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def lock_key_request(
    session: AsyncSession, account_id: int, request_id: int
) -> KeyRequest | None:
    """Занять клиента и его запрос; данные перечитываются из БД."""
    stmt = (
        select(KeyRequest)
        .where(KeyRequest.account_id == account_id, KeyRequest.id == request_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    for _ in range(_LOCK_ATTEMPTS):
        # Откат точки сохранения отпускает и занятое внутри неё.
        attempt = await session.begin_nested()
        owner = await session.scalar(
            select(KeyRequest.client_id).where(
                KeyRequest.account_id == account_id, KeyRequest.id == request_id
            )
        )
        if owner is not None:
            await _lock_clients(session, account_id, {owner})
            row = (await session.execute(stmt)).scalar_one_or_none()
            if row is not None and row.client_id != owner:
                await attempt.rollback()
                continue
            await attempt.commit()
            return row
        await attempt.commit()
        return None
    raise RuntimeError("key request owner keeps changing")


async def list_open_key_requests(
    session: AsyncSession, account_id: int, statuses: Sequence[str] = OPEN_STATUSES
) -> Sequence[KeyRequest]:
    """Запросы, которые ждут ключей или решения, старые первыми, без блокировки."""
    stmt = (
        select(KeyRequest)
        .where(KeyRequest.account_id == account_id, KeyRequest.status.in_(statuses))
        .order_by(KeyRequest.id)
        .execution_options(populate_existing=True)
    )
    return list((await session.execute(stmt)).scalars().all())


async def list_cabinet_claims(session: AsyncSession, account_id: int) -> Sequence[KeyRequest]:
    """Запросы с известным номером кабинета в любом состоянии, свежие первыми, без блокировки."""
    stmt = (
        select(KeyRequest)
        .where(KeyRequest.account_id == account_id, KeyRequest.cabinet_ref.is_not(None))
        .order_by(KeyRequest.id.desc())
        .execution_options(populate_existing=True)
    )
    return list((await session.execute(stmt)).scalars().all())


async def lock_open_key_requests(session: AsyncSession, account_id: int) -> Sequence[KeyRequest]:
    """Занять клиентов с незавершёнными запросами и сами запросы, старые первыми."""
    is_open = (KeyRequest.account_id == account_id, KeyRequest.status.in_(OPEN_STATUSES))
    owners_stmt = select(KeyRequest.client_id).where(*is_open).distinct()
    for _ in range(_LOCK_ATTEMPTS):
        attempt = await session.begin_nested()
        owners = set((await session.execute(owners_stmt)).scalars())
        await _lock_clients(session, account_id, owners)
        # Пока ждали, запрос мог перейти к другому клиенту или появиться у нового.
        if set((await session.execute(owners_stmt)).scalars()) <= owners:
            stmt = (
                select(KeyRequest)
                .where(*is_open, KeyRequest.client_id.in_(owners))
                .order_by(KeyRequest.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            rows = list((await session.execute(stmt)).scalars().all())
            await attempt.commit()
            return rows
        await attempt.rollback()
    raise RuntimeError("owners of key requests keep changing")


async def list_creating_requests(session: AsyncSession, account_id: int) -> Sequence[KeyRequest]:
    """Запросы на шаге создания кабинета, старые первыми."""
    stmt = (
        select(KeyRequest)
        .where(KeyRequest.account_id == account_id, KeyRequest.status == CREATING)
        .order_by(KeyRequest.id)
    )
    return list((await session.execute(stmt)).scalars().all())


async def list_unfinished_client_requests(
    session: AsyncSession, account_id: int, client_ids: Sequence[int], *, lock: bool = False
) -> Sequence[KeyRequest]:
    """Незакрытые запросы этих клиентов вместе с шагом создания кабинета, свежие первыми.

    С `lock` клиента занимает вызывающий, до этого вызова. Строки при этом занимаются по
    возрастанию id, свежие первыми они становятся уже в памяти.
    """
    stmt = (
        select(KeyRequest)
        .where(
            KeyRequest.account_id == account_id,
            KeyRequest.client_id.in_(client_ids),
            KeyRequest.status.in_(UNFINISHED_STATUSES),
        )
        .order_by(KeyRequest.id)
    )
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return list((await session.execute(stmt)).scalars().all())[::-1]


def finish_key_request(row: KeyRequest, status: str) -> None:
    """Закрыть запрос и стереть присланные ключи."""
    row.status = status
    row.credentials_encrypted = None
    row.last_error = None
    row.completed_at = datetime.now(UTC)


async def cancel_client_requests(session: AsyncSession, account_id: int, client_id: int) -> int:
    """Снять все незакрытые запросы клиента: смена способа, архив, подключение (У8)."""
    rows = await list_unfinished_client_requests(session, account_id, [client_id], lock=True)
    for row in rows:
        finish_key_request(row, CANCELLED)
    await session.flush()
    return len(rows)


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
    session: AsyncSession, account_id: int, *, lock: bool = False, kind: str = COMMUNITY_CHAT
) -> KotbotChat | None:
    stmt = select(KotbotChat).where(KotbotChat.account_id == account_id, KotbotChat.kind == kind)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    return (await session.execute(stmt)).scalar_one_or_none()


async def ensure_personal_chat(session: AsyncSession, account_id: int, peer_id: int) -> KotbotChat:
    """Строка личного чата с курсором. Чат в настройках сменился: курсор с нуля."""
    row = await get_kotbot_chat(session, account_id, lock=True, kind=PERSONAL_CHAT)
    if row is None:
        row = KotbotChat(account_id=account_id, kind=PERSONAL_CHAT, last_seen_cmid=0, stuck_polls=0)
        session.add(row)
    if row.peer_id != peer_id:
        row.peer_id = peer_id
        row.last_seen_cmid = 0
        row.stuck_polls = 0
        row.last_error = None
    await session.flush()
    return row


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
        kind=COMMUNITY_CHAT,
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
    await session.execute(
        delete(KotbotChat).where(
            KotbotChat.account_id == account_id, KotbotChat.kind == COMMUNITY_CHAT
        )
    )
