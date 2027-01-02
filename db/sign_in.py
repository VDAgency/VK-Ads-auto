"""Выборки для входа: оператор по почте и ссылке восстановления, клиент по Telegram."""

from __future__ import annotations

from datetime import datetime
from typing import cast

from sqlalchemy import CursorResult, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from db.models import Client, Operator


async def find_operator_by_email(
    session: AsyncSession, account_id: int, email: str
) -> Operator | None:
    """Оператор тенанта по почте в нижнем регистре (так она и хранится)."""
    stmt = select(Operator).where(Operator.account_id == account_id, Operator.email == email)
    return (await session.execute(stmt)).scalar_one_or_none()


async def lock_operator(
    session: AsyncSession, account_id: int, telegram_id: int
) -> Operator | None:
    """Оператор с блокировкой строки; данные перечитываются."""
    stmt = (
        select(Operator)
        .where(Operator.account_id == account_id, Operator.telegram_id == telegram_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def claim_password_reset(
    session: AsyncSession,
    account_id: int,
    operator_id: int,
    *,
    email: str,
    token_hash: str,
    expires_at: datetime,
    not_after: datetime,
) -> bool:
    """Записать новую ссылку. False: прошлая выдана недавно или почта уже другая.

    Одним UPDATE: два одновременных запроса не должны отправить два письма.
    `not_after` сравнивается со сроком прошлой ссылки, отдельного времени отправки нет.
    """
    stmt = (
        update(Operator)
        .where(
            Operator.account_id == account_id,
            Operator.id == operator_id,
            Operator.email == email,
            or_(
                Operator.password_reset_expires_at.is_(None),
                Operator.password_reset_expires_at <= not_after,
            ),
        )
        .values(password_reset_hash=token_hash, password_reset_expires_at=expires_at)
        .execution_options(synchronize_session=False)
    )
    result = cast(CursorResult[tuple[int, ...]], await session.execute(stmt))
    return bool(result.rowcount)


async def lock_operator_by_reset_hash(
    session: AsyncSession, account_id: int, token_hash: str, now: datetime
) -> Operator | None:
    """Оператор по действующей ссылке, строка заблокирована: ссылка одноразовая."""
    stmt = (
        select(Operator)
        .where(
            Operator.account_id == account_id,
            Operator.password_reset_hash == token_hash,
            Operator.password_reset_expires_at > now,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def find_client_by_telegram_user(
    session: AsyncSession, account_id: int, telegram_user_id: int
) -> Client | None:
    stmt = select(Client).where(
        Client.account_id == account_id, Client.telegram_user_id == telegram_user_id
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def lock_client_by_link_hash(
    session: AsyncSession, account_id: int, code_hash: str, now: datetime
) -> Client | None:
    """Клиент по действующему коду подключения Telegram, строка заблокирована."""
    stmt = (
        select(Client)
        .where(
            Client.account_id == account_id,
            Client.telegram_link_hash == code_hash,
            Client.telegram_link_expires_at > now,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalar_one_or_none()
