"""Запрос ключей у kotbot: состояния, сверка кабинета, опрос чата, напоминания."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import TypeVar

import pytest
import services.ad_accounts as ad_accounts
import services.key_requests as kr
from config.settings import Settings
from cryptography.fernet import Fernet
from db.base import Base
from db.key_requests import get_kotbot_chat, lock_key_request
from db.models import Account, Brief, Client
from db.repositories import list_ad_accounts
from integrations.vk_community import CommunityIdentity
from integrations.vk_messages import (
    ChatDocument,
    ChatMessage,
    Conversation,
    VkMessagesRejected,
    VkMessagesUnavailable,
)
from integrations.vk_oauth import VkOAuthInvalidCredentials, VkOAuthToken, VkOAuthTokenLimit
from pydantic import SecretStr
from services.vk_identity import VkIdentity, VkUnreachableError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

T = TypeVar("T")

CFG = Settings(_env_file=None, vk_ads_secret_key=SecretStr(Fernet.generate_key().decode()))
PEER = 2000000007
ID_A, ID_B, ID_X = "keyA1234567890aa", "keyB1234567890bb", "keyX1234567890xx"
SECRET = "S3cretFake" * 5
CABINETS = {
    ID_A: VkIdentity("111", "aaa1@agency_client", "Кабинет А", "active"),
    ID_B: VkIdentity("222", "bbb2@agency_client", "Кабинет Б", "active"),
    ID_X: VkIdentity("999", "xxx9@agency_client", "Чужой", "active"),
}


def _keys(client_id: str) -> str:
    return f"client_id: {client_id}\nclient_secret: {SECRET}"


def _message(cmid: int, text: str = "", **extra: object) -> ChatMessage:
    values: dict[str, object] = {"outgoing": False, "reply_cmid": None, "documents": ()}
    return ChatMessage(cmid=cmid, text=text, **(values | extra))  # type: ignore[arg-type]


class _Vk:
    """Поддельный ВКонтакте: чат, файлы и выпуск токенов."""

    def __init__(self) -> None:
        self.chat: list[ChatMessage] = []
        self.sent: list[tuple[int, str, int]] = []
        self.files: dict[str, bytes] = {}
        self.oauth_error: Exception | None = None
        self.identity_error: Exception | None = None
        self.read_error: Exception | None = None


@pytest.fixture(autouse=True)
def vk(monkeypatch: pytest.MonkeyPatch) -> _Vk:
    fake = _Vk()

    async def issue(client_id: str, secret: str) -> VkOAuthToken:
        if fake.oauth_error:
            raise fake.oauth_error
        return VkOAuthToken(
            access_token=SecretStr(client_id),
            refresh_token=SecretStr("refresh"),
            expires_at=datetime.now(UTC) + timedelta(hours=24),
        )

    async def identity(token: str) -> VkIdentity:
        if fake.identity_error:
            raise fake.identity_error
        return CABINETS[token]

    async def balance(token: str) -> str | None:
        return "150.00"

    async def send(token: str, peer_id: int, text: str, random_id: int) -> int:
        fake.sent.append((peer_id, text, random_id))
        return 50

    async def fetch(token: str, peer_id: int, cmid: int) -> list[ChatMessage]:
        if fake.read_error:
            raise fake.read_error
        return [message for message in fake.chat if message.cmid > cmid]

    async def download(url: str, max_bytes: int) -> bytes:
        return fake.files[url]

    async def community(token: str) -> CommunityIdentity:
        return CommunityIdentity("5", "club5", "Сообщество")

    async def conversations(token: str) -> list[Conversation]:
        return [Conversation(PEER, "kotbot", 40)]

    monkeypatch.setattr(kr, "request_own_account_token", issue)
    monkeypatch.setattr(kr, "fetch_identity", identity)
    monkeypatch.setattr(kr, "send_message", send)
    monkeypatch.setattr(kr, "fetch_messages_after", fetch)
    monkeypatch.setattr(kr, "download_document", download)
    monkeypatch.setattr(kr, "fetch_own_community", community)
    monkeypatch.setattr(kr, "list_conversations", conversations)
    monkeypatch.setattr(ad_accounts, "fetch_balance", balance)
    return fake


def _run(scenario: Callable[[AsyncSession], Awaitable[T]]) -> T:
    async def main() -> T:
        engine = create_async_engine(
            "sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
        )
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            session.add(Account(id=1, name="one"))
            session.add(Account(id=2, name="two"))
            for number, name in ((100, "Клиент А"), (101, "Клиент Б")):
                session.add(Client(id=number, account_id=1, full_name=name))
                session.add(
                    Brief(
                        id=number, account_id=1, client_id=number, variant="individual", payload={}
                    )
                )
            await session.commit()
            result = await scenario(session)
            await session.commit()
        await engine.dispose()
        return result

    return asyncio.run(main())


async def _connect_chat(session: AsyncSession) -> None:
    await kr.save_chat_token(session, 1, "community-token", settings=CFG)
    await kr.choose_chat(session, 1, PEER, settings=CFG)


async def _sent(session: AsyncSession, brief_id: int, ref: str) -> int:
    request = await kr.create_request(session, 1, brief_id, ref)
    await kr.mark_sent(session, 1, request.id)
    return request.id


async def _status(session: AsyncSession, request_id: int) -> str:
    row = await lock_key_request(session, 1, request_id)
    assert row is not None
    return row.status


# --- номер кабинета ------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "identity", "expected"),
    [
        ("#aaa1@agency_client", CABINETS[ID_A], True),
        ("AAA1", CABINETS[ID_A], True),
        (" 111 ", CABINETS[ID_A], True),
        ("aaa1@agency_client", CABINETS[ID_A], True),
        ("  #AAA1@Agency_Client ", CABINETS[ID_A], True),
        ("№111", CABINETS[ID_A], True),
        ("aaa1", VkIdentity("111", "AAA1@agency_client", "Кабинет А", "active"), True),
        ("111", VkIdentity("111", None, "Кабинет А", "active"), True),
        ("#vkads_111@vk@777", CABINETS[ID_A], True),
        ("#VKADS_111@vk@777", CABINETS[ID_A], True),
        # Второй номер — владелец кабинета, а не сам кабинет.
        ("#vkads_111@vk@777", VkIdentity("777", None, "Владелец", "active"), False),
        ("111_222", VkIdentity("222", None, "Чужой", "active"), False),
        ("1111", CABINETS[ID_A], False),
        ("bbb2@agency_client", CABINETS[ID_A], False),
    ],
)
def test_cabinet_is_matched_exactly(raw: str, identity: VkIdentity, expected: bool) -> None:
    assert kr.matches_cabinet(kr.normalize_cabinet_ref(raw), identity) is expected


@pytest.mark.parametrize("raw", ["", "#", "кабинет Ивана 5", "abc", "1" * 200])
def test_wrong_cabinet_number_is_refused(raw: str) -> None:
    with pytest.raises(kr.InvalidCabinetRef):
        kr.normalize_cabinet_ref(raw)


# --- отправка --------------------------------------------------------------------


def test_message_has_cabinet_only_and_is_sent_once(vk: _Vk) -> None:
    async def scenario(session: AsyncSession) -> None:
        await _connect_chat(session)
        request = await kr.create_request(session, 1, 100, "aaa1@agency_client")
        assert (request.status, request.channel) == ("draft", "vk_chat")
        await kr.send_request(session, 1, request.id, settings=CFG)
        again = await kr.send_request(session, 1, request.id, settings=CFG)
        assert again.status == "sent"
        assert len(vk.sent) == 1
        peer, text, _ = vk.sent[0]
        assert peer == PEER
        assert "aaa1@agency_client" in text
        assert "Клиент" not in text

    _run(scenario)


def test_failed_sending_keeps_draft_with_the_same_random_id(
    vk: _Vk, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario(session: AsyncSession) -> None:
        await _connect_chat(session)
        request = await kr.create_request(session, 1, 100, "111")
        ids: list[int] = []

        async def broken(token: str, peer_id: int, text: str, random_id: int) -> int:
            ids.append(random_id)
            raise VkMessagesUnavailable("timeout")

        monkeypatch.setattr(kr, "send_message", broken)
        for _ in range(2):
            with pytest.raises(VkMessagesUnavailable):
                await kr.send_request(session, 1, request.id, settings=CFG)
        assert await _status(session, request.id) == "draft"
        assert ids[0] == ids[1]

    _run(scenario)


def test_manual_mode_without_chat() -> None:
    async def scenario(session: AsyncSession) -> None:
        request = await kr.create_request(session, 1, 100, "111")
        assert request.channel == "manual"
        with pytest.raises(kr.ChatNotConnected):
            await kr.send_request(session, 1, request.id, settings=CFG)
        assert (await kr.mark_sent(session, 1, request.id)).status == "sent"

    _run(scenario)


def test_duplicate_and_foreign_requests() -> None:
    async def scenario(session: AsyncSession) -> None:
        request = await kr.create_request(session, 1, 100, "AAA1")
        with pytest.raises(kr.DuplicateKeyRequest):
            await kr.create_request(session, 1, 101, "#aaa1")
        with pytest.raises(kr.KeyRequestNotFound):
            await kr.create_request(session, 2, 100, "111")
        with pytest.raises(kr.KeyRequestNotFound):
            await kr.mark_sent(session, 2, request.id)

    _run(scenario)


# --- ручной приём ----------------------------------------------------------------


def test_keys_connect_cabinet_to_the_client() -> None:
    async def scenario(session: AsyncSession) -> None:
        request_id = await _sent(session, 100, "111")
        done = await kr.submit_credentials(session, 1, request_id, text=_keys(ID_A), settings=CFG)
        assert done.status == "done"
        (cabinet,) = await list_ad_accounts(session, 1)
        assert (cabinet.id, cabinet.client_id, cabinet.external_id) == (
            done.ad_account_id,
            100,
            "111",
        )
        assert SECRET not in f"{cabinet.oauth_client_secret_encrypted}{done}"

    _run(scenario)


def test_foreign_cabinet_waits_for_confirmation() -> None:
    async def scenario(session: AsyncSession) -> None:
        request_id = await _sent(session, 100, "111")
        held = await kr.submit_credentials(session, 1, request_id, text=_keys(ID_X), settings=CFG)
        assert (held.status, held.found_external_id) == ("review", "999")
        assert await list_ad_accounts(session, 1) == []
        row = await lock_key_request(session, 1, request_id)
        assert row is not None and row.credentials_encrypted
        assert SECRET not in row.credentials_encrypted

        done = await kr.confirm_review(session, 1, request_id, "999", settings=CFG)
        assert done.status == "done"
        assert row.credentials_encrypted is None
        assert len(await list_ad_accounts(session, 1)) == 1

    _run(scenario)


def test_rejected_review_erases_keys_and_keeps_waiting() -> None:
    async def scenario(session: AsyncSession) -> None:
        request_id = await _sent(session, 100, "111")
        await kr.submit_credentials(session, 1, request_id, text=_keys(ID_X), settings=CFG)
        assert (await kr.reject_review(session, 1, request_id)).status == "sent"
        row = await lock_key_request(session, 1, request_id)
        assert row is not None and row.credentials_encrypted is None
        with pytest.raises(kr.WrongStatus):
            await kr.confirm_review(session, 1, request_id, "999", settings=CFG)

    _run(scenario)


def test_confirmation_applies_only_to_the_cabinet_shown() -> None:
    """Кнопка под старым сообщением не должна подключить кабинет, пришедший позже."""

    async def scenario(session: AsyncSession) -> None:
        request_id = await _sent(session, 100, "333")
        await kr.submit_credentials(session, 1, request_id, text=_keys(ID_X), settings=CFG)
        held = await kr.submit_credentials(session, 1, request_id, text=_keys(ID_B), settings=CFG)
        assert held.found_external_id == "222"
        with pytest.raises(kr.WrongStatus):
            await kr.confirm_review(session, 1, request_id, "999", settings=CFG)
        assert await list_ad_accounts(session, 1) == []
        assert await _status(session, request_id) == "review"

    _run(scenario)


def test_right_pair_is_chosen_from_several() -> None:
    async def scenario(session: AsyncSession) -> None:
        request_id = await _sent(session, 101, "222")
        text = f"{_keys(ID_X)}\n{_keys(ID_B)}"
        done = await kr.submit_credentials(session, 1, request_id, text=text, settings=CFG)
        assert (done.status, done.found_external_id) == ("done", "222")

    _run(scenario)


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (VkOAuthInvalidCredentials("x"), kr.REJECTED_BAD_KEYS),
        (VkOAuthTokenLimit("x"), kr.REJECTED_TOKEN_LIMIT),
    ],
)
def test_bad_keys_are_explained(vk: _Vk, error: Exception, reason: str) -> None:
    async def scenario(session: AsyncSession) -> None:
        request_id = await _sent(session, 100, "111")
        vk.oauth_error = error
        with pytest.raises(kr.KeysRejected) as rejected:
            await kr.submit_credentials(session, 1, request_id, text=_keys(ID_A), settings=CFG)
        assert rejected.value.reason == reason
        assert await _status(session, request_id) == "sent"

    _run(scenario)


# --- опрос чата ------------------------------------------------------------------


def test_file_from_chat_connects_the_cabinet(vk: _Vk) -> None:
    async def scenario(session: AsyncSession) -> None:
        await _connect_chat(session)
        await _sent(session, 100, "111")
        vk.files["https://vk.com/doc"] = _keys(ID_A).encode()
        document = ChatDocument("ключи.txt", "https://vk.com/doc", 10)
        vk.chat = [
            _message(39, _keys(ID_X)),  # до подключения чата — не разбираем
            _message(50, "наш запрос", outgoing=True),
            _message(51, documents=(document,)),
        ]
        report = await kr.poll(session, 1, settings=CFG)
        assert (report.connected, report.error) == (1, None)
        (notice,) = report.notices
        assert "Клиент А" in notice and "№100" in notice and "150.00" in notice
        assert SECRET not in notice
        assert (await kr.poll(session, 1, settings=CFG)).messages == 0

    _run(scenario)


def test_two_requests_get_their_own_keys(vk: _Vk) -> None:
    async def scenario(session: AsyncSession) -> None:
        await _connect_chat(session)
        await _sent(session, 100, "111")
        await _sent(session, 101, "222")
        vk.chat = [_message(51, _keys(ID_B)), _message(52, _keys(ID_A))]
        assert (await kr.poll(session, 1, settings=CFG)).connected == 2
        owners = {row.external_id: row.client_id for row in await list_ad_accounts(session, 1)}
        assert owners == {"111": 100, "222": 101}

    _run(scenario)


def test_unknown_keys_with_several_requests_connect_nothing(vk: _Vk) -> None:
    async def scenario(session: AsyncSession) -> None:
        await _connect_chat(session)
        first = await _sent(session, 100, "111")
        second = await _sent(session, 101, "222")
        vk.chat = [_message(51, _keys(ID_X))]
        report = await kr.poll(session, 1, settings=CFG)
        assert (report.connected, report.review) == (0, 0)
        assert "непонятно" in report.notices[0]
        assert {await _status(session, first), await _status(session, second)} == {"sent"}
        assert await list_ad_accounts(session, 1) == []

    _run(scenario)


def test_reply_points_to_the_request_but_needs_confirmation(vk: _Vk) -> None:
    async def scenario(session: AsyncSession) -> None:
        await _connect_chat(session)
        other = await _sent(session, 101, "222")
        request = await kr.create_request(session, 1, 100, "111")
        await kr.send_request(session, 1, request.id, settings=CFG)
        vk.chat = [_message(51, _keys(ID_X), reply_cmid=50)]
        assert (await kr.poll(session, 1, settings=CFG)).review == 1
        assert await _status(session, request.id) == "review"
        assert await _status(session, other) == "sent"

    _run(scenario)


def test_same_pair_in_text_and_file_is_one_cabinet(vk: _Vk) -> None:
    """Повтор не должен занять второй, чужой запрос."""

    async def scenario(session: AsyncSession) -> None:
        await _connect_chat(session)
        await _sent(session, 100, "111")
        other = await _sent(session, 101, "222")
        vk.files["https://vk.com/doc"] = _keys(ID_A).encode()
        document = ChatDocument("k.txt", "https://vk.com/doc", 10)
        vk.chat = [_message(51, _keys(ID_A), documents=(document,))]
        report = await kr.poll(session, 1, settings=CFG)
        assert (report.connected, report.review, len(report.notices)) == (1, 0, 1)
        assert await _status(session, other) == "sent"

    _run(scenario)


def test_matching_pair_wins_over_a_foreign_one_listed_first(vk: _Vk) -> None:
    async def scenario(session: AsyncSession) -> None:
        await _connect_chat(session)
        request_id = await _sent(session, 100, "111")
        vk.chat = [_message(51, f"{_keys(ID_X)}\n{_keys(ID_A)}")]
        assert (await kr.poll(session, 1, settings=CFG)).connected == 1
        assert await _status(session, request_id) == "done"
        (cabinet,) = await list_ad_accounts(session, 1)
        assert cabinet.external_id == "111"

    _run(scenario)


def test_endless_vk_failure_is_reported_and_skipped(vk: _Vk) -> None:
    """Каждая попытка выпускает токен, а лимит VK — пять."""

    async def scenario(session: AsyncSession) -> None:
        await _connect_chat(session)
        await _sent(session, 100, "111")
        vk.chat = [_message(51, _keys(ID_A))]
        vk.identity_error = VkUnreachableError("timeout")
        reports = [await kr.poll(session, 1, settings=CFG) for _ in range(5)]
        assert [len(report.notices) for report in reports] == [0, 0, 0, 1, 0]
        assert "пришлите их через /keys" in reports[3].notices[0]

    _run(scenario)


def test_changed_encryption_key_does_not_stop_reminders() -> None:
    async def scenario(session: AsyncSession) -> None:
        await _connect_chat(session)
        await _sent(session, 100, "111")
        other = Settings(
            _env_file=None, vk_ads_secret_key=SecretStr(Fernet.generate_key().decode())
        )
        later = datetime.now(UTC) + timedelta(hours=25)
        report = await kr.poll(session, 1, now=later, settings=other)
        assert (report.error, report.reminded) == ("encryption_key_missing", 1)

    _run(scenario)


def test_rejecting_keys_of_an_unsent_request_keeps_it_unsent() -> None:
    async def scenario(session: AsyncSession) -> None:
        request = await kr.create_request(session, 1, 100, "111")
        await kr.submit_credentials(session, 1, request.id, text=_keys(ID_X), settings=CFG)
        assert (await kr.reject_review(session, 1, request.id)).status == "draft"

    _run(scenario)


def test_token_without_pair_warns_that_access_is_temporary() -> None:
    async def scenario(session: AsyncSession) -> None:
        request_id = await _sent(session, 100, "111")
        text = f'{{"access_token": "{ID_A}"}}'
        done = await kr.submit_credentials(session, 1, request_id, text=text, settings=CFG)
        assert done.status == "done"
        assert done.last_error is not None and "без пары" in done.last_error

    _run(scenario)


def test_vk_outage_does_not_lose_the_message(vk: _Vk) -> None:
    async def scenario(session: AsyncSession) -> None:
        await _connect_chat(session)
        request_id = await _sent(session, 100, "111")
        vk.chat = [_message(51, "минуту"), _message(52, _keys(ID_A))]
        vk.identity_error = VkUnreachableError("timeout")
        report = await kr.poll(session, 1, settings=CFG)
        assert (report.error, report.connected) == ("vk_unavailable", 0)
        await session.commit()
        vk.identity_error = None
        report = await kr.poll(session, 1, settings=CFG)
        assert (report.messages, report.connected) == (1, 1)
        assert await _status(session, request_id) == "done"

    _run(scenario)


def test_unexpected_failure_skips_one_message_only(vk: _Vk) -> None:
    async def scenario(session: AsyncSession) -> None:
        await _connect_chat(session)
        await _sent(session, 100, "111")
        broken = ChatDocument("x.txt", "https://vk.com/missing", 1)  # KeyError в подделке
        vk.chat = [_message(51, documents=(broken,)), _message(52, _keys(ID_A))]
        report = await kr.poll(session, 1, settings=CFG)
        assert report.connected == 1
        assert "Не получилось разобрать" in report.notices[0]

    _run(scenario)


def test_plain_answer_is_shown_without_secrets(vk: _Vk) -> None:
    async def scenario(session: AsyncSession) -> None:
        await _connect_chat(session)
        await _sent(session, 100, "111")
        vk.chat = [_message(51, f"Уточните кабинет. Старый код {SECRET}")]
        (notice,) = (await kr.poll(session, 1, settings=CFG)).notices
        assert "Уточните кабинет" in notice
        assert SECRET not in notice

    _run(scenario)


def test_chatter_without_requests_is_ignored(vk: _Vk) -> None:
    async def scenario(session: AsyncSession) -> None:
        await _connect_chat(session)
        vk.chat = [_message(51, "привет")]
        report = await kr.poll(session, 1, settings=CFG)
        assert report.notices == []
        chat = await get_kotbot_chat(session, 1)
        assert chat is not None and chat.last_seen_cmid == 51

    _run(scenario)


def test_lost_chat_is_reported_once(vk: _Vk) -> None:
    async def scenario(session: AsyncSession) -> None:
        await _connect_chat(session)
        vk.read_error = VkMessagesRejected(917, "no access")
        first = await kr.poll(session, 1, settings=CFG)
        second = await kr.poll(session, 1, settings=CFG)
        assert len(first.notices) == 1 and second.notices == []
        assert first.error == second.error == "chat_rejected"

    _run(scenario)


def test_reminder_once_a_day_even_without_chat() -> None:
    async def scenario(session: AsyncSession) -> None:
        await _sent(session, 100, "111")
        await kr.create_request(session, 1, 101, "222")  # черновик — не напоминаем
        now = datetime.now(UTC)
        reminded = [
            (await kr.poll(session, 1, now=now + timedelta(hours=hours), settings=CFG)).reminded
            for hours in (23, 25, 30, 50)
        ]
        assert reminded == [0, 1, 0, 1]

    _run(scenario)


def test_disconnected_chat_forgets_the_token() -> None:
    async def scenario(session: AsyncSession) -> None:
        await _connect_chat(session)
        chat = await get_kotbot_chat(session, 1)
        assert chat is not None and "community-token" not in (chat.token_encrypted or "")
        await kr.disconnect_chat(session, 1)
        assert await kr.get_chat(session, 1) is None

    _run(scenario)
