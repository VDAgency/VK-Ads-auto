"""API запросов ключей: путь до готового кабинета и запуска, коды отказов, без утечек."""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import urlsplit

import httpx
import pytest
import services.ad_accounts as ad_accounts
import services.key_requests as kr
from config.settings import Settings
from core.api.v1 import key_requests as endpoint
from core.app import create_app
from cryptography.fernet import Fernet
from db.base import Base
from db.models import Account, Brief, Client, KeyRequest, KotbotChat
from db.session import get_session
from httpx import ASGITransport, AsyncClient
from integrations import vk_messages
from integrations.vk_community import CommunityIdentity, VkCommunityUnreachable
from integrations.vk_messages import ChatMessage, Conversation, VkMessagesUnavailable
from integrations.vk_oauth import VkOAuthInvalidCredentials, VkOAuthToken
from pydantic import SecretStr
from services.secret_box import SecretBox
from services.vk_identity import VkIdentity
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

T = TypeVar("T")
URL = "/api/v1/key-requests"
CLIENT_ID, SECRET = "keyA1234567890aa", "S3cretFake" * 5
KEYS = f"client_id: {CLIENT_ID}\nclient_secret: {SECRET}"
CFG = Settings(_env_file=None, vk_ads_secret_key=SecretStr(Fernet.generate_key().decode()))


