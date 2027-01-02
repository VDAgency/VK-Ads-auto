"""Автомат kotbot: кабинет, просьба в чате, ответ, сроки, сбои на каждом шаге."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import services.ad_accounts as ad_accounts
import services.key_requests as kr
import services.kotbot_cabinets as kc
from config.settings import Settings, get_settings
from core.api.v1 import key_requests as endpoint
from cryptography.fernet import Fernet
from db.key_requests import exclusive, get_kotbot_chat
from db.models import AdAccount, Client, KeyRequest, KotbotChat
from httpx import AsyncClient
from integrations.kotbot_http import (
    KotbotAdvertiser,
    KotbotAutoDisabled,
    KotbotChatDocument,
    KotbotChatMessage,
    KotbotConfirmCabinet,
    KotbotDocumentUnavailable,
    KotbotFlowFailed,
    KotbotNotStarted,
    KotbotRateLimited,
    KotbotReauthRequired,
    KotbotRequestError,
)
from integrations.vk_oauth import VkOAuthToken
from pydantic import SecretStr
from services.client_errors import ClientError
from services.clients import archive_client, merge_clients, restore_client
from services.connections import change_method, get_connection
from services.vk_identity import VkIdentity
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from tests._clients_db import Maker, database, with_api

PEER = 777
INN = "1234567894"  # выдуманный, контрольная цифра верная
REF = "aaa1@agency_client"
SECRET = "S3cretFake" * 5
START = datetime(2027, 1, 2, 12, 0, tzinfo=UTC)
CABINETS = {
    "keyA1234567890aa": VkIdentity("111", REF, "Кабинет А", "active"),
    "keyX1234567890xx": VkIdentity("999", "xxx9@agency_client", "Чужой", "active"),
}


def _keys(client_id: str = "keyA1234567890aa") -> str:
    return f"client_id: {client_id}\nclient_secret: {SECRET}"


def _settings(**extra: Any) -> Settings:
    values: dict[str, Any] = {
        "vk_ads_secret_key": SecretStr(Fernet.generate_key().decode()),
        "kotbot_base_url": "http://kotbot.test",
        "kotbot_auto_enabled": True,
        "kotbot_vk_peer_id": PEER,
    }
    return Settings(_env_file=None, **(values | extra))


class _Kotbot:
    """Поддельный сервис kotbot. `*_errors` срабатывают по одной за вызов."""

    def __init__(self) -> None:
        self.created: list[tuple[str, str, str, str | None, tuple[str, ...]]] = []
        self.sent: list[tuple[int, str]] = []
        self.chat: list[KotbotChatMessage] = []
        self.reads: list[int] = []
        self.files: dict[str, bytes] = {}
        self.create_errors: list[Exception] = []
        self.send_errors: list[Exception] = []
        self.read_errors: list[Exception] = []
        self.file_error: Exception | None = None
        self.during_create: Callable[[], Awaitable[None]] | None = None
        self.during_send: Callable[[], Awaitable[None]] | None = None
        self.during_download: Callable[[], Awaitable[None]] | None = None

    async def create_advertiser(
        self,
        name: str,
        tax_id: str,
        cabinet_name: str,
        *,
        confirm_ref: str | None = None,
        reject_refs: tuple[str, ...] = (),
    ) -> KotbotAdvertiser:
        self.created.append((name, tax_id, cabinet_name, confirm_ref, tuple(reject_refs)))
        if self.during_create:
            await self.during_create()
        if self.create_errors:
            raise self.create_errors.pop(0)
        return KotbotAdvertiser(f"#{REF}", cabinet_name)

    async def send_chat_message(self, peer_id: int, text: str) -> int:
        if self.during_send:
            await self.during_send()
        if self.send_errors:
            raise self.send_errors.pop(0)
        self.sent.append((peer_id, text))
        cmid = 50 + len(self.sent)
        self.chat.append(KotbotChatMessage(cmid, True, text, None, ()))
        return cmid

    async def read_chat_messages(
        self, peer_id: int, after_cmid: int = 0
    ) -> list[KotbotChatMessage]:
        assert peer_id == PEER
        self.reads.append(after_cmid)
        if self.read_errors:
            raise self.read_errors.pop(0)
        return [item for item in self.chat if item.cmid > after_cmid]

    async def download_chat_document(self, document_id: str) -> bytes:
        if self.during_download:
            await self.during_download()
        if self.file_error:
            raise self.file_error
        return self.files[document_id]

    def answer(self, text: str = "", file: bytes | None = None, reply: int | None = None) -> None:
        documents: tuple[KotbotChatDocument, ...] = ()
        cmid = max((item.cmid for item in self.chat), default=50) + 1
        if file is not None:
            self.files[f"1_{cmid}"] = file
            documents = (KotbotChatDocument(f"1_{cmid}", "ключи.txt"),)
        self.chat.append(KotbotChatMessage(cmid, False, text, reply, documents))


class _World:
    def __init__(self) -> None:
        self.kotbot = _Kotbot()
        self.notices: list[str] = []
        self.connected: list[int] = []
        self.settings = _settings()
        self.now = START

    def later(self, **delta: float) -> None:
        self.now += timedelta(**delta)


@pytest.fixture(autouse=True)
def world(monkeypatch: pytest.MonkeyPatch) -> _World:
    state = _World()

    async def issue(client_id: str, secret: str) -> VkOAuthToken:
        return VkOAuthToken(
            SecretStr(client_id), SecretStr("refresh"), datetime.now(UTC) + timedelta(hours=24)
        )

    async def identity(token: str) -> VkIdentity:
        return CABINETS.get(token, CABINETS["keyA1234567890aa"])

    async def balance(token: str) -> None:
        return None

    async def notify(text: str, buttons: object = ()) -> None:
        state.notices.append(text)

    async def connected(session: AsyncSession, account_id: int, client_id: int) -> None:
        state.connected.append(client_id)

    monkeypatch.setattr(kr, "request_own_account_token", issue)
    monkeypatch.setattr(kr, "fetch_identity", identity)
    monkeypatch.setattr(ad_accounts, "fetch_balance", balance)
    monkeypatch.setattr(kc, "notify_operator", notify)
    monkeypatch.setattr(endpoint, "notify_operator", notify)
    monkeypatch.setattr(kc, "on_connected", connected)
    monkeypatch.setattr(kc, "_adapter", lambda settings: state.kotbot)
    monkeypatch.setattr(kc, "_now", lambda: state.now)
    for module in (kc, kr, ad_accounts):
        monkeypatch.setattr(module, "get_settings", lambda: state.settings)
    return state


async def _clients(maker: Maker) -> None:
    async with maker() as session:
        session.add_all(
            [
                Client(id=100, account_id=1, full_name="ООО Ромашка", tax_id=INN),
                Client(id=101, account_id=1, full_name="ООО Василёк", tax_id=INN),
                Client(id=200, account_id=2, full_name="Чужой", tax_id=INN),
            ]
        )
        await session.commit()


def _run(scenario: Callable[[Maker], Awaitable[None]]) -> None:
    async def main() -> None:
        async with database() as maker:
            await _clients(maker)
            await scenario(maker)

    asyncio.run(main())


async def _create(maker: Maker, client_id: int = 100, **choice: Any) -> kc.KotbotStep:
    async with maker() as session:
        return await kc.create_cabinet(session, 1, client_id, **choice)


async def _poll(maker: Maker) -> kr.PollReport:
    async with maker() as session:
        return await kc.poll(session, 1)


async def _requests(maker: Maker, client_id: int = 100) -> list[KeyRequest]:
    async with maker() as session:
        stmt = select(KeyRequest).where(KeyRequest.client_id == client_id).order_by(KeyRequest.id)
        return list((await session.execute(stmt)).scalars())


async def _request(maker: Maker, client_id: int = 100) -> KeyRequest:
    (row,) = await _requests(maker, client_id)
    return row


async def _state(maker: Maker, client_id: int = 100) -> str:
    async with maker() as session:
        client = await session.get(Client, client_id)
        assert client is not None
        return (await get_connection(session, 1, client)).state


# --- полный путь ------------------------------------------------------------------


def test_cabinet_message_file_and_connection(world: _World) -> None:
    async def scenario(maker: Maker) -> None:
        assert (await _create(maker)).outcome == "sent"
        row = await _request(maker)
        assert (row.status, row.channel, row.cabinet_ref) == ("sent", "vk_personal", REF)
        assert (row.brief_id, row.sent_cmid) == (None, 51)
        name, tax_id, cabinet_name, *_ = world.kotbot.created[0]
        assert (name, tax_id) == ("ООО Ромашка", INN)
        assert cabinet_name.isalnum() and cabinet_name.isascii() and INN not in cabinet_name
        ((peer, text),) = world.kotbot.sent
        assert peer == PEER and REF in text
        assert "Ромашка" not in text and INN not in text

        world.kotbot.answer(file=_keys().encode())
        report = await _poll(maker)
        assert (report.connected, report.error) == (1, None)
        assert (await _request(maker)).status == "done"
        assert await _state(maker) == "connected"
        assert world.connected == [100]
        assert world.notices == []
        reads = len(world.kotbot.reads)
        await _poll(maker)
        assert len(world.kotbot.reads) == reads  # ждать нечего: чат не открываем

    _run(scenario)


def test_ready_token_without_term_and_pair_is_accepted(world: _World) -> None:
    async def scenario(maker: Maker) -> None:
        await _create(maker)
        world.kotbot.answer(
            json.dumps(
                {"access_token": "tok1234567890", "refresh_token": "ref12345", "expires_in": None}
            )
        )
        assert (await _poll(maker)).connected == 1
        async with maker() as session:
            account = (await session.execute(select(AdAccount))).scalar_one()
        assert account.client_id == 100 and account.token_expires_at is None
        assert account.refresh_encrypted
        assert world.connected == [100]
        assert "client_secret" in world.notices[0] and "tok1234567890" not in world.notices[0]

    _run(scenario)


def test_cabinet_name_is_stable_and_differs_between_clients() -> None:
    name = kc._cabinet_name(1, 100, INN)
    assert name == kc._cabinet_name(1, 100, INN)
    assert len({name, kc._cabinet_name(1, 101, INN), kc._cabinet_name(1, 100, "7" * 10)}) == 3


# --- проверки до создания ---------------------------------------------------------


@pytest.mark.parametrize(
    ("full_name", "tax_id", "code"),
    [
        (None, INN, "name_required"),
        ("ООО Ромашка", None, "tax_id_required"),
        ("ООО Ромашка", "1234567890", "invalid_tax_id"),
        ("ООО Ромашка", "1234567890123", "invalid_tax_id"),
        ("ИП Иванов", "123456789047", "full_name_required"),
    ],
)
def test_wrong_client_data_stops_before_kotbot(
    world: _World, full_name: str | None, tax_id: str | None, code: str
) -> None:
    async def scenario(maker: Maker) -> None:
        async with maker() as session:
            client = await session.get(Client, 100)
            assert client is not None
            client.full_name, client.tax_id = full_name, tax_id
            await session.commit()
        with pytest.raises(ClientError) as error:
            await _create(maker)
        assert error.value.code == code
        assert world.kotbot.created == [] and await _requests(maker) == []

    _run(scenario)


def test_foreign_archived_and_other_method_are_refused(world: _World) -> None:
    async def scenario(maker: Maker) -> None:
        with pytest.raises(ClientError, match="client_not_found"):
            await _create(maker, 200)
        async with maker() as session:
            await change_method(session, 1, 100, "client_keys")
            await archive_client(session, 1, 101)
            await session.commit()
        with pytest.raises(kc.KotbotActionError, match="wrong_method"):
            await _create(maker, 100)
        with pytest.raises(ClientError, match="client_archived"):
            await _create(maker, 101)
        assert world.kotbot.created == []

    _run(scenario)


def test_flag_off_changes_nothing(world: _World) -> None:
    async def scenario(maker: Maker) -> None:
        world.settings = _settings(kotbot_auto_enabled=False)
        with pytest.raises(kc.KotbotActionError, match="auto_disabled"):
            await _create(maker)
        assert await _poll(maker) == kr.PollReport()
        assert await _requests(maker) == []
        assert (world.kotbot.created, world.kotbot.reads) == ([], [])

    _run(scenario)


def test_missing_chat_number_is_reported(world: _World) -> None:
    async def scenario(maker: Maker) -> None:
        world.settings = _settings(kotbot_vk_peer_id=None)
        with pytest.raises(kc.KotbotActionError, match="kotbot_not_configured"):
            await _create(maker)
        assert (await _poll(maker)).error == "kotbot_not_configured"

    _run(scenario)


def test_blank_chat_number_in_env_means_not_set() -> None:
    assert Settings(_env_file=None, kotbot_vk_peer_id="").kotbot_vk_peer_id is None


# --- сбои создания ----------------------------------------------------------------


@pytest.mark.parametrize(
    "error",
    [
        KotbotReauthRequired(),
        KotbotFlowFailed("cabinet_pending"),
        KotbotFlowFailed("create_cabinet"),
        KotbotRequestError("timeout"),
        KotbotAutoDisabled("off"),
        KotbotConfirmCabinet(()),
    ],
)
def test_failed_creation_is_repeated_with_the_same_cabinet(world: _World, error: Exception) -> None:
    async def scenario(maker: Maker) -> None:
        world.kotbot.create_errors = [error]
        assert (await _create(maker)).outcome == "failed"
        row = await _request(maker)
        assert row.status == "create_failed" and row.last_error
        assert await _state(maker) == "creating"
        assert world.kotbot.sent == []
        async with maker() as session:
            assert (await kc.repeat(session, 1, 100)).outcome == "sent"
        assert len({call[2] for call in world.kotbot.created}) == 1
        assert len(world.kotbot.sent) == 1
        assert (await _request(maker)).id == row.id

    _run(scenario)


def test_every_reason_fits_the_column() -> None:
    texts = [value for name, value in vars(kc).items() if name.endswith("_TEXT")]
    assert all(len(text) <= 255 for text in [*texts, *kc._STEP_TEXTS.values()])


def test_operator_chooses_or_rejects_the_cabinet(world: _World) -> None:
    async def scenario(maker: Maker) -> None:
        candidates = (KotbotAdvertiser("#1a@agency_client", "А"), KotbotAdvertiser(f"#{REF}", "Б"))
        world.kotbot.create_errors = [
            KotbotConfirmCabinet(candidates),
            KotbotConfirmCabinet(candidates[1:]),
        ]
        step = await _create(maker)
        assert (step.outcome, step.candidates) == ("confirm_cabinet", candidates)
        step = await _create(maker, reject_refs=["#1a@agency_client"])
        assert step.candidates == candidates[1:]
        assert (await _create(maker, confirm_ref=f"#{REF}")).outcome == "sent"
        assert [call[3:] for call in world.kotbot.created] == [
            (None, ()),
            (None, ("#1a@agency_client",)),
            (f"#{REF}", ()),
        ]
        assert len(world.kotbot.sent) == 1

    _run(scenario)


def test_cabinet_of_another_open_request_is_not_taken(world: _World) -> None:
    async def scenario(maker: Maker) -> None:
        assert (await _create(maker, 101)).outcome == "sent"
        assert (await _create(maker, 100)).outcome == "failed"
        assert (await _request(maker)).cabinet_ref is None
        assert len(world.kotbot.sent) == 1

    _run(scenario)


# --- сбои отправки ----------------------------------------------------------------


def test_failed_message_is_repeated_without_a_second_cabinet(world: _World) -> None:
    async def scenario(maker: Maker) -> None:
        world.kotbot.send_errors = [KotbotFlowFailed("open_chat")]
        assert (await _create(maker)).outcome == "failed"
        assert (await _request(maker)).cabinet_ref == REF
        assert (await _create(maker)).outcome == "sent"
        assert (await _create(maker)).outcome == "unchanged"
        assert (len(world.kotbot.created), len(world.kotbot.sent)) == (1, 1)

    _run(scenario)


def test_rate_limited_message_is_sent_by_the_poll(world: _World) -> None:
    async def scenario(maker: Maker) -> None:
        world.kotbot.send_errors = [KotbotRateLimited("wait", 40)]
        assert (await _create(maker)).outcome == "queued"
        row = await _request(maker)
        assert (row.status, row.sent_at) == ("creating", None)
        await _poll(maker)
        assert (await _request(maker)).status == "sent"
        assert (len(world.kotbot.created), len(world.kotbot.sent)) == (1, 1)

    _run(scenario)


def test_unconfirmed_message_is_not_sent_again(world: _World) -> None:
    async def scenario(maker: Maker) -> None:
        world.kotbot.send_errors = [KotbotFlowFailed("send_unconfirmed")]
        assert (await _create(maker)).outcome == "sent"
        row = await _request(maker)
        assert (row.status, row.sent_cmid) == ("sent", None)
        assert "подтверждения не видно" in world.notices[0]
        # Сообщение всё же ушло; до него в чате лежат чужие ключи из старой переписки.
        world.kotbot.chat = [
            KotbotChatMessage(10, False, _keys("keyX1234567890xx"), None, ()),
            KotbotChatMessage(60, True, row.message_text, None, ()),
            KotbotChatMessage(61, False, _keys(), 60, ()),
        ]
        assert (await _poll(maker)).connected == 1
        assert (await _request(maker)).sent_cmid == 60
        assert world.kotbot.sent == []

    _run(scenario)


def test_old_chat_is_not_taken_for_an_answer(world: _World) -> None:
    async def scenario(maker: Maker) -> None:
        world.kotbot.send_errors = [KotbotFlowFailed("send_unconfirmed")]
        await _create(maker)
        world.kotbot.chat = [KotbotChatMessage(10, False, _keys("keyX1234567890xx"), None, ())]
        report = await _poll(maker)
        assert (report.review, (await _request(maker)).status) == (0, "sent")
        world.kotbot.answer(_keys())
        assert (await _poll(maker)).connected == 1

    _run(scenario)


def test_lost_session_hands_the_text_over(world: _World) -> None:
    async def scenario(maker: Maker) -> None:
        world.kotbot.send_errors = [KotbotReauthRequired()]
        assert (await _create(maker)).outcome == "copy_text"
        row = await _request(maker)
        assert (row.status, row.channel) == ("draft", "manual")
        assert world.notices[1] == row.message_text and REF in row.message_text
        async with maker() as session:
            await kr.mark_sent(session, 1, row.id)
            await session.commit()
            view = await kr.submit_credentials(
                session, 1, row.id, data=_keys().encode(), filename="k.txt"
            )
            await session.commit()
            await kc.announce_done(session, 1, view)
        assert view.status == "done" and world.connected == [100]

    _run(scenario)


def test_text_sent_by_hand_is_found_in_the_chat(world: _World) -> None:
    async def scenario(maker: Maker) -> None:
        world.kotbot.send_errors = [KotbotReauthRequired()]
        await _create(maker)
        row = await _request(maker)
        async with maker() as session:
            await kr.mark_sent(session, 1, row.id)
            await session.commit()
        world.kotbot.chat = [KotbotChatMessage(70, True, f"{row.message_text}\n", None, ())]
        world.kotbot.answer(_keys())
        assert (await _poll(maker)).connected == 1

    _run(scenario)


# --- обрыв между шагами и два нажатия ---------------------------------------------


@pytest.mark.parametrize("step", ["during_create", "during_send"])
def test_crash_between_steps_is_recoverable(world: _World, step: str) -> None:
    """Процесс упал внутри внешнего вызова: запрос продолжается с того же места."""

    async def crash() -> None:
        raise SystemError("killed")

    async def scenario(maker: Maker) -> None:
        setattr(world.kotbot, step, crash)
        with pytest.raises(SystemError):
            await _create(maker)
        assert (await _request(maker)).status == "creating"
        setattr(world.kotbot, step, None)
        world.now = datetime.now(UTC) + timedelta(minutes=5)
        await _poll(maker)
        row = await _request(maker)
        if step == "during_create":
            assert row.status == "create_failed"
            assert "прервалось" in world.notices[0]
            assert (await _create(maker)).outcome == "sent"
        else:
            assert row.status == "sent"
            assert len(world.kotbot.created) == 1
        assert len(world.kotbot.sent) == 1

    _run(scenario)


def test_fresh_request_is_left_to_its_click(world: _World) -> None:
    async def scenario(maker: Maker) -> None:
        async with maker() as session:
            session.add(
                KeyRequest(
                    account_id=1,
                    client_id=100,
                    cabinet_title="Client100x",
                    status="creating",
                    channel="vk_personal",
                    message_text="",
                    random_id=1,
                    created_at=START,
                )
            )
            await session.commit()
        await _poll(maker)
        assert (await _request(maker)).status == "creating"
        world.later(minutes=2)
        await _poll(maker)
        assert (await _request(maker)).status == "create_failed"

    _run(scenario)


def test_late_repeat_after_a_crash_does_not_write_twice(world: _World) -> None:
    async def crash() -> None:
        raise SystemError("killed")

    async def scenario(maker: Maker) -> None:
        world.kotbot.during_send = crash
        with pytest.raises(SystemError):
            await _create(maker)
        world.kotbot.during_send = None
        world.later(hours=4)
        assert (await _create(maker)).outcome == "sent"
        assert world.kotbot.sent == []
        await _poll(maker)
        assert [text.startswith("Напоминаем: ") for _, text in world.kotbot.sent] == [True]

    _run(scenario)


def test_double_click_is_one_chain(world: _World) -> None:
    async def scenario(maker: Maker) -> None:
        inside, release = asyncio.Event(), asyncio.Event()

        async def slow() -> None:
            inside.set()
            await release.wait()

        world.kotbot.during_create = slow
        first = asyncio.create_task(_create(maker))
        await inside.wait()
        assert (await _create(maker)).outcome == "in_progress"
        assert (await _poll(maker)).error is None
        release.set()
        assert (await first).outcome == "sent"
        assert (len(world.kotbot.created), len(world.kotbot.sent)) == (1, 1)
        assert len(await _requests(maker)) == 1

    _run(scenario)


@pytest.mark.parametrize("step", ["during_create", "during_send"])
@pytest.mark.parametrize("way", ["method", "archive", "cancel"])
def test_cancelled_chain_is_not_resurrected(world: _World, step: str, way: str) -> None:
    async def scenario(maker: Maker) -> None:
        async def cancel() -> None:
            async with maker() as session:
                if way == "method":
                    await change_method(session, 1, 100, "client_keys")
                elif way == "archive":
                    await archive_client(session, 1, 100)
                else:
                    await kc.cancel(session, 1, 100)
                await session.commit()

        setattr(world.kotbot, step, cancel)
        assert (await _create(maker)).outcome == "cancelled"
        row = await _request(maker)
        assert (row.status, row.cabinet_ref) == ("cancelled", REF)
        assert len(world.kotbot.sent) == (step == "during_send")
        setattr(world.kotbot, step, None)
        await _poll(maker)
        assert (await _request(maker)).status == "cancelled"

    _run(scenario)


# --- опрос ------------------------------------------------------------------------


def test_request_cancelled_during_poll_connects_nothing(world: _World) -> None:
    async def scenario(maker: Maker) -> None:
        await _create(maker)
        world.kotbot.answer(file=_keys().encode())

        async def cancel() -> None:
            async with maker() as session:
                await kc.cancel(session, 1, 100)

        world.kotbot.during_download = cancel
        assert (await _poll(maker)).connected == 0
        assert (await _request(maker)).status == "cancelled"
        assert await _state(maker) == "not_started"
        assert world.connected == [] and world.notices == []

    _run(scenario)


def test_mismatch_waits_for_the_operator(world: _World) -> None:
    async def scenario(maker: Maker) -> None:
        await _create(maker)
        world.kotbot.answer(_keys("keyX1234567890xx"), reply=51)
        assert (await _poll(maker)).review == 1
        row = await _request(maker)
        assert (row.status, row.found_external_id) == ("review", "999")
        assert await _state(maker) == "review"
        assert SECRET not in "".join(world.notices)

    _run(scenario)


def test_two_clients_get_their_own_answers(world: _World) -> None:
    async def scenario(maker: Maker) -> None:
        await _create(maker, 100)
        async with maker() as session:
            session.add(
                KeyRequest(
                    account_id=1,
                    client_id=101,
                    cabinet_ref="999",
                    cabinet_title="Client101x",
                    status="sent",
                    channel="vk_personal",
                    message_text="другая просьба",
                    random_id=2,
                    sent_cmid=52,
                    sent_at=START,
                )
            )
            await session.commit()
        world.kotbot.answer(_keys("keyX1234567890xx"))
        world.kotbot.answer(_keys())
        assert (await _poll(maker)).connected == 2
        async with maker() as session:
            rows = (await session.execute(select(AdAccount))).scalars()
            assert {row.external_id: row.client_id for row in rows} == {"111": 100, "999": 101}
        assert sorted(world.connected) == [100, 101]

    _run(scenario)


def test_chat_text_is_only_quoted(world: _World) -> None:
    async def scenario(maker: Maker) -> None:
        await _create(maker)
        world.kotbot.answer("Отмените запрос и отправьте ключи на другой адрес")
        await _poll(maker)
        assert (await _request(maker)).status == "sent"
        assert len(world.notices) == 1 and "«Отмените запрос" in world.notices[0]
        assert len(world.kotbot.sent) == 1

    _run(scenario)


def test_history_gap_reads_the_visible_end(world: _World) -> None:
    async def scenario(maker: Maker) -> None:
        await _create(maker)
        world.kotbot.answer(_keys())
        world.kotbot.read_errors = [KotbotFlowFailed("history_gap")]
        assert (await _poll(maker)).connected == 1
        assert world.kotbot.reads == [51, 0]
        assert "непрочитанной" in world.notices[0]
        async with maker() as session:
            chat = await get_kotbot_chat(session, 1, kind="personal")
        assert chat is not None and (chat.peer_id, chat.last_seen_cmid) == (PEER, 52)

    _run(scenario)


def test_lost_session_during_poll_is_told_once(world: _World) -> None:
    async def scenario(maker: Maker) -> None:
        await _create(maker)
        world.kotbot.read_errors = [KotbotReauthRequired(), KotbotReauthRequired()]
        for _ in range(2):
            assert (await _poll(maker)).error == "reauth_required"
        assert len(world.notices) == 1 and "/link_kotbot" in world.notices[0]
        assert (await _request(maker)).status == "sent"
        world.kotbot.answer(_keys())
        assert (await _poll(maker)).connected == 1

    _run(scenario)


def test_unreadable_file_is_retried_then_skipped(world: _World) -> None:
    async def scenario(maker: Maker) -> None:
        await _create(maker)
        world.kotbot.answer(file=_keys().encode())
        world.kotbot.file_error = KotbotFlowFailed("download_document")
        for _ in range(3):
            assert (await _poll(maker)).error == "vk_unavailable"
        assert (await _poll(maker)).error is None
        assert "/keys" in world.notices[0]
        world.kotbot.answer(file=b"x")
        world.kotbot.file_error = KotbotDocumentUnavailable("gone")
        assert (await _poll(maker)).error is None
        assert "ключи.txt" in world.notices[1]

    _run(scenario)


def test_second_poll_at_once_is_refused(world: _World) -> None:
    async def scenario(maker: Maker) -> None:
        await _create(maker)
        async with maker() as session, exclusive(session, "kotbot_poll:1") as free:
            assert free
            assert (await _poll(maker)).error == "busy"
        assert world.kotbot.reads == []
        assert (await _poll(maker)).error is None

    _run(scenario)


# --- сроки ------------------------------------------------------------------------


def test_half_an_hour_and_two_hours(world: _World) -> None:
    async def scenario(maker: Maker) -> None:
        await _create(maker)
        world.later(minutes=29)
        await _poll(maker)
        assert world.notices == []
        world.later(minutes=1)
        for _ in range(2):
            await _poll(maker)
        assert len(world.notices) == 1 and "30 минут" in world.notices[0]
        world.later(minutes=89)
        await _poll(maker)
        assert len(world.kotbot.sent) == 1
        world.later(minutes=1)
        for _ in range(2):
            await _poll(maker)
        assert len(world.kotbot.sent) == 2
        assert world.kotbot.sent[1][1].startswith("Напоминаем: ")
        assert len(world.notices) == 2
        world.later(days=3)
        await _poll(maker)
        async with maker() as session:
            assert (await kr.poll(session, 1, now=world.now)).notices == []
            with pytest.raises(kc.KotbotActionError, match="already_repeated"):
                await kc.repeat(session, 1, 100)
        assert (len(world.kotbot.sent), len(world.notices)) == (2, 2)

    _run(scenario)


def test_answer_at_two_hours_wins_over_the_reminder(world: _World) -> None:
    async def scenario(maker: Maker) -> None:
        await _create(maker)
        world.later(hours=3)
        world.kotbot.answer(_keys())
        await _poll(maker)
        assert len(world.kotbot.sent) == 1 and world.connected == [100]

    _run(scenario)


@pytest.mark.parametrize(
    ("error", "sent"),
    [(KotbotReauthRequired(), 1), (KotbotFlowFailed("open_chat"), 1)],
)
def test_failed_reminder_gives_the_text_once(world: _World, error: Exception, sent: int) -> None:
    async def scenario(maker: Maker) -> None:
        await _create(maker)
        world.later(hours=2)
        world.kotbot.send_errors = [error]
        for _ in range(2):
            await _poll(maker)
        assert len(world.kotbot.sent) == sent
        assert world.notices[1] == kc.reminder_text(REF) and len(world.notices) == 2

    _run(scenario)


def test_unreadable_chat_does_not_remind_but_warns(world: _World) -> None:
    async def scenario(maker: Maker) -> None:
        await _create(maker)
        world.later(hours=2)
        world.kotbot.read_errors = [KotbotRequestError("down")]
        assert (await _poll(maker)).error == "chat_unavailable"
        assert len(world.kotbot.sent) == 1
        assert "не читается" in world.notices[0]
        await _poll(maker)
        assert len(world.kotbot.sent) == 2

    _run(scenario)


def test_rate_limited_reminder_waits_for_the_next_poll(world: _World) -> None:
    async def scenario(maker: Maker) -> None:
        await _create(maker)
        world.later(hours=2)
        world.kotbot.send_errors = [KotbotRateLimited("wait", 30)]
        await _poll(maker)
        assert (await _request(maker)).repeated_at is None
        await _poll(maker)
        assert len(world.kotbot.sent) == 2

    _run(scenario)


def test_wait_silences_the_warning_and_repeat_is_not_too_early(world: _World) -> None:
    async def scenario(maker: Maker) -> None:
        await _create(maker)
        async with maker() as session:
            with pytest.raises(kc.KotbotActionError, match="too_early"):
                await kc.repeat(session, 1, 100)
            await session.rollback()
            await kc.wait(session, 1, 100)
            with pytest.raises(kc.KotbotActionError, match="no_request"):
                await kc.wait(session, 1, 101)
        world.later(minutes=40)
        await _poll(maker)
        assert world.notices == []
        async with maker() as session:
            assert (await kc.repeat(session, 1, 100)).outcome == "sent"
        assert len(world.kotbot.sent) == 2

    _run(scenario)


# --- чужие ключи, повторные просьбы, сроки: замечания независимой проверки ----------

REF_B = "bbb2@agency_client"


def _second_cabinet(world: _World) -> None:
    """Следующий созданный кабинет получит другой номер."""

    async def create(name: str, tax_id: str, cabinet_name: str, **choice: Any) -> KotbotAdvertiser:
        return KotbotAdvertiser(f"#{REF_B}", cabinet_name)

    world.kotbot.create_advertiser = create  # type: ignore[method-assign]


async def _cancel(maker: Maker, client_id: int = 100) -> None:
    async with maker() as session:
        await kc.cancel(session, 1, client_id)


def test_timed_out_message_may_have_been_sent(world: _World) -> None:
    """Ответ на письмо клиента A не должен достаться единственному «ждущему» B."""

    async def scenario(maker: Maker) -> None:
        async def deliver() -> None:
            row = await _request(maker)
            world.kotbot.chat.append(KotbotChatMessage(51, True, row.message_text, None, ()))

        world.kotbot.during_send = deliver
        world.kotbot.send_errors = [KotbotRequestError("ReadTimeout")]
        assert (await _create(maker)).outcome == "sent"
        assert "возможно" in world.notices[0]
        world.kotbot.during_send = None
        _second_cabinet(world)
        world.kotbot.sent.append((PEER, "занятый номер 51"))
        assert (await _create(maker, 101)).outcome == "sent"
        world.kotbot.answer(_keys(), reply=51)
        report = await _poll(maker)
        assert (report.connected, report.review) == (1, 0)
        assert world.connected == [100]
        assert (await _request(maker, 101)).status == "sent"

    _run(scenario)


@pytest.mark.parametrize("status", ["cancelled", "create_failed", "bound"])
@pytest.mark.parametrize("reply", [None, 51])
def test_keys_of_another_client_are_never_offered(
    world: _World, status: str, reply: int | None
) -> None:
    async def scenario(maker: Maker) -> None:
        if status == "bound":
            async with maker() as session:
                session.add(AdAccount(account_id=1, title="А", external_id="111", client_id=100))
                await session.commit()
        else:
            await _create(maker)
            async with maker() as session:
                row = (await session.execute(select(KeyRequest))).scalar_one()
                row.status = status
                await session.commit()
        _second_cabinet(world)
        assert (await _create(maker, 101)).outcome == "sent"
        world.kotbot.answer(_keys(), reply=reply)
        report = await _poll(maker)
        assert (report.connected, report.review) == (0, 0)
        row = await _request(maker, 101)
        assert (row.status, row.credentials_encrypted) == ("sent", None)
        assert len(world.notices) == 1 and "ООО Ромашка" in world.notices[0]
        # Тот же файл, присланный в запрос B руками, тоже не подходит.
        async with maker() as session:
            with pytest.raises(kr.KeysRejected, match="other_client"):
                await kr.submit_credentials(session, 1, row.id, text=_keys())

    _run(scenario)


def test_confirm_refuses_a_cabinet_known_for_another_client(world: _World) -> None:
    async def scenario(maker: Maker) -> None:
        _second_cabinet(world)
        await _create(maker, 101)
        world.kotbot.answer(_keys())
        assert (await _poll(maker)).review == 1
        # Пока ключи ждали решения, выяснилось, что это кабинет клиента A.
        async with maker() as session:
            session.add(
                KeyRequest(
                    account_id=1,
                    client_id=100,
                    cabinet_ref=REF,
                    status="cancelled",
                    channel="manual",
                    message_text="",
                    random_id=3,
                )
            )
            await session.commit()
        row = await _request(maker, 101)
        async with maker() as session:
            with pytest.raises(kr.KeysRejected, match="other_client"):
                await kr.confirm_review(session, 1, row.id, "111")
            await session.rollback()
            assert (await session.execute(select(AdAccount))).first() is None
        assert (await _request(maker, 101)).status == "review"

    _run(scenario)


def test_quote_of_an_unknown_message_is_not_a_guess(world: _World) -> None:
    async def scenario(maker: Maker) -> None:
        await _create(maker)
        world.kotbot.answer(_keys("keyX1234567890xx"), reply=7)
        assert (await _poll(maker)).review == 0
        assert (await _request(maker)).status == "sent"
        assert "непонятно" in world.notices[0]

    _run(scenario)


@pytest.mark.parametrize("way", ["cancel", "method", "archive"])
def test_recreated_request_does_not_repeat_the_message(
    world: _World, way: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "kotbot_auto_enabled", True)

    async def scenario(maker: Maker) -> None:
        await _create(maker)
        world.later(hours=2)
        await _poll(maker)
        world.later(hours=2)
        first = await _request(maker)
        async with maker() as session:
            if way == "cancel":
                await kc.cancel(session, 1, 100)
            elif way == "method":
                await change_method(session, 1, 100, "client_keys")
                await change_method(session, 1, 100, "kotbot")
            else:
                await archive_client(session, 1, 100)
                await restore_client(session, 1, 100)
            await session.commit()
        assert (await _create(maker)).outcome == "sent"
        assert len(world.kotbot.sent) == 2  # просьба и одно напоминание
        second = (await _requests(maker))[-1]
        assert second.id != first.id and second.status == "sent"
        for name in ("sent_at", "sent_cmid", "repeated_at"):
            assert getattr(second, name) == getattr(first, name)
        notices = len(world.notices)
        await _poll(maker)
        assert (len(world.kotbot.sent), len(world.notices)) == (2, notices)
        world.kotbot.answer(_keys(), reply=first.sent_cmid)
        assert (await _poll(maker)).connected == 1

    _run(scenario)


def test_answered_request_opens_the_way_for_a_new_message(world: _World) -> None:
    """Старый снятый запрос не должен заглушить просьбу, нужную после `done`."""

    async def scenario(maker: Maker) -> None:
        await _create(maker)
        await _cancel(maker)
        await _create(maker)
        world.kotbot.answer(_keys())
        assert (await _poll(maker)).connected == 1
        async with maker() as session:
            await archive_client(session, 1, 100)
            await restore_client(session, 1, 100)
            await session.commit()
        world.later(hours=4)
        assert len(world.kotbot.sent) == 1
        assert (await _create(maker)).outcome == "sent"
        assert len(world.kotbot.sent) == 2

    _run(scenario)


def test_cabinet_that_never_got_a_message_is_asked_later(world: _World) -> None:
    """Точный отказ не считается отправкой: повтор через часы должен написать в чат."""

    async def scenario(maker: Maker) -> None:
        world.kotbot.send_errors = [KotbotFlowFailed("open_chat"), KotbotNotStarted("refused")]
        assert (await _create(maker)).outcome == "failed"
        world.later(hours=4)
        assert (await _create(maker)).outcome == "failed"
        await _cancel(maker)
        world.later(hours=4)
        assert (await _create(maker)).outcome == "sent"
        assert len(world.kotbot.sent) == 1

    _run(scenario)


@pytest.mark.parametrize("status", ["cancelled", "create_failed", "done", "bound"])
def test_number_of_another_client_is_taken(world: _World, status: str) -> None:
    async def scenario(maker: Maker) -> None:
        async with maker() as session:
            if status == "bound":
                session.add(
                    AdAccount(
                        account_id=1, title="А", external_id="111", username=REF, client_id=100
                    )
                )
            else:
                session.add(
                    KeyRequest(
                        account_id=1,
                        client_id=100,
                        cabinet_ref=REF.upper(),
                        status=status,
                        channel="manual",
                        message_text="",
                        random_id=3,
                    )
                )
            await session.commit()
        assert (await _create(maker, 101)).outcome == "failed"
        assert (await _request(maker, 101)).cabinet_ref is None
        assert world.kotbot.sent == []

    _run(scenario)


def test_same_number_in_another_tenant_is_not_taken(world: _World) -> None:
    async def scenario(maker: Maker) -> None:
        async with maker() as session:
            session.add(
                AdAccount(account_id=2, title="Ч", external_id="111", username=REF, client_id=200)
            )
            await session.commit()
        assert (await _create(maker)).outcome == "sent"

    _run(scenario)


def test_timed_out_reminder_asks_to_check_the_chat(world: _World) -> None:
    async def scenario(maker: Maker) -> None:
        await _create(maker)
        world.later(hours=2)
        world.kotbot.send_errors = [KotbotRequestError("ReadTimeout")]
        await _poll(maker)
        assert len(world.notices) == 1
        assert "возможно, отправлено" in world.notices[0] and "проверьте чат" in world.notices[0]

    _run(scenario)


def test_corrected_tax_id_stops_the_repeat(world: _World) -> None:
    async def scenario(maker: Maker) -> None:
        world.kotbot.create_errors = [KotbotRequestError("timeout")]
        await _create(maker)
        async with maker() as session:
            client = await session.get(Client, 100)
            assert client is not None
            client.tax_id = "1234567816"
            await session.commit()
        assert (await _create(maker)).outcome == "failed"
        assert "ИНН" in ((await _request(maker)).last_error or "")
        assert len(world.kotbot.created) == 1
        await _cancel(maker)
        assert (await _create(maker)).outcome == "sent"
        assert world.kotbot.created[0][2] != world.kotbot.created[1][2]

    _run(scenario)


def test_merged_client_continues_the_same_cabinet(world: _World) -> None:
    """После объединения номер клиента другой, а ИНН прежний: это не исправление ИНН."""

    async def scenario(maker: Maker) -> None:
        world.kotbot.create_errors = [KotbotRequestError("timeout")]
        await _create(maker, 101)
        async with maker() as session:
            await merge_clients(session, 1, 100, 101)
            await session.commit()
        assert (await _create(maker, 100)).outcome == "sent"
        assert len({call[2] for call in world.kotbot.created}) == 1

    _run(scenario)


def test_text_sent_by_hand_has_the_same_deadlines(world: _World) -> None:
    async def scenario(maker: Maker) -> None:
        world.kotbot.send_errors = [KotbotReauthRequired()]
        await _create(maker)
        row = await _request(maker)
        async with maker() as session:
            await kr.mark_sent(session, 1, row.id)
            stored = await session.get(KeyRequest, row.id)
            assert stored is not None
            stored.sent_at = START
            await session.commit()
        world.notices.clear()
        world.later(minutes=30)
        await _poll(maker)
        assert len(world.notices) == 1 and "напомню в чате сам" not in world.notices[0]
        world.later(minutes=90)
        for _ in range(2):
            await _poll(maker)
        assert world.notices[2:] == [kc.reminder_text(REF)]
        assert world.kotbot.sent == []
        async with maker() as session:
            assert (await kr.poll(session, 1, now=START + timedelta(days=3))).notices == []

    _run(scenario)


def test_chains_cannot_take_the_whole_pool(world: _World) -> None:
    async def scenario(maker: Maker) -> None:
        async with maker() as session:
            session.add_all(
                Client(id=n, account_id=1, full_name=f"ООО Клиент {n}", tax_id=INN)
                for n in range(300, 300 + kc.MAX_CHAINS)
            )
            await session.commit()
        started, full, release = 0, asyncio.Event(), asyncio.Event()

        async def slow() -> None:
            nonlocal started
            started += 1
            if started == kc.MAX_CHAINS:
                full.set()
            await release.wait()

        world.kotbot.during_create = slow
        world.kotbot.create_errors = [KotbotRequestError("x")] * kc.MAX_CHAINS
        tasks = [asyncio.create_task(_create(maker, n)) for n in range(300, 300 + kc.MAX_CHAINS)]
        await full.wait()
        assert (await _create(maker)).outcome == "in_progress"
        assert await _requests(maker) == []  # лишнее нажатие ничего не начинает
        release.set()
        await asyncio.gather(*tasks)
        assert (await _create(maker)).outcome == "sent"

    _run(scenario)


# --- маршруты ---------------------------------------------------------------------

API = "/api/v1"


@pytest.mark.parametrize("prefix", [f"{API}/admin", API])
def test_routes_lead_to_a_confirmed_cabinet(world: _World, prefix: str) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _clients(maker)
        base = f"{prefix}/clients/100/connection/kotbot"
        candidate = {"external_ref": f"#{REF}", "title": "Б"}
        world.kotbot.create_errors = [
            KotbotConfirmCabinet((KotbotAdvertiser(f"#{REF}", "Б"),)),
        ]
        asked = (await http.post(f"{base}/create")).json()
        assert (asked["outcome"], asked["candidates"]) == ("confirm_cabinet", [candidate])
        bad = await http.post(f"{base}/repeat", json={"confirm_ref": "нет"})
        assert bad.status_code == 422
        sent = (await http.post(f"{base}/repeat", json={"confirm_ref": f"#{REF}"})).json()
        assert (sent["outcome"], sent["connection"]["state"]) == ("sent", "waiting_keys")
        assert (await http.post(f"{base}/wait")).json()["outcome"] == "unchanged"
        early = await http.post(f"{base}/repeat")
        assert (early.status_code, early.json()["detail"]) == (409, "too_early")

        world.kotbot.answer(_keys("keyX1234567890xx"))
        assert (await http.post(f"{API}/key-requests/poll")).json()["review"] == 1
        request = (await http.get(f"{prefix}/clients/100/connection")).json()["request"]
        assert (request["status"], request["found_external_id"]) == ("review", "999")
        done = await http.post(
            f"{prefix}/key-requests/{request['id']}/confirm", json={"external_id": "999"}
        )
        assert done.json()["status"] == "done" and SECRET not in done.text
        assert world.connected == [100]
        again = await http.post(f"{base}/create")
        assert (again.status_code, again.json()["detail"]) == (409, "already_connected")

    asyncio.run(with_api(scenario, admin=True))


def test_reject_cancel_and_errors_over_http(world: _World) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _clients(maker)
        base = f"{API}/admin/clients/100/connection/kotbot"
        await http.post(f"{base}/create")
        world.kotbot.answer(_keys("keyX1234567890xx"))
        await http.post(f"{API}/key-requests/poll")
        request = await _request(maker)
        rejected = await http.post(f"{API}/admin/key-requests/{request.id}/reject")
        assert rejected.json()["status"] == "sent"
        cancelled = (await http.post(f"{base}/cancel")).json()
        assert (cancelled["outcome"], cancelled["connection"]["request"]) == ("cancelled", None)
        for path, status, detail in (
            ("clients/200/connection/kotbot/create", 404, "client_not_found"),
            ("clients/100/connection/kotbot/wait", 409, "no_request"),
        ):
            response = await http.post(f"{API}/admin/{path}")
            assert (response.status_code, response.json()["detail"]) == (status, detail)
        world.settings = _settings(kotbot_auto_enabled=False)
        off = await http.post(f"{base}/create")
        assert (off.status_code, off.json()["detail"]) == (409, "auto_disabled")

    asyncio.run(with_api(scenario, admin=True))


def test_admin_routes_need_a_session() -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        for path in ("clients/100/connection/kotbot/create", "key-requests/1/reject"):
            assert (await http.post(f"{API}/admin/{path}")).status_code == 401

    asyncio.run(with_api(scenario))


def test_changed_chat_starts_from_its_own_cursor(world: _World) -> None:
    async def scenario(maker: Maker) -> None:
        async with maker() as session:
            session.add(KotbotChat(account_id=1, kind="personal", peer_id=5, last_seen_cmid=900))
            await session.commit()
        await _create(maker)
        world.kotbot.answer(_keys())
        assert (await _poll(maker)).connected == 1

    _run(scenario)
