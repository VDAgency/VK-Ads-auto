"""Скидка за приведённого клиента (AC27): клиент видит, оператор отмечает."""

from __future__ import annotations

import asyncio

import pytest
from config.settings import get_settings
from db.models import Client, Discount
from httpx import AsyncClient
from services.session_token import generate_session

from tests._clients_db import Maker, with_api


async def _seed(maker: Maker) -> None:
    async with maker() as session:
        session.add_all(
            [
                Client(id=1, account_id=1, full_name="Первый"),
                Client(id=2, account_id=1, full_name="Второй"),
                Client(id=3, account_id=2, full_name="Чужой"),
            ]
        )
        await session.flush()
        for number, (account_id, client_id) in enumerate([(1, 1), (1, 2), (2, 3)], start=1):
            session.add(
                Discount(
                    id=number,
                    account_id=account_id,
                    client_id=client_id,
                    percent=10,
                    month="2026-08",
                )
            )
        await session.commit()


@pytest.mark.parametrize("base", ["/api/v1/admin", "/api/v1"])
def test_operator_marks_and_client_sees(base: str) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _seed(maker)
        secret = get_settings().secret_key.get_secret_value()
        http.cookies.set("cabinet_session", generate_session(1, secret))

        async def seen() -> list[dict[str, object]]:
            return list((await http.get("/api/v1/cabinet/discounts")).json()["items"])

        [waiting] = await seen()
        assert waiting == {
            "id": 1,
            "percent": 10,
            "month": "2026-08",
            "status": "pending",
            "status_title": "ждёт",
            "applied_at": None,
        }

        first = await http.post(f"{base}/discounts/1/apply")
        again = await http.post(f"{base}/discounts/1/apply")
        assert first.status_code == again.status_code == 200
        assert first.json()["status_title"] == "применена" and first.json()["applied_at"]
        assert again.json()["applied_at"][:19] == first.json()["applied_at"][:19]
        assert (await seen())[0]["status"] == "applied"
        listed = await http.get(f"{base}/clients/1/discounts")
        assert listed.json()["items"] == await seen()

        for _ in range(2):
            assert (await http.post(f"{base}/discounts/1/unapply")).json() == waiting
        assert await seen() == [waiting]

    asyncio.run(with_api(scenario, admin=True))


@pytest.mark.parametrize("base", ["/api/v1/admin", "/api/v1"])
def test_foreign_tenant_is_not_found(base: str) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _seed(maker)
        for action in ("apply", "unapply"):
            for discount_id in (3, 99):
                response = await http.post(f"{base}/discounts/{discount_id}/{action}")
                assert (response.status_code, response.json()["detail"]) == (
                    404,
                    "discount_not_found",
                )
        response = await http.get(f"{base}/clients/3/discounts")
        assert (response.status_code, response.json()["detail"]) == (404, "client_not_found")
        async with maker() as session:
            foreign = await session.get(Discount, 3)
            assert foreign is not None and foreign.status == "pending"

    asyncio.run(with_api(scenario, admin=True))


def test_marking_requires_the_operator() -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _seed(maker)
        secret = get_settings().secret_key.get_secret_value()
        http.cookies.set("cabinet_session", generate_session(1, secret))
        assert (await http.post("/api/v1/admin/discounts/1/apply")).status_code == 401

    asyncio.run(with_api(scenario))
