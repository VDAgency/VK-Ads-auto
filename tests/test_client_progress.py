"""Ход работы клиента и его анкеты (spec 2027-01-02 §11.2, У9)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from config.settings import get_settings
from db.models import AdAccount, Brief, Campaign, Client, KeyRequest
from httpx import AsyncClient
from services.session_token import generate_session
from sqlalchemy import select

from tests._clients_db import Maker, with_api
from tests.test_materials import BRIEF


def _login(http: AsyncClient, client_id: int = 1) -> None:
    secret = get_settings().secret_key.get_secret_value()
    http.cookies.set("cabinet_session", generate_session(client_id, secret))


def _campaign(status: str, *, brief_id: int = 1, external_id: str | None = "10") -> Campaign:
    return Campaign(
        account_id=1,
        brief_id=brief_id,
        client_id=1,
        status=status,
        objective="subscribers",
        external_id=external_id,
    )


def _ad_account(health: str = "healthy") -> AdAccount:
    return AdAccount(
        account_id=1, client_id=1, title="Кабинет", external_id="1", status="active", health=health
    )


def _request(status: str) -> KeyRequest:
    return KeyRequest(
        account_id=1,
        client_id=1,
        brief_id=1,
        status=status,
        channel="vk_personal",
        last_error="kotbot timeout",
        message_text="ключи",
        random_id=1,
    )


def _brief(brief_id: int = 1) -> Brief:
    return Brief(id=brief_id, account_id=1, client_id=1, variant="individual", payload=BRIEF)


def _progress(*rows: Any, method: str | None = "kotbot", briefs: int = 1) -> dict[str, Any]:
    async def scenario(http: AsyncClient, maker: Maker) -> dict[str, Any]:
        async with maker() as session:
            session.add(Client(id=1, account_id=1, full_name="Анна", connection_method=method))
            await session.flush()
            session.add_all([_brief(n) for n in range(1, briefs + 1)])
            await session.flush()
            session.add_all(rows)
            await session.commit()
        _login(http)
        own = (await http.get("/api/v1/cabinet/progress")).json()
        # Оператор видит ровно то же.
        for prefix in ("/api/v1", "/api/v1/admin"):
            assert (await http.get(f"{prefix}/clients/1/progress")).json() == own
        return dict(own)

    return asyncio.run(with_api(scenario, admin=True))


@pytest.mark.parametrize(
    ("rows", "stage"),
    [
        ([], "received"),
        ([_request("creating")], "connecting"),
        ([_request("create_failed")], "connecting"),
        ([_request("sent")], "connecting"),
        ([_ad_account("unauthorized")], "connecting"),
        ([_ad_account()], "preparing"),
        ([_ad_account(), _campaign("prepared")], "preparing"),
        # Сначала кампания, потом подключение: доступ сломан, а реклама идёт.
        ([_ad_account("unauthorized"), _campaign("launched")], "running"),
        ([_campaign("launched"), _campaign("stopped")], "running"),
        ([_campaign("moderation"), _campaign("stopped")], "preparing"),
        ([_campaign("stopped")], "stopped"),
        ([_campaign("stopped"), _campaign("prepared")], "preparing"),
        # Неудачные и неподтверждённые кампании клиенту не показываем.
        ([_campaign("failed")], "received"),
        ([_ad_account(), _campaign("launched", external_id="uncertain-abc")], "preparing"),
    ],
)
def test_stage(rows: list[Any], stage: str) -> None:
    from sqlalchemy.orm import make_transient

    for row in rows:  # параметры общие на процесс: сбрасываем привязку к прошлой базе
        make_transient(row)
        row.id = None
    data = _progress(*rows)
    assert data["stage"] == stage
    assert data["next_step"]
    keys = [step["key"] for step in data["steps"]]
    assert keys == ["received", "connecting", "preparing", "running", "stopped"]
    current = keys.index(stage)
    assert [step["status"] for step in data["steps"]] == (
        ["done"] * current + ["current"] + ["pending"] * (4 - current)
    )
    assert data["steps"][current]["title"] == data["stage_title"]
    text = str(data).lower()
    for internal in ("kotbot", "uncertain", "timeout", "запрос", "vk"):
        assert internal not in text


def test_new_brief_after_stopped_campaign_starts_over() -> None:
    assert _progress(_campaign("stopped"), briefs=2)["stage"] == "received"


def test_client_is_told_what_to_do() -> None:
    assert _progress(briefs=0)["stage_title"] == "Ждём вашу анкету"
    keys = _progress(method="client_keys")
    assert keys["stage"] == "connecting" and "ключи" in keys["next_step"]
    review = _progress(_request("review"), method="client_keys")
    assert review["stage"] == "connecting" and "Добавьте" not in review["next_step"]


def test_progress_of_unknown_client_is_404() -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        async with maker() as session:
            session.add(Client(id=5, account_id=2, full_name="Чужой"))
            await session.commit()
        for client_id in (5, 99):
            response = await http.get(f"/api/v1/clients/{client_id}/progress")
            assert response.status_code == 404

    asyncio.run(with_api(scenario))


def test_client_reads_and_adds_own_briefs() -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        async with maker() as session:
            session.add_all(
                [
                    Client(id=1, account_id=1, full_name="Анна", email="a@example.com"),
                    Client(id=2, account_id=1, full_name="Борис", email="b@example.com"),
                ]
            )
            await session.flush()
            session.add(_brief(1))
            await session.commit()
        _login(http, 2)
        assert (await http.get("/api/v1/cabinet/briefs")).json() == {"items": []}
        _login(http, 1)
        (item,) = (await http.get("/api/v1/cabinet/briefs")).json()["items"]
        assert (item["id"], item["variant"], item["status"]) == (1, "individual", "received")
        assert {"label": "География", "value": "Самара"} in item["answers"]
        # Пустые ответы не показываем.
        assert all(answer["value"] for answer in item["answers"])

        # Почта другого клиента в анкете не меняет её владельца.
        body = {"variant": "individual", "payload": {**BRIEF, "email": "b@example.com"}}
        created = await http.post("/api/v1/cabinet/briefs", json=body)
        assert created.status_code == 201, created.text
        assert created.json() == {
            "brief_id": 2,
            "client_id": 1,
            "status": "received",
            "cabinet_url": None,
            "upload_token": None,
        }
        empty = await http.post(
            "/api/v1/cabinet/briefs", json={"variant": "individual", "payload": {}}
        )
        assert empty.status_code == 422 and empty.json()["detail"]["missing"]
        async with maker() as session:
            owners = (await session.execute(select(Brief.client_id))).scalars().all()
        assert owners == [1, 1]

    asyncio.run(with_api(scenario))
