"""Отправка уведомлений клиенту после ответа API (`services/client_notify.py`)."""

from __future__ import annotations

from typing import Annotated

from db.session import get_session
from fastapi import BackgroundTasks, Depends
from services import client_notify
from sqlalchemy.ext.asyncio import AsyncSession

DEFAULT_ACCOUNT_ID = 1


async def deliver_client_notifications(
    background: BackgroundTasks, session: Annotated[AsyncSession, Depends(get_session)]
) -> None:
    """Почта и Telegram отвечают до 30 секунд, поэтому вызвавший действие их не ждёт."""
    background.add_task(_deliver, session)


async def _deliver(session: AsyncSession) -> None:
    if client_notify.has_recorded(session):
        # Транзакция запроса больше не нужна: не держим её, пока ждём сеть.
        await session.close()
        await client_notify.deliver(session, DEFAULT_ACCOUNT_ID)
