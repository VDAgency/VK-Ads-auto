"""Уведомления клиенту: запись намерения, захват перед отправкой, итог (spec 2027-01-02 §9).

Функции работают внутри транзакции вызывающего (без commit).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, cast

from sqlalchemy import CursorResult, and_, delete, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from db.models import Campaign, Client, ClientNotification

PENDING = "pending"
SENT = "sent"
FAILED = "failed"
# Писать некуда. Такая попытка не считается: контакт может появиться позже.
NO_CONTACT = "no_contact"

# Ключ в `Campaign.spec_json`: о чём ещё надо записать уведомление. Лежит в строке самой
# кампании, чтобы сохраниться вместе со статусом и не трогать клиента, пока кампания
# заблокирована: объединение блокирует их в обратном порядке.
_NOTICE_KEY = "client_notice"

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


def set_campaign_notice(campaign: Campaign, kind: str | None) -> None:
    """Запомнить в кампании, о чём сообщить клиенту; `None` — ни о чём."""
    spec = {k: v for k, v in (campaign.spec_json or {}).items() if k != _NOTICE_KEY}
    campaign.spec_json = spec if kind is None else {**spec, _NOTICE_KEY: kind}


def get_campaign_notice(campaign: Campaign) -> str | None:
    return (campaign.spec_json or {}).get(_NOTICE_KEY)


async def list_campaigns_with_notice(session: AsyncSession, account_id: int) -> list[int]:
    stmt = select(Campaign.id).where(
        Campaign.account_id == account_id,
        Campaign.spec_json[_NOTICE_KEY].as_string().is_not(None),
    )
    return list((await session.execute(stmt.order_by(Campaign.id))).scalars())


async def lock_free_campaign(
    session: AsyncSession, account_id: int, campaign_id: int
) -> Campaign | None:
    """Кампания с блокировкой, если её никто не держит: при остановке ждали бы ответа VK."""
    stmt = (
        select(Campaign)
        .where(Campaign.account_id == account_id, Campaign.id == campaign_id)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def add_campaign_notification(
    session: AsyncSession,
    account_id: int,
    client_id: int,
    kind: str,
    opposite: str,
    campaign_id: int,
    channel: str,
) -> bool:
    """Записать событие кампании. `False` — последнее сообщение о ней уже такое же.

    Зовут под блокировкой кампании. Ключ один на вид и кампанию, поэтому прошлое
    сообщение этого вида заменяется новой строкой: порядок сообщений задаёт id.
    """
    about = and_(
        ClientNotification.account_id == account_id,
        ClientNotification.client_id == client_id,
        ClientNotification.entity_id == campaign_id,
    )
    # Обратное событие, которое клиент не получил, устарело.
    await session.execute(
        delete(ClientNotification)
        .where(
            about,
            ClientNotification.kind == opposite,
            or_(
                ClientNotification.status == FAILED,
                and_(ClientNotification.status == PENDING, ClientNotification.attempts == 0),
            ),
        )
        .execution_options(synchronize_session=False)
    )
    last = (
        select(ClientNotification.kind)
        .where(about, ClientNotification.kind.in_((kind, opposite)))
        .order_by(ClientNotification.id.desc())
        .limit(1)
    )
    if (await session.execute(last)).scalar_one_or_none() == kind:
        return False
    await session.execute(
        delete(ClientNotification)
        .where(about, ClientNotification.kind == kind)
        .execution_options(synchronize_session=False)
    )
    return await add_client_notification(session, account_id, client_id, kind, campaign_id, channel)


async def has_earlier_notification(
    session: AsyncSession, row: ClientNotification, kind: str
) -> bool:
    """Было ли раньше этой строки сообщение вида `kind` о том же самом."""
    stmt = select(ClientNotification.id).where(
        ClientNotification.account_id == row.account_id,
        ClientNotification.client_id == row.client_id,
        ClientNotification.kind == kind,
        ClientNotification.entity_id == row.entity_id,
        ClientNotification.id < row.id,
    )
    return (await session.execute(stmt.limit(1))).first() is not None


async def list_due_client_notifications(
    session: AsyncSession, account_id: int, *, max_attempts: int, limit: int
) -> list[tuple[int, int, str | None]]:
    """Неотправленные, у которых попыток меньше `max_attempts`, старые первыми.

    Ответ — `(id, attempts, last_error)`. Ждущие контакта попадают сюда, только когда он
    появился: иначе они заняли бы всю очередь.
    """
    stmt = (
        select(ClientNotification.id, ClientNotification.attempts, ClientNotification.last_error)
        .join(Client, Client.id == ClientNotification.client_id)
        .where(
            ClientNotification.account_id == account_id,
            ClientNotification.status != SENT,
            ClientNotification.attempts < max_attempts,
            or_(
                ClientNotification.last_error.is_(None),
                ClientNotification.last_error != NO_CONTACT,
                Client.email != "",
                Client.telegram_user_id.is_not(None),
            ),
        )
        .order_by(ClientNotification.id)
        .limit(limit)
    )
    return [(row.id, row.attempts, row.last_error) for row in (await session.execute(stmt)).all()]


async def fail_exhausted_client_notifications(
    session: AsyncSession, account_id: int, *, max_attempts: int, now: datetime
) -> None:
    """Последняя попытка оборвалась вместе с процессом: больше не отправляем, так и пишем."""
    await session.execute(
        update(ClientNotification)
        .where(
            ClientNotification.account_id == account_id,
            ClientNotification.status == PENDING,
            ClientNotification.attempts >= max_attempts,
            ClientNotification.last_error.startswith(_LEASE_PREFIX),
            ClientNotification.last_error < _lease(now),
        )
        .values(status=FAILED, last_error="interrupted")
        .execution_options(synchronize_session=False)
    )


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
    """Записать итог попытки. `error=None` — доставлено, `NO_CONTACT` попытку не тратит."""
    attempts = row.attempts - 1 if error == NO_CONTACT else row.attempts
    await session.execute(
        update(ClientNotification)
        .where(_same_attempt(row))
        .values(
            channel=channel,
            status=FAILED if error else SENT,
            attempts=attempts,
            last_error=error,
        )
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


async def list_client_notifications(
    session: AsyncSession, account_id: int, client_id: int
) -> list[ClientNotification]:
    """Все уведомления клиента, свежие первыми."""
    stmt = (
        select(ClientNotification)
        .where(
            ClientNotification.account_id == account_id, ClientNotification.client_id == client_id
        )
        .order_by(ClientNotification.id.desc())
    )
    return list((await session.execute(stmt)).scalars())