@pytest.fixture(autouse=True)
def notices(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    sent: list[str] = []

    async def issue(client_id: str, secret: str) -> VkOAuthToken:
        return VkOAuthToken(
            SecretStr("issued-access-token"),
            SecretStr("issued-refresh"),
            datetime.now(UTC) + timedelta(hours=24),
        )

    async def identity(token: str) -> VkIdentity:
        return VkIdentity("111", "aaa1@agency_client", "Кабинет А", "active")

    async def balance(token: str) -> None:
        return None

    async def community(token: str) -> CommunityIdentity:
        return CommunityIdentity("5", "club5", "Сообщество")

    async def conversations(token: str) -> list[Conversation]:
        return [Conversation(77, "kotbot", 1)]

    async def send(token: str, peer_id: int, text: str, random_id: int) -> int:
        return 2

    async def fetch(token: str, peer_id: int, cmid: int) -> list[ChatMessage]:
        return [ChatMessage(3, KEYS, False, 2, ())] if cmid < 3 else []

    async def notify(text: str, buttons: Any = ()) -> None:
        sent.append(text)

    monkeypatch.setattr(kr, "request_own_account_token", issue)
    monkeypatch.setattr(kr, "fetch_identity", identity)
    monkeypatch.setattr(kr, "fetch_own_community", community)
    monkeypatch.setattr(kr, "list_conversations", conversations)
    monkeypatch.setattr(kr, "send_message", send)
    monkeypatch.setattr(kr, "fetch_messages_after", fetch)
    monkeypatch.setattr(kr, "get_settings", lambda: CFG)
    monkeypatch.setattr(ad_accounts, "get_settings", lambda: CFG)
    monkeypatch.setattr(ad_accounts, "fetch_balance", balance)
    monkeypatch.setattr(endpoint, "notify_operator", notify)
    return sent


def _run(scenario: Callable[[AsyncClient, AsyncSession], Awaitable[T]]) -> T:
    async def main() -> T:
        engine = create_async_engine(
            "sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
        )
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        maker = async_sessionmaker(engine, expire_on_commit=False)
        async with maker() as session:
            session.add(Account(id=1, name="default"))
            session.add(Client(id=100, account_id=1, full_name="Клиент А"))
            session.add(Brief(id=7, account_id=1, client_id=100, variant="individual", payload={}))
            await session.commit()

        async def _override() -> Any:
            async with maker() as session:
                yield session

        app = create_app()
        app.dependency_overrides[get_session] = _override
        async with (
            AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
            maker() as session,
        ):
            result = await scenario(client, session)
        await engine.dispose()
        return result

    return asyncio.run(main())


async def _create(client: AsyncClient) -> int:
    response = await client.post(URL, json={"brief_id": 7, "cabinet_ref": "#aaa1@agency_client"})
    assert response.status_code == 201
    return int(response.json()["id"])


def test_automatic_chain_ends_with_a_cabinet_ready_to_launch(notices: list[str]) -> None:
    """Чат подключён → запрос отправлен → опрос нашёл ключи → кабинет доступен брифу клиента."""

    async def scenario(client: AsyncClient, session: AsyncSession) -> None:
        chats = await client.put(f"{URL}/chat", json={"token": "community-token"})
        assert chats.json() == {"items": [{"peer_id": 77, "title": "kotbot"}]}
        assert (await client.put(f"{URL}/chat/peer", json={"peer_id": 77})).status_code == 200
        request_id = await _create(client)
        sent = await client.post(f"{URL}/{request_id}/send")
        assert sent.json()["status"] == "sent"

        polled = await client.post(f"{URL}/poll")
        assert polled.json()["connected"] == 1
        assert len(notices) == 1 and "Дальше проверьте анкету" in notices[0]

        cabinets = await client.get("/api/v1/ad-accounts", params={"client_id": 100})
        (cabinet,) = cabinets.json()["items"]
        assert cabinet["client_id"] == 100 and cabinet["is_usable"]
        token = await ad_accounts.resolve_token(session, 1, cabinet["id"], settings=CFG)
        assert token.get_secret_value() == "issued-access-token"
        listing = await client.get(URL)
        assert [(i["brief_id"], i["status"]) for i in listing.json()["items"]] == [(7, "done")]
        for response in (chats, sent, polled, cabinets, listing):
            assert SECRET not in response.text
            assert "community-token" not in response.text
        assert SECRET not in notices[0]

    _run(scenario)


def test_manual_chain_with_a_file() -> None:
    async def scenario(client: AsyncClient, _: AsyncSession) -> None:
        request_id = await _create(client)
        assert (await client.post(f"{URL}/{request_id}/send")).json()["detail"] == (
            "chat_not_connected"
        )
        await client.post(f"{URL}/{request_id}/sent")
        body = {"file_b64": base64.b64encode(KEYS.encode()).decode(), "filename": "k.txt"}
        response = await client.post(f"{URL}/{request_id}/credentials", json=body)
        assert response.json()["status"] == "done"
        assert SECRET not in response.text

    _run(scenario)


@pytest.mark.parametrize(
    ("body", "detail"),
    [
        ({"text": "привет"}, "keys_not_found"),
        ({"file_b64": "%%%", "filename": "k.txt"}, "unsupported_file"),
        ({"file_b64": "JVBERi0=", "filename": "k.pdf"}, "unsupported_file"),
    ],
)
def test_unreadable_keys(body: dict[str, str], detail: str) -> None:
    async def scenario(client: AsyncClient, _: AsyncSession) -> None:
        request_id = await _create(client)
        response = await client.post(f"{URL}/{request_id}/credentials", json=body)
        assert (response.status_code, response.json()["detail"]) == (422, detail)

    _run(scenario)


def test_error_codes(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fail_issue(client_id: str, secret: str) -> VkOAuthToken:
        raise VkOAuthInvalidCredentials("no")

    async def fail_community(token: str) -> CommunityIdentity:
        raise VkCommunityUnreachable("no")

    async def fail_send(*_: object) -> int:
        raise VkMessagesUnavailable("timeout")

    async def scenario(client: AsyncClient, _: AsyncSession) -> None:
        bad_ref = await client.post(URL, json={"brief_id": 7, "cabinet_ref": "кабинет"})
        assert (bad_ref.status_code, bad_ref.json()["detail"]) == (422, "invalid_cabinet_ref")
        no_brief = await client.post(URL, json={"brief_id": 8, "cabinet_ref": "111"})
        assert no_brief.status_code == 404
        await client.put(f"{URL}/chat", json={"token": "community-token"})
        await client.put(f"{URL}/chat/peer", json={"peer_id": 77})
        request_id = await _create(client)
        again = await client.post(URL, json={"brief_id": 7, "cabinet_ref": "aaa1@agency_client"})
        assert (again.status_code, again.json()["detail"]) == (409, "duplicate_request")
        early = await client.post(f"{URL}/{request_id}/confirm", json={"external_id": "999"})
        assert (early.status_code, early.json()["detail"]) == (409, "wrong_status")

        monkeypatch.setattr(kr, "send_message", fail_send)
        assert (await client.post(f"{URL}/{request_id}/send")).status_code == 503
        monkeypatch.setattr(kr, "request_own_account_token", fail_issue)
        keys = await client.post(f"{URL}/{request_id}/credentials", json={"text": KEYS})
        assert (keys.status_code, keys.json()["detail"]) == (422, "bad_keys")
        monkeypatch.setattr(kr, "fetch_own_community", fail_community)
        chat = await client.put(f"{URL}/chat", json={"token": "wrong-token"})
        assert (chat.status_code, chat.json()["detail"]) == (422, "community_unreachable")
        assert (await client.get(URL)).json()["chat"]["peer_title"] == "kotbot"
        assert (await client.post(f"{URL}/{request_id}/cancel")).json()["status"] == "cancelled"
        assert (await client.delete(f"{URL}/chat")).status_code == 204

    _run(scenario)


@pytest.mark.parametrize("token_saved", [False, True], ids=["no-chat", "chat-not-chosen"])
def test_nothing_leaves_the_server_until_the_chat_is_chosen(
    token_saved: bool, notices: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Пока оператор не выбрал беседу, ни кнопка, ни воркфлоу n8n во ВКонтакте не ходят."""
    outside: list[str] = []

    async def trap(self: object, request: httpx.Request) -> httpx.Response:
        outside.append(str(request.url))
        raise httpx.ConnectError("network is closed in this test")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", trap)
    # Настоящие функции вместо подделок фикстуры: иначе вызов в сеть не был бы виден.
    monkeypatch.setattr(kr, "send_message", vk_messages.send_message)
    monkeypatch.setattr(kr, "fetch_messages_after", vk_messages.fetch_messages_after)
    monkeypatch.setattr(kr, "list_conversations", vk_messages.list_conversations)

    workflow = json.loads(
        (Path(__file__).parent.parent / "n8n/workflows/key_requests_poll.json").read_text("utf-8")
    )
    (call,) = [
        node["parameters"]
        for node in workflow["nodes"]
        if node["type"] == "n8n-nodes-base.httpRequest"
    ]
    target = urlsplit(call["url"])
    assert target.netloc == "api:8000"

    async def scenario(client: AsyncClient, session: AsyncSession) -> None:
        if token_saved:
            box = SecretBox(CFG.vk_ads_secret_key.get_secret_value())
            session.add(
                KotbotChat(
                    account_id=1,
                    token_encrypted=box.encrypt("community-token"),
                    community_id="5",
                    community_name="Сообщество",
                )
            )
            await session.commit()
        request_id = await _create(client)
        refused = await client.post(f"{URL}/{request_id}/send")
        assert (refused.status_code, refused.json()["detail"]) == (409, "chat_not_connected")
        await client.post(f"{URL}/{request_id}/sent")
        row = await session.get_one(KeyRequest, request_id)
        row.sent_at = datetime.now(UTC) - timedelta(hours=30)
        await session.commit()

        polled = await client.request(call["method"], target.path)
        assert polled.json() == {
            "messages": 0,
            "connected": 0,
            "review": 0,
            "reminded": 1,
            "error": None,
        }

    _run(scenario)
    assert outside == []
    assert len(notices) == 1 and "больше суток" in notices[0]
