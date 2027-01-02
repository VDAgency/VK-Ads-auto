"""Клиенты: создание, архив, объединение, удаление (AC01, AC03, AC04, AC05)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from db import clients as clients_db
from db.base import Base
from db.models import (
    AdAccount,
    Brief,
    BriefInvite,
    Cabinet,
    Campaign,
    Client,
    ClientBankDetails,
    ClientMaterial,
    ClientNotification,
    Creative,
    Discount,
    KeyRequest,
    Operator,
    Referral,
    Stat,
)
from services import clients as service
from services.client_errors import ClientError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from tests._clients_db import database


async def _seed_full(session: AsyncSession, client_id: int, folder: Path, **fields: Any) -> None:
    """Клиент со строкой в каждой таблице, где он может встретиться. id строк = id клиента."""
    i = client_id
    session.add(Client(id=i, account_id=1, **fields))
    await session.flush()
    if await session.get(Operator, 1) is None:
        session.add(Operator(id=1, account_id=1, telegram_id=555))
        await session.flush()
    session.add(
        BriefInvite(
            id=i,
            account_id=1,
            token=f"t{i}",
            variant="individual",
            contact_type="phone",
            contact_value=f"+7999000000{i}",
            channel="manual",
            status="received",
            operator_id=1,
            client_id=i,
        )
    )
    session.add(
        AdAccount(
            id=i,
            account_id=1,
            title=f"cab{i}",
            external_id=f"10{i}",
            token_encrypted="enc",
            refresh_encrypted="enc",
            oauth_client_secret_encrypted="enc",
            client_id=i,
            health="healthy",
        )
    )
    session.add(
        Cabinet(id=i, account_id=1, client_id=i, channel="vk_api", ad_object_url="https://vk.ru/x")
    )
    await session.flush()
    session.add(Brief(id=i, account_id=1, client_id=i, variant="individual", invite_id=i))
    await session.flush()
    files = [folder / f"material{i}.jpg", folder / f"creative{i}.jpg"]
    for file in files:
        file.write_bytes(b"x")
    session.add(
        ClientMaterial(
            id=i,
            account_id=1,
            client_id=i,
            brief_id=i,
            media_type="photo",
            file_path=str(files[0]),
            original_name="a.jpg",
            size_bytes=1,
        )
    )
    await session.flush()
    session.add_all(
        [
            Creative(
                id=i,
                account_id=1,
                brief_id=i,
                media_type="photo",
                file_path=str(files[1]),
                material_id=i,
            ),
            Campaign(
                id=i,
                account_id=1,
                brief_id=i,
                client_id=i,
                cabinet_id=i,
                ad_account_id=i,
                status="stopped",
                objective="x",
                external_id=f"ext{i}",
            ),
            Stat(id=i, account_id=1, campaign_id=f"ext{i}"),
            KeyRequest(
                id=i,
                account_id=1,
                client_id=i,
                brief_id=i,
                cabinet_ref="5",
                status="sent",
                message_text="t",
                random_id=i,
                ad_account_id=i,
            ),
            # Своя дата: скидка не за реферала из `_two_clients`.
            Discount(
                id=i,
                account_id=1,
                client_id=i,
                percent=10,
                month="2027-01",
                created_at=datetime(2026, 1, 1, tzinfo=UTC),
            ),
            ClientNotification(
                id=i,
                account_id=1,
                client_id=i,
                kind="brief_received",
                entity_id=i,
                channel="email",
                status="sent",
            ),
            ClientNotification(
                id=i + 100,
                account_id=1,
                client_id=i,
                kind="keys_needed",
                entity_id=1,
                channel="email",
                status="sent",
            ),
            ClientBankDetails(
                id=i,
                account_id=1,
                client_id=i,
                payer_name=f"payer{i}",
                bank_name="b",
                bik="0",
                settlement_account="0",
                correspondent_account="0",
            ),
        ]
    )
    await session.flush()


def _client_columns() -> list[Any]:
    """Все колонки базы, ссылающиеся на клиента: новая таблица попадёт в проверку сама."""
    return [
        column
        for table in Base.metadata.tables.values()
        for column in table.columns
        if any(key.target_fullname == "client.id" for key in column.foreign_keys)
    ]


async def _references(session: AsyncSession, client_id: int) -> dict[str, int]:
    return {
        f"{column.table.name}.{column.name}": (
            await session.execute(
                select(func.count()).select_from(column.table).where(column == client_id)
            )
        ).scalar_one()
        for column in _client_columns()
    }


async def _dump(session: AsyncSession) -> dict[str, list[Any]]:
    return {
        name: [tuple(row) for row in await session.execute(select(table))]
        for name, table in Base.metadata.tables.items()
    }


async def _two_clients(session: AsyncSession, folder: Path) -> None:
    await _seed_full(session, 1, folder, full_name="Основной", email="one@example.com")
    await _seed_full(
        session,
        2,
        folder,
        full_name="Дубль",
        email="two@example.com",
        phone="+79990000002",
        password_hash="secret",
        telegram_user_id=77,
        tax_id="7707000000",
        connection_attempt=4,
    )
    duplicate = await session.get(Client, 2)
    assert duplicate is not None
    duplicate.possible_duplicate_of_id = 1
    session.add(Client(id=3, account_id=1, full_name="Третий", possible_duplicate_of_id=2))
    session.add_all(
        [
            Referral(id=1, account_id=1, referrer_client_id=1, referred_client_id=2),
            Referral(id=2, account_id=1, referrer_client_id=2, referred_client_id=3),
            Referral(id=3, account_id=1, referrer_client_id=3, referred_client_id=2),
        ]
    )
    await session.commit()


@pytest.mark.parametrize(
    ("contact", "field", "stored"),
    [
        (" New@Example.com", "email", "new@example.com"),
        ("8 (999) 000-00-09", "phone", "+79990000009"),
        ("t.me/some_user", "telegram", "@some_user"),
    ],
)
def test_create_with_one_contact(contact: str, field: str, stored: str) -> None:
    async def scenario() -> None:
        async with database() as maker, maker() as session:
            client = await service.create_by_operator(
                session, 1, full_name=" Иван ", contact=contact
            )
            assert client.full_name == "Иван"
            assert getattr(client, field) == stored
            assert client.possible_duplicate_of_id is None

    asyncio.run(scenario())


def test_create_rejects_taken_email_and_marks_same_phone() -> None:
    async def scenario() -> None:
        async with database() as maker, maker() as session:
            session.add_all(
                [
                    Client(id=1, account_id=1, email="a@example.com", phone="+79990000001"),
                    Client(id=2, account_id=2, email="b@example.com", phone="+79990000002"),
                ]
            )
            await session.commit()
            with pytest.raises(ClientError) as taken:
                await service.create_by_operator(session, 1, full_name="X", contact="A@example.com")
            assert (taken.value.code, taken.value.client_id) == ("client_exists", 1)
            same = await service.create_by_operator(
                session, 1, full_name="X", contact="89990000001"
            )
            assert same.possible_duplicate_of_id == 1
            # Клиент другого тенанта не мешает и не виден.
            free = await service.create_by_operator(
                session, 1, full_name="Y", contact="b@example.com"
            )
            assert free.possible_duplicate_of_id is None
            for name, contact, code in (
                ("", "c@example.com", "name_required"),
                ("X", "???", "invalid_contact"),
            ):
                with pytest.raises(ClientError, match=code):
                    await service.create_by_operator(session, 1, full_name=name, contact=contact)

    asyncio.run(scenario())


def test_update_validates_and_changes_only_given_fields() -> None:
    async def scenario() -> None:
        async with database() as maker, maker() as session:
            session.add_all(
                [
                    Client(
                        id=1,
                        account_id=1,
                        full_name="A",
                        email="a@example.com",
                        phone="+79990000001",
                    ),
                    Client(id=2, account_id=1, email="b@example.com"),
                ]
            )
            await session.commit()
            client = await service.update_client(session, 1, 1, {"tax_id": "7707 000000"})
            assert (client.tax_id, client.email) == ("7707000000", "a@example.com")
            assert client.sessions_valid_from is None
            client = await service.update_client(session, 1, 1, {"email": "New@example.com"})
            assert client.email == "new@example.com"
            assert client.sessions_valid_from is not None  # старые ссылки погашены
            await session.commit()
            for changes, code in (
                ({"email": "B@example.com"}, "client_exists"),
                ({"tax_id": "123"}, "invalid_tax_id"),
                ({"phone": "abc"}, "invalid_contact"),
                ({"full_name": " "}, "name_required"),
                ({"email": None, "phone": None}, "contact_required"),
            ):
                with pytest.raises(ClientError, match=code):
                    await service.update_client(session, 1, 1, dict(changes))
                await session.rollback()
            with pytest.raises(ClientError, match="client_not_found"):
                await service.update_client(session, 2, 1, {"full_name": "X"})

    asyncio.run(scenario())


def test_list_search_filters_and_pages() -> None:
    async def scenario() -> None:
        async with database() as maker, maker() as session:
            for i in range(1, 6):
                session.add(
                    Client(
                        id=i,
                        account_id=1,
                        full_name=f"Client {i}",
                        phone=f"+7999000000{i}",
                        email=f"c{i}_x@example.com",
                    )
                )
            session.add(Client(id=9, account_id=2, full_name="Client 9"))
            await session.flush()
            session.add(Client(id=6, account_id=1, full_name="Dup", possible_duplicate_of_id=1))
            await session.commit()
            await service.archive_client(session, 1, 5)

            async def ids(**kwargs: Any) -> list[int]:
                page = await service.list_clients(session, 1, **kwargs)
                return [item.client.id for item in page.items]

            assert await ids() == [6, 4, 3, 2, 1]
            assert await ids(page=2, per_page=2) == [3, 2]
            assert (await service.list_clients(session, 1, per_page=2)).total == 5
            assert await ids(status="archived") == [5]
            assert await ids(status="duplicates") == [6]
            assert await ids(query="client 3") == [3]
            assert await ids(query="8 (999) 000-00-02") == [2]
            assert await ids(query="C4_X@") == [4]
            assert await ids(query="%") == []

    asyncio.run(scenario())


def test_merge_moves_everything_and_deletes_duplicate(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with database() as maker, maker() as session:
            await _two_clients(session, tmp_path)
            target = await service.merge_clients(session, 1, 1, 2)
            await session.commit()

            assert await session.get(Client, 2) is None
            assert set((await _references(session, 2)).values()) == {0}
            counts = await _references(session, 1)
            for table in ("brief", "campaign", "cabinet", "ad_account", "key_request", "discount"):
                assert counts[f"{table}.client_id"] == 2, table
            assert counts["brief_invite.client_id"] == counts["client_material.client_id"] == 2
            # Своё «анкета получена» у каждого, а повтор «нужны ключи» отброшен.
            assert counts["client_notification.client_id"] == 3
            assert counts["client_bank_details.client_id"] == 1
            bank = (await session.execute(select(ClientBankDetails))).scalar_one()
            assert bank.payer_name == "payer1"
            pairs = {
                (r.referrer_client_id, r.referred_client_id)
                for r in (await session.execute(select(Referral))).scalars()
            }
            assert pairs == {(1, 3), (3, 1)}  # реферал «сам на себя» удалён
            third = await session.get(Client, 3, populate_existing=True)
            assert third is not None and third.possible_duplicate_of_id == 1

            assert (target.full_name, target.email) == ("Основной", "one@example.com")
            assert (target.phone, target.tax_id) == ("+79990000002", "7707000000")
            assert target.password_hash is None and target.telegram_user_id is None
            assert target.possible_duplicate_of_id is None
            assert target.connection_attempt == 4

    asyncio.run(scenario())


def test_merge_takes_email_only_on_request_and_unconfirmed(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with database() as maker, maker() as session:
            await _two_clients(session, tmp_path)
            target = await service.merge_clients(session, 1, 1, 2, take_email=True)
            await session.commit()
            assert target.email == "two@example.com"
            assert target.email_confirmed_at is None

    asyncio.run(scenario())


def test_merge_guards(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with database() as maker, maker() as session:
            await _two_clients(session, tmp_path)
            session.add(Client(id=50, account_id=2, full_name="Чужой"))
            await session.commit()
            for target, source, code in (
                (1, 1, "same_client"),
                (1, 50, "client_not_found"),
                (1, 404, "client_not_found"),
            ):
                with pytest.raises(ClientError, match=code):
                    await service.merge_clients(session, 1, target, source)

    asyncio.run(scenario())


@pytest.mark.parametrize("operation", ["merge", "delete"])
def test_failure_in_the_middle_changes_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, operation: str
) -> None:
    async def boom(*_args: Any) -> None:
        raise RuntimeError("database went away")

    async def scenario() -> None:
        async with database() as maker:
            async with maker() as session:
                await _two_clients(session, tmp_path)
                if operation == "delete":
                    await service.archive_client(session, 1, 2)
                    await session.commit()
                before = await _dump(session)
            # Последний шаг обеих операций: к этому моменту остальное уже изменено.
            monkeypatch.setattr(clients_db, "_delete_client_row", boom)
            async with maker() as session:
                with pytest.raises(RuntimeError):
                    if operation == "merge":
                        await service.merge_clients(session, 1, 1, 2)
                    else:
                        await service.delete_client(session, 1, 2)
            async with maker() as session:
                assert await _dump(session) == before
            assert (tmp_path / "material2.jpg").exists()

    asyncio.run(scenario())


@pytest.mark.parametrize("status", ["launched", "moderation"])
def test_archive_refused_while_campaign_runs(tmp_path: Path, status: str) -> None:
    async def scenario() -> None:
        async with database() as maker, maker() as session:
            await _seed_full(session, 1, tmp_path, full_name="A", email="a@example.com")
            campaign = await session.get(Campaign, 1)
            assert campaign is not None
            campaign.status = status
            campaign.client_id = None  # старая строка: клиент виден только через анкету
            await session.commit()
            with pytest.raises(ClientError, match="campaign_running"):
                await service.archive_client(session, 1, 1)
            await session.rollback()
            account = await session.get(AdAccount, 1)
            assert account is not None and account.token_encrypted == "enc"

    asyncio.run(scenario())


def test_archive_wipes_keys_and_restore_returns_client(tmp_path: Path) -> None:
    async def scenario() -> None:
        async with database() as maker, maker() as session:
            await _seed_full(session, 1, tmp_path, full_name="A", email="a@example.com")
            session.add(
                AdAccount(
                    id=9, account_id=1, title="общий", external_id="999", token_encrypted="enc"
                )
            )
            await session.commit()
            client = await service.archive_client(session, 1, 1)
            await session.commit()
            account = await session.get(AdAccount, 1)
            assert account is not None and account.status == "archived"
            assert account.token_encrypted is None and account.refresh_encrypted is None
            assert account.oauth_client_secret_encrypted is None
            shared = await session.get(AdAccount, 9)
            assert shared is not None and shared.token_encrypted == "enc"
            request = await session.get(KeyRequest, 1)
            assert request is not None and request.status == "cancelled"
            assert client.archived_at is not None and client.sessions_valid_from is not None

            await service.restore_client(session, 1, 1)
            assert client.archived_at is None

    asyncio.run(scenario())


def test_delete_leaves_no_rows_and_no_files(tmp_path: Path) -> None:
    # Копии под размеры VK, которые оставляет запуск рекламы.
    (tmp_path / "_vk").mkdir()
    for name in ("creative1_256x256.png", "creative2_256x256.png", "material2_1x1.mp4"):
        (tmp_path / "_vk" / name).write_bytes(b"copy")

    async def scenario() -> None:
        async with database() as maker, maker() as session:
            await _two_clients(session, tmp_path)
            # Приглашение без привязки, но на телефон клиента: тоже его данные.
            session.add(
                BriefInvite(
                    id=60,
                    account_id=1,
                    token="loose",
                    variant="individual",
                    contact_type="phone",
                    contact_value="+79990000002",
                    channel="manual",
                    operator_id=1,
                )
            )
            # Кабинет раньше был общим, им запускали рекламу другого клиента.
            campaign = await session.get(Campaign, 1)
            assert campaign is not None
            campaign.ad_account_id = 2
            await session.commit()
            filled = await _references(session, 2)
            assert all(count for name, count in filled.items()), filled

            with pytest.raises(ClientError, match="client_not_archived"):
                await service.delete_client(session, 1, 2)
            await service.archive_client(session, 1, 2)
            await session.commit()
            with pytest.raises(ClientError, match="confirmation_mismatch"):
                await service.delete_client(session, 1, 2, confirm_name="Другой")
            await service.delete_client(session, 1, 2, confirm_name=" дубль ")

            assert set((await session.execute(select(Client.id))).scalars()) == {1, 3}
            assert set((await _references(session, 2)).values()) == {0}
            for model in (Brief, BriefInvite, Creative, ClientMaterial, Campaign, Stat):
                ids = (await session.execute(select(model.id))).scalars().all()
                assert list(ids) == [1], model.__tablename__
            kept = await session.get(AdAccount, 2, populate_existing=True)
            assert kept is not None and (kept.title, kept.client_id) == ("102", None)

    asyncio.run(scenario())
    left = sorted(path.name for path in tmp_path.rglob("*") if path.is_file())
    assert left == ["creative1.jpg", "creative1_256x256.png", "material1.jpg"]
