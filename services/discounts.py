"""Скидка за приведённого клиента: показать и отметить применённой (spec §10, D025).

Начисляет её `services.referral.register_referral`. Коммит на вызывающем.
"""

from __future__ import annotations

from datetime import UTC, datetime

from db.models import Discount
from db.repositories import get_client, list_client_discounts, lock_discount
from sqlalchemy.ext.asyncio import AsyncSession

PENDING = "pending"
APPLIED = "applied"
STATUS_TITLES = {PENDING: "ждёт", APPLIED: "применена"}


async def list_discounts(
    session: AsyncSession, account_id: int, client_id: int
) -> list[Discount] | None:
    """Скидки клиента, новые сверху. `None` — такого клиента нет."""
    if await get_client(session, account_id, client_id) is None:
        return None
    return await list_client_discounts(session, account_id, client_id)


async def set_discount_applied(
    session: AsyncSession, account_id: int, discount_id: int, applied: bool
) -> Discount | None:
    """Отметить скидку применённой или снять отметку. `None` — такой скидки нет.

    Повтор ничего не меняет: дата первой отметки остаётся.
    """
    discount = await lock_discount(session, account_id, discount_id)
    if discount is None:
        return None
    status = APPLIED if applied else PENDING
    if discount.status != status:
        discount.status = status
        discount.applied_at = datetime.now(UTC) if applied else None
        await session.flush()
    return discount
