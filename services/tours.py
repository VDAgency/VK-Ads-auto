"""Отметка «подсказки этого экрана уже показаны» у оператора и клиента (spec §13)."""

from __future__ import annotations

import re

from db.models import Client, Operator
from sqlalchemy.ext.asyncio import AsyncSession

_KEY = re.compile(r"[a-z0-9_-]{1,40}")
_MAX_TOURS = 50


class InvalidTourKeyError(Exception):
    """Такого набора подсказок быть не может."""


async def mark_tour_seen(session: AsyncSession, user: Client | Operator, key: str) -> list[str]:
    """Запомнить просмотр. Повторный вызов ничего не меняет."""
    if not _KEY.fullmatch(key):
        raise InvalidTourKeyError(key[:40])
    if key not in user.tours_seen:
        if len(user.tours_seen) >= _MAX_TOURS:
            raise InvalidTourKeyError(key)
        # Новый список: изменение внутри JSON SQLAlchemy не заметит.
        user.tours_seen = [*user.tours_seen, key]
        await session.flush()
    return user.tours_seen
