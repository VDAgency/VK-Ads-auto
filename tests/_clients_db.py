"""База для тестов клиентов: SQLite с включёнными внешними ключами, как в PostgreSQL."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any, TypeVar

from config.settings import get_settings
from core.app import create_app
from db.base import Base
from db.models import Account
from db.session import get_session
from httpx import ASGITransport, AsyncClient
from services.admin_auth import generate_admin_session
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

T = TypeVar("T")


def letter_token(body: str) -> str:
    """Токен входа из текста письма; пусто — ссылки в письме нет."""
    return body.partition("?token=")[2].split("\n")[0]


Maker = async_sessionmaker[AsyncSession]


@asynccontextmanager
async def database() -> AsyncIterator[Maker]:
    """Два тенанта: 1 — рабочий, 2 — чужой."""
    engine = create_async_engine(
        "sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _foreign_keys(connection: Any, _record: Any) -> None:
        connection.execute("PRAGMA foreign_keys=ON")

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as session:
        session.add_all([Account(id=1, name="main"), Account(id=2, name="other")])
        await session.commit()
    try:
        yield maker
    finally:
        await engine.dispose()


async def with_api(
    scenario: Callable[[AsyncClient, Maker], Awaitable[T]], *, admin: bool = False
) -> T:
    async with database() as maker:

        async def _override() -> Any:
            async with maker() as session:
                yield session

        app = create_app()
        app.dependency_overrides[get_session] = _override
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
            if admin:
                secret = get_settings().secret_key.get_secret_value()
                http.cookies.set("admin_session", generate_admin_session(555, secret))
            return await scenario(http, maker)
