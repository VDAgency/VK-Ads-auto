"""Уведомления клиенту: запись намерения, захват перед отправкой, итог (spec 2027-01-02 §9).

Функции работают внутри транзакции вызывающего (без commit).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, cast

from sqlalchemy import CursorResult, and_, delete, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from db.models import ClientNotification

PENDING = "pending"
SENT = "sent"
FAILED = "failed"

# shortcut: срок захвата лежит в `last_error`, отдельной колонки нет. Появится миграция
# с `locked_until` — перенести туда.
_LEASE_PREFIX = "until "


def _lease(moment: datetime) -> str:
    return f"{_LEASE_PREFIX}{int(moment.timestamp())}"


async def add_client_notification(
    session: AsyncSession, account_id: int, client_id: int, kind: str, entity_id: int, channel: str
) -> bool:
    """Записать намерение уведомить. `False` — о событии уже уведомляли или собираются."""
    same = select(ClientNotification.id).where(
        ClientNotification.account_id == account_id,
        ClientNotification.client_id == client_id,
        ClientNotification.kind == kind,
        ClientNotification.entity_id == entity_id,
    )
    if (await session.execute(same)).first() is not None:
        return False
    try:
        async with session.begin_nested():
            session.add(
                ClientNotification(
                    account_id=account_id,
                    client_id=client_id,
                    kind=kind,
                    entity_id=entity_id,
                    channel=channel,
                    status=PENDING,
                )
            )
    except IntegrityError:
        # То же событие параллельно записал другой запрос.
        return False
    return True


async def list_due_client_notifications(
    session: AsyncSession, account_id: int, *, max_attempts: int, limit: int
) -> list[tuple[int, int]]:
    """Неотправленные, у которых попыток меньше `max_attempts`: `(id, attempts)`, старые первыми."""
    stmt = (
        select(ClientNotification.id, ClientNotification.attempts)
        .where(
            ClientNotification.account_id == account_id,
            ClientNotification.status != SENT,
            ClientNotification.attempts < max_attempts,
        )
        .order_by(ClientNotification.id)
        .limit(limit)
    )
    return [(row.id, row.attempts) for row in (await session.execute(stmt)).all()]


async def claim_client_notification(
    session: AsyncSession,
    account_id: int,
    notification_id: int,
    attempts: int,
    now: datetime,
    until: datetime,
) -> ClientNotification | None:
    """Занять отправку до `until` и засчитать попытку. `None` — занял кто-то другой.

    Одним UPDATE: два процесса не отправят одно и то же. Захват упавшего процесса
    истекает сам.
    """
    stmt = (
        update(ClientNotification)
        .where(
            ClientNotification.account_id == account_id,
            ClientNotification.id == notification_id,
            ClientNotification.attempts == attempts,
            ClientNotification.status != SENT,
            or_(
                ClientNotification.last_error.is_(None),
                ~ClientNotification.last_error.startswith(_LEASE_PREFIX),
                ClientNotification.last_error < _lease(now),
            ),
        )
        .values(status=PENDING, attempts=attempts + 1, last_error=_lease(until))
        .execution_options(synchronize_session=False)
    )
    result = cast(CursorResult[Any], await session.execute(stmt))
    if not result.rowcount:
        return None
    return await session.get(ClientNotification, notification_id, populate_existing=True)


async def finish_client_notification(
    session: AsyncSession, row: ClientNotification, *, channel: str, error: str | None
) -> None:
    """Записать итог попытки. `error=None` — доставлено."""
    await session.execute(
        update(ClientNotification)
        .where(_same_attempt(row))
        .values(channel=channel, status=FAILED if error else SENT, last_error=error)
        .execution_options(synchronize_session=False)
    )


async def was_notified_since(
    session: AsyncSession, row: ClientNotification, channel: str, since: datetime
) -> bool:
    """Ушло или прямо сейчас уходит другое уведомление того же вида этим каналом."""
    stmt = select(ClientNotification.id).where(
        ClientNotification.account_id == row.account_id,
        ClientNotification.client_id == row.client_id,
        ClientNotification.kind == row.kind,
        ClientNotification.id != row.id,
        ClientNotification.channel == channel,
        ClientNotification.status.in_((PENDING, SENT)),
        ClientNotification.attempts > 0,
        ClientNotification.created_at >= since,
    )
    return (await session.execute(stmt.limit(1))).first() is not None


async def drop_client_notification(session: AsyncSession, row: ClientNotification) -> None:
    """Забыть неотправленное: событие уже неактуально и может случиться снова."""
    await session.execute(
        delete(ClientNotification)
        .where(_same_attempt(row))
        .execution_options(synchronize_session=False)
    )


def _same_attempt(row: ClientNotification) -> Any:
    return and_(
        ClientNotification.account_id == row.account_id,
        ClientNotification.id == row.id,
        ClientNotification.attempts == row.attempts,
    )


async def get_last_client_notification(
    session: AsyncSession, account_id: int, client_id: int
) -> ClientNotification | None:
    stmt = (
        select(ClientNotification)
        .where(
            ClientNotification.account_id == account_id, ClientNotification.client_id == client_id
        )
        .order_by(ClientNotification.id.desc())
        .limit(1)
    )
    return (await session.execute(stmt)).scalar_one_or_none()
