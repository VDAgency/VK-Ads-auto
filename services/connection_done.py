"""Рекламный кабинет клиента подключён: сообщить оператору.

Минимальная заготовка: полную версию с той же сигнатурой приносит ЕК-2.
"""

from __future__ import annotations

from db.repositories import get_client
from sqlalchemy.ext.asyncio import AsyncSession

from services.notifier import notify_operator


async def on_connected(session: AsyncSession, account_id: int, client_id: int) -> None:
    client = await get_client(session, account_id, client_id)
    name = (client.full_name if client is not None else None) or "без имени"
    await notify_operator(
        f"🔑 Рекламный кабинет клиента «{name}» подключён. Кампанию можно проверить и запустить."
    )
