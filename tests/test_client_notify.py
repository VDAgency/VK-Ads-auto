"""Уведомления клиенту: один раз, Telegram важнее почты, сбой повторяется (AC22, У15)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from config.settings import get_settings
from db.models import AdAccount, Brief, Campaign, Client, ClientNotification
from httpx import AsyncClient
from services import client_notify
from services.account_settings import set_default_method
from services.brief_parser import BriefVariant
from services.briefs import intake_brief
from services.campaign_status import transition
from services.clients import archive_client, create_by_operator, get_card
from services.connections import change_method
from services.stats_sync import sync_campaign_stats
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tests._clients_db import Maker, database, letter_token, with_api
from tests.test_brief_intake import VALID_INDIVIDUAL

_TELEGRAM_ID = 777


class _Outbox:
    """Что ушло клиентам. `telegram_ok` и `email_ok` — отвечают ли каналы."""

    def __init__(self) -> None:
        self.telegram: list[tuple[int, str, dict[str, Any]]] = []
        self.letters: list[tuple[str, str, str]] = []
        self.telegram_ok = True
        self.email_ok = True

    async def send_telegram(
        self, _token: str, chat_id: int, text: str, markup: dict[str, Any]
    ) -> bool:
        await asyncio.sleep(0)
        self.telegram.append((chat_id, text, markup))
        return self.telegram_ok

    async def send_letter(self, email: str, subject: str, body: str) -> bool:
        await asyncio.sleep(0)
        self.letters.append((email, subject, body))
        return self.email_ok


@pytest.fixture
def outbox(monkeypatch: pytest.MonkeyPatch) -> _Outbox:
    box = _Outbox()
    monkeypatch.setattr(client_notify, "send_telegram_message", box.send_telegram)
    monkeypatch.setattr(client_notify, "send_letter", box.send_letter)
    return box


@pytest.fixture
def kotbot_on(monkeypatch: pytest.MonkeyPatch) -> None:
    """Способ «через kotbot» можно выбрать, только когда автомат включён."""
    monkeypatch.setattr(get_settings(), "kotbot_auto_enabled", True)


def _client(**extra: Any) -> Client:
    return Client(**{"id": 1, "account_id": 1, "email": "owner@example.com", **extra})


def _campaign(external_id: str | None = "9001", status: str = "prepared") -> Campaign:
    return Campaign(
        id=5,
        account_id=1,
        brief_id=3,
        client_id=1,
        status=status,
        objective="x",
        external_id=external_id,
    )


def _run(
    scenario: Callable[[AsyncSession, Maker], Awaitable[None]],
    client: Client,
    campaign: Campaign | None = None,
) -> None:
    async def main() -> None:
        async with database() as maker:
            async with maker() as session:
                session.add(client)
                await session.flush()
                session.add(
                    Brief(id=3, account_id=1, client_id=1, variant="individual", payload={})
                )
                await session.flush()
                if campaign is not None:
                    session.add(campaign)
                await session.commit()
            async with maker() as session:
                await scenario(session, maker)

    asyncio.run(main())


async def _rows(maker: Maker) -> list[ClientNotification]:
    async with maker() as session:
        stmt = select(ClientNotification).order_by(ClientNotification.id)
        return list((await session.execute(stmt)).scalars())


async def _move(session: AsyncSession, status: str) -> None:
    campaign = await session.get(Campaign, 5)
    assert campaign is not None
    await transition(session, campaign, status)
    await session.commit()


def test_last_message_always_matches_the_campaign(outbox: _Outbox) -> None:
    """Пропускаем только повтор того же вида подряд (У15)."""

    async def scenario(session: AsyncSession, maker: Maker) -> None:
        for status in ("launched", "stopped", "launched", "moderation", "launched", "stopped"):
            await _move(session, status)
            await client_notify.deliver(session, 1)
            await client_notify.deliver(session, 1, retry=True)
        rows = await _rows(maker)
        assert [(r.kind, r.entity_id, r.channel, r.status) for r in rows] == [
            ("campaign_started", 5, "telegram", "sent"),
            ("campaign_stopped", 5, "telegram", "sent"),
        ]

    _run(scenario, _client(telegram_user_id=_TELEGRAM_ID), _campaign())
    assert [text.partition(".")[0] for _, text, _ in outbox.telegram] == [
        "Реклама запущена",
        "Реклама остановлена",
        "Реклама снова запущена",
        "Реклама остановлена",
    ]
    assert {chat for chat, _, _ in outbox.telegram} == {_TELEGRAM_ID}
    button = outbox.telegram[0][2]["inline_keyboard"][0][0]
    assert button["url"].endswith("/cabinet.html")
    assert outbox.letters == []


def test_stop_and_start_before_the_delivery_are_silent(outbox: _Outbox) -> None:
    async def scenario(session: AsyncSession, maker: Maker) -> None:
        await _move(session, "launched")
        await client_notify.deliver(session, 1)
        await _move(session, "stopped")
        await _move(session, "launched")
        await client_notify.deliver(session, 1, retry=True)

    _run(scenario, _client(), _campaign())
    assert [subject for _, subject, _ in outbox.letters] == ["Реклама запущена"]


def test_moderation_is_not_a_start(outbox: _Outbox) -> None:
    async def scenario(session: AsyncSession, maker: Maker) -> None:
        await _move(session, "moderation")
        assert await _rows(maker) == []
        await _move(session, "launched")
        await client_notify.deliver(session, 1)
        assert [r.kind for r in await _rows(maker)] == ["campaign_started"]

    _run(scenario, _client(), _campaign())


@pytest.mark.parametrize("external_id", ["stub-campaign-1", "uncertain-abc", None])
def test_campaign_absent_in_vk_is_silent(outbox: _Outbox, external_id: str | None) -> None:
    async def scenario(session: AsyncSession, maker: Maker) -> None:
        await _move(session, "launched")
        await _move(session, "stopped")
        await client_notify.deliver(session, 1, retry=True)
        assert await _rows(maker) == []

    _run(scenario, _client(), _campaign(external_id))


def test_precautionary_launched_is_not_reported(outbox: _Outbox) -> None:
    async def scenario(session: AsyncSession, maker: Maker) -> None:
        campaign = await session.get(Campaign, 5)
        assert campaign is not None
        await transition(session, campaign, "launched", notify_client=False)
        await session.commit()
        await client_notify.deliver(session, 1, retry=True)
        assert await _rows(maker) == []

    _run(scenario, _client(), _campaign())


def test_rolled_back_action_notifies_nobody(outbox: _Outbox) -> None:
    async def scenario(session: AsyncSession, maker: Maker) -> None:
        campaign = await session.get(Campaign, 5)
        assert campaign is not None
        await transition(session, campaign, "launched")
        await session.rollback()
        await client_notify.deliver(session, 1, retry=True)
        assert await _rows(maker) == []

    _run(scenario, _client(), _campaign())
    assert outbox.letters == []


def test_telegram_failure_falls_back_to_email(outbox: _Outbox) -> None:
    outbox.telegram_ok = False

    async def scenario(session: AsyncSession, maker: Maker) -> None:
        await _move(session, "launched")
        await client_notify.deliver(session, 1)
        (row,) = await _rows(maker)
        assert (row.channel, row.status, row.last_error) == ("email", "sent", None)

    _run(scenario, _client(telegram_user_id=_TELEGRAM_ID), _campaign())
    assert len(outbox.telegram) == 1
    assert [(to, subject) for to, subject, _ in outbox.letters] == [
        ("owner@example.com", "Реклама запущена")
    ]


def test_both_channels_down_stop_after_three_attempts(outbox: _Outbox) -> None:
    outbox.telegram_ok = outbox.email_ok = False

    async def scenario(session: AsyncSession, maker: Maker) -> None:
        await _move(session, "launched")
        await client_notify.deliver(session, 1)
        # Без `retry` неудачное не повторяется: попытки не сгорают за минуту.
        await client_notify.deliver(session, 1)
        assert [r.attempts for r in await _rows(maker)] == [1]
        for _ in range(4):
            await sync_campaign_stats(session, 1, adapters={})
        (row,) = await _rows(maker)
        assert (row.attempts, row.status, row.last_error) == (3, "failed", "email_failed")

    _run(scenario, _client(telegram_user_id=_TELEGRAM_ID), _campaign())
    assert (len(outbox.telegram), len(outbox.letters)) == (3, 3)


def test_retry_delivers_after_recovery(outbox: _Outbox) -> None:
    outbox.email_ok = False

    async def scenario(session: AsyncSession, maker: Maker) -> None:
        await _move(session, "launched")
        await client_notify.deliver(session, 1)
        outbox.email_ok = True
        await sync_campaign_stats(session, 1, adapters={})
        await sync_campaign_stats(session, 1, adapters={})
        assert [(r.status, r.attempts) for r in await _rows(maker)] == [("sent", 2)]

    _run(scenario, _client(), _campaign())
    assert len(outbox.letters) == 2


def test_failed_recording_does_not_undo_the_status(
    outbox: _Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*_: Any) -> bool:
        raise RuntimeError("database is down")

    async def scenario(session: AsyncSession, maker: Maker) -> None:
        with monkeypatch.context() as patch:
            patch.setattr(client_notify, "add_campaign_notification", broken)
            await _move(session, "launched")
            await client_notify.deliver(session, 1)
        async with maker() as other:
            campaign = await other.get(Campaign, 5)
            assert campaign is not None and campaign.status == "launched"
        assert await _rows(maker) == []
        await client_notify.deliver(session, 1, retry=True)

    _run(scenario, _client(), _campaign())
    assert len(outbox.letters) == 1


@pytest.mark.parametrize("contact", [{"email": "late@example.com"}, {"telegram_user_id": 777}])
def test_client_without_contacts_gets_it_once_a_contact_appears(
    outbox: _Outbox, contact: dict[str, Any]
) -> None:
    async def scenario(session: AsyncSession, maker: Maker) -> None:
        await change_method(session, 1, 1, "client_keys")
        await _move(session, "launched")
        for _ in range(5):
            await client_notify.deliver(session, 1, retry=True)
        assert [(r.status, r.last_error, r.attempts) for r in await _rows(maker)] == [
            ("failed", "no_contact", 0),
            ("failed", "no_contact", 0),
        ]
        async with maker() as other:
            client = await other.get(Client, 1)
            assert client is not None
            for name, value in contact.items():
                setattr(client, name, value)
            await other.commit()
        await client_notify.deliver(session, 1, retry=True)
        assert [r.status for r in await _rows(maker)] == ["sent", "sent"]

    _run(scenario, _client(email=None, phone="+79990000001"), _campaign())
    assert len(outbox.letters) + len(outbox.telegram) == 2


def test_contactless_clients_do_not_block_the_queue(
    outbox: _Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(client_notify, "_BATCH", 1)

    async def scenario(session: AsyncSession, maker: Maker) -> None:
        session.add(Client(id=2, account_id=1, phone="+79990000002"))
        await session.flush()
        for client_id in (2, 1):
            await change_method(session, 1, client_id, "client_keys")
        await session.commit()
        for _ in range(2):
            await client_notify.deliver(session, 1, retry=True)

    _run(scenario, _client())
    assert [to for to, _, _ in outbox.letters] == ["owner@example.com"]


def test_exhausted_attempts_end_as_failed(outbox: _Outbox) -> None:
    async def scenario(session: AsyncSession, maker: Maker) -> None:
        past = int((datetime.now(UTC) - timedelta(minutes=1)).timestamp())
        session.add(
            ClientNotification(
                account_id=1,
                client_id=1,
                kind="brief_received",
                entity_id=3,
                channel="email",
                status="pending",
                attempts=3,
                last_error=f"until {past}",
            )
        )
        await session.commit()
        await client_notify.deliver(session, 1, retry=True)
        assert [r.status for r in await _rows(maker)] == ["failed"]

    _run(scenario, _client())
    assert outbox.letters == []


@pytest.mark.usefixtures("kotbot_on")
def test_card_shows_the_undelivered_message_that_still_matters(outbox: _Outbox) -> None:
    async def scenario(session: AsyncSession, maker: Maker) -> None:
        async def shown() -> tuple[str, str]:
            async with maker() as other:
                row = (await get_card(other, 1, 1)).last_notification
            assert row is not None
            return row.kind, row.status

        outbox.email_ok = False
        await change_method(session, 1, 1, "client_keys")
        await session.commit()
        await client_notify.deliver(session, 1)
        outbox.email_ok = True
        await _move(session, "launched")
        await client_notify.deliver(session, 1)
        assert await shown() == ("keys_needed", "failed")
        # Ключи больше не нужны: недоставленная просьба о них ничего не значит.
        await change_method(session, 1, 1, "kotbot")
        await session.commit()
        assert await shown() == ("campaign_started", "sent")

    _run(scenario, _client(), _campaign())


def test_later_brief_letter_covers_the_failed_one(outbox: _Outbox) -> None:
    async def scenario(session: AsyncSession, maker: Maker) -> None:
        for entity_id, status in ((3, "failed"), (4, "sent")):
            session.add(
                ClientNotification(
                    account_id=1,
                    client_id=1,
                    kind="brief_received",
                    entity_id=entity_id,
                    channel="email",
                    status=status,
                    attempts=3,
                )
            )
            await session.flush()
        await session.commit()
        row = (await get_card(session, 1, 1)).last_notification
        assert row is not None and row.status == "sent"

    _run(scenario, _client())


@pytest.mark.parametrize("default", ["kotbot", "client_keys"])
@pytest.mark.usefixtures("kotbot_on")
def test_keys_are_not_asked_after_the_method_changed(outbox: _Outbox, default: str) -> None:
    """Способ без своего выбора берётся из настроек, номер попытки при этом тот же."""

    async def scenario(session: AsyncSession, maker: Maker) -> None:
        await set_default_method(session, 1, "client_keys")
        client = await session.get(Client, 1)
        assert client is not None
        await client_notify.record_keys_needed(session, client)
        await set_default_method(session, 1, default)
        await session.commit()
        await client_notify.deliver(session, 1, retry=True)

    _run(scenario, _client())
    assert len(outbox.letters) == (default == "client_keys")


def test_hourly_sync_picks_up_intent_lost_in_a_crash(outbox: _Outbox) -> None:
    async def scenario(session: AsyncSession, maker: Maker) -> None:
        await _move(session, "launched")  # процесс умер сразу после коммита
        assert outbox.letters == []
        await sync_campaign_stats(session, 1, adapters={})
        assert [r.status for r in await _rows(maker)] == ["sent"]

    _run(scenario, _client(), _campaign())
    assert len(outbox.letters) == 1


def test_crash_while_sending_is_retried_only_after_the_lease(
    outbox: _Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def crash(*_: Any) -> bool:
        raise asyncio.CancelledError

    async def scenario(session: AsyncSession, maker: Maker) -> None:
        await _move(session, "launched")
        with monkeypatch.context() as patch:
            patch.setattr(client_notify, "send_letter", crash)
            with pytest.raises(asyncio.CancelledError):
                await client_notify.deliver(session, 1)
        await client_notify.deliver(session, 1, retry=True)
        assert outbox.letters == []  # отправка могла ещё идти
        async with maker() as other:
            row = (await other.execute(select(ClientNotification))).scalar_one()
            past = datetime.now(UTC) - timedelta(minutes=1)
            row.last_error = f"until {int(past.timestamp())}"
            await other.commit()
        await client_notify.deliver(session, 1, retry=True)
        assert [(r.status, r.attempts) for r in await _rows(maker)] == [("sent", 2)]

    _run(scenario, _client(), _campaign())
    assert len(outbox.letters) == 1


def test_outdated_event_is_dropped_and_can_happen_again(outbox: _Outbox) -> None:
    outbox.email_ok = False

    async def scenario(session: AsyncSession, maker: Maker) -> None:
        await _move(session, "launched")
        await client_notify.deliver(session, 1)
        await _move(session, "stopped")
        outbox.email_ok = True
        await client_notify.deliver(session, 1, retry=True)
        assert [r.kind for r in await _rows(maker)] == ["campaign_stopped"]
        await _move(session, "launched")
        await client_notify.deliver(session, 1)

    _run(scenario, _client(), _campaign())
    subjects = [subject for _, subject, _ in outbox.letters]
    assert subjects == ["Реклама запущена", "Реклама остановлена", "Реклама снова запущена"]


def test_archived_client_gets_nothing(outbox: _Outbox) -> None:
    async def scenario(session: AsyncSession, maker: Maker) -> None:
        await change_method(session, 1, 1, "client_keys")
        await session.commit()
        await archive_client(session, 1, 1)
        await session.commit()
        await client_notify.deliver(session, 1, retry=True)
        assert await _rows(maker) == []
        await _move(session, "launched")
        await client_notify.deliver(session, 1, retry=True)
        assert await _rows(maker) == []

    _run(scenario, _client(), _campaign())
    assert (outbox.letters, outbox.telegram) == ([], [])


@pytest.mark.usefixtures("kotbot_on")
def test_keys_needed_follows_the_connection_attempt(outbox: _Outbox) -> None:
    async def scenario(session: AsyncSession, maker: Maker) -> None:
        for method in ("client_keys", "client_keys", "kotbot", "client_keys"):
            await change_method(session, 1, 1, method)
            await session.commit()
            await client_notify.deliver(session, 1)
        rows = await _rows(maker)
        assert [(r.kind, r.entity_id) for r in rows] == [("keys_needed", 1), ("keys_needed", 3)]

    _run(scenario, _client())
    assert len(outbox.letters) == 2


def test_keys_are_not_asked_when_cabinet_works(outbox: _Outbox) -> None:
    async def scenario(session: AsyncSession, maker: Maker) -> None:
        session.add(AdAccount(account_id=1, client_id=1, external_id="1", title="К"))
        await session.commit()
        await change_method(session, 1, 1, "client_keys")
        await session.commit()
        assert await _rows(maker) == []

    _run(scenario, _client())


def test_keys_needed_for_a_client_created_with_this_method(outbox: _Outbox) -> None:
    async def scenario(session: AsyncSession, maker: Maker) -> None:
        created = await create_by_operator(
            session,
            1,
            full_name="Новый",
            contact="new@example.com",
            connection_method="client_keys",
        )
        await session.commit()
        (row,) = await _rows(maker)
        assert (row.client_id, row.kind, row.entity_id) == (created.id, "keys_needed", 1)

    _run(scenario, _client())


def test_other_tenant_is_not_touched(outbox: _Outbox) -> None:
    async def scenario(session: AsyncSession, maker: Maker) -> None:
        await _move(session, "launched")
        await client_notify.deliver(session, 2, retry=True)
        assert await _rows(maker) == []

    _run(scenario, _client(), _campaign())
    assert outbox.letters == []


# --- через API -----------------------------------------------------------------


async def _post(http: AsyncClient, email: str = "new@example.com") -> dict[str, Any]:
    payload = {**VALID_INDIVIDUAL, "email": email}
    response = await http.post("/api/v1/briefs", json={"variant": "individual", "payload": payload})
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


def test_new_client_confirms_email_by_the_brief_letter(outbox: _Outbox) -> None:
    """A012: письмо об анкете подтверждает почту, ссылка из ответа формы — нет."""

    async def scenario(http: AsyncClient, maker: Maker) -> None:
        body = await _post(http)
        ((to, subject, letter),) = outbox.letters
        assert (to, subject) == ("new@example.com", "Анкета получена")
        token = letter_token(letter)
        assert token and token not in body["cabinet_url"]
        view = await http.get("/api/v1/cabinet", params={"token": token})
        assert view.json()["email_confirmed"] is True

        card = (await http.get(f"/api/v1/clients/{body['client_id']}")).json()
        last = card["last_notification"]
        assert last.pop("created_at")
        assert last == {"kind": "brief_received", "channel": "email", "status": "sent"}

    asyncio.run(with_api(scenario))


def _linked() -> Client:
    return _client(
        email="new@example.com",
        email_confirmed_at=datetime.now(UTC),
        telegram_user_id=_TELEGRAM_ID,
    )


def test_promised_link_comes_by_letter_even_with_telegram(outbox: _Outbox) -> None:
    """Страница анкеты обещает ссылку на почту, сообщение в Telegram её не заменяет."""

    async def scenario(http: AsyncClient, maker: Maker) -> None:
        async with maker() as session:
            session.add(_linked())
            await session.commit()
        assert (await _post(http))["cabinet_url"] is None
        assert [(r.channel, r.status) for r in await _rows(maker)] == [("email", "sent")]

    asyncio.run(with_api(scenario))
    assert len(outbox.telegram) == 1
    ((to, _, letter),) = outbox.letters
    assert to == "new@example.com" and letter_token(letter)


def test_failed_promised_letter_is_retried_without_telegram(outbox: _Outbox) -> None:
    outbox.email_ok = False

    async def scenario(http: AsyncClient, maker: Maker) -> None:
        async with maker() as session:
            session.add(_linked())
            await session.commit()
        await _post(http)
        assert [r.status for r in await _rows(maker)] == ["failed"]
        outbox.email_ok = True
        async with maker() as session:
            await client_notify.deliver(session, 1, retry=True)
        assert [r.status for r in await _rows(maker)] == ["sent"]

    asyncio.run(with_api(scenario))
    assert (len(outbox.telegram), len(outbox.letters)) == (1, 2)
    assert letter_token(outbox.letters[-1][2])


def test_form_of_a_signed_in_client_needs_no_letter(outbox: _Outbox) -> None:
    async def scenario(session: AsyncSession, maker: Maker) -> None:
        await intake_brief(session, 1, BriefVariant.INDIVIDUAL, VALID_INDIVIDUAL, client_id=1)
        await client_notify.deliver(session, 1)

    _run(scenario, _linked())
    assert (len(outbox.telegram), outbox.letters) == (1, [])


def test_brief_letter_without_link_when_it_was_just_requested(outbox: _Outbox) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        async with maker() as session:
            session.add(_client(email="new@example.com", login_link_sent_at=datetime.now(UTC)))
            await session.commit()
        await _post(http)
        ((_, _, letter),) = outbox.letters
        assert letter_token(letter) == "" and "недавно" in letter

    asyncio.run(with_api(scenario))


def test_failed_brief_letter_does_not_break_the_form(outbox: _Outbox) -> None:
    outbox.email_ok = False

    async def scenario(http: AsyncClient, maker: Maker) -> None:
        body = await _post(http)
        async with maker() as session:
            client = await session.get(Client, body["client_id"])
            assert client is not None and client.login_link_sent_at is None
        card = (await http.get(f"/api/v1/clients/{body['client_id']}")).json()
        assert card["last_notification"]["status"] == "failed"

    asyncio.run(with_api(scenario))


def test_card_without_notifications(outbox: _Outbox) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        created = await http.post(
            "/api/v1/clients", json={"full_name": "Клиент", "contact": "c@example.com"}
        )
        assert created.json()["last_notification"] is None

    asyncio.run(with_api(scenario))


def test_operator_brief_is_not_reported_to_the_client(outbox: _Outbox) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        async with maker() as session:
            session.add(_client())
            await session.commit()
        response = await http.post(
            "/api/v1/clients/1/briefs",
            json={"variant": "individual", "payload": VALID_INDIVIDUAL},
        )
        assert response.status_code == 201, response.text
        assert await _rows(maker) == []

    asyncio.run(with_api(scenario))
    assert outbox.letters == []


def test_method_change_through_api_sends_after_the_response(outbox: _Outbox) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        async with maker() as session:
            session.add(_client())
            await session.commit()
        response = await http.patch("/api/v1/clients/1/connection", json={"method": "client_keys"})
        assert response.status_code == 200
        assert [r.status for r in await _rows(maker)] == ["sent"]

    asyncio.run(with_api(scenario))
    assert [subject for _, subject, _ in outbox.letters] == ["Нужны ключи рекламного кабинета"]
