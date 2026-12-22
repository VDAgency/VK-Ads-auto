"""Клиент сообщений сообщества: формат запросов, разбор ответов, скачивание файлов."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest
from integrations.vk_messages import (
    DocumentRefused,
    VkMessagesRejected,
    VkMessagesUnavailable,
    download_document,
    fetch_messages_after,
    list_conversations,
    send_message,
)

TOKEN = "community-token"
PEER = 2000000007


def _client(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _replies(payload: Any) -> httpx.AsyncClient:
    return _client(lambda _: httpx.Response(200, json=payload))


def test_send_passes_token_in_header_and_returns_cmid() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200, json={"response": [{"peer_id": PEER, "conversation_message_id": 42}]}
        )

    assert asyncio.run(send_message(TOKEN, PEER, "текст", 77, client=_client(handler))) == 42
    form = parse_qs(seen[0].content.decode())
    assert form["peer_ids"] == [str(PEER)]
    assert form["random_id"] == ["77"]
    assert TOKEN not in seen[0].content.decode() + str(seen[0].url)
    assert seen[0].headers["Authorization"] == f"Bearer {TOKEN}"


def test_send_error_for_this_chat_is_not_a_success() -> None:
    """С `peer_ids` VK кладёт отказ внутрь успешного ответа."""
    body = {"response": [{"peer_id": PEER, "error": {"code": 917, "description": "no access"}}]}
    with pytest.raises(VkMessagesRejected) as error:
        asyncio.run(send_message(TOKEN, PEER, "текст", 1, client=_replies(body)))
    assert error.value.code == 917


@pytest.mark.parametrize(
    ("code", "expected"), [(6, VkMessagesUnavailable), (27, VkMessagesRejected)]
)
def test_temporary_and_final_errors_differ(code: int, expected: type[Exception]) -> None:
    body = {"error": {"error_code": code, "error_msg": "x"}}
    with pytest.raises(expected):
        asyncio.run(fetch_messages_after(TOKEN, PEER, 0, client=_replies(body)))


def test_messages_are_sorted_and_files_found_in_forwards() -> None:
    doc = {
        "type": "doc",
        "doc": {"title": "ключи", "ext": "docx", "size": 10, "url": "https://vk.com/d"},
    }
    items = [
        {
            "conversation_message_id": 12,
            "text": "вот",
            "reply_message": {"conversation_message_id": 10},
            "fwd_messages": [{"text": "внутри", "attachments": [doc]}],
        },
        {"conversation_message_id": 11, "text": "наше", "out": 1},
        {"conversation_message_id": 10, "text": "старое"},
    ]
    found = asyncio.run(
        fetch_messages_after(TOKEN, PEER, 10, client=_replies({"response": {"items": items}}))
    )
    assert [message.cmid for message in found] == [11, 12]
    assert found[0].outgoing
    assert found[1].reply_cmid == 10
    assert found[1].text == "вот\nвнутри"
    assert found[1].documents[0].title == "ключи.docx"


def test_conversations_have_readable_titles() -> None:
    body = {
        "response": {
            "items": [
                {
                    "conversation": {"peer": {"id": PEER}, "chat_settings": {"title": "kotbot"}},
                    "last_message": {"conversation_message_id": 5},
                },
                {"conversation": {"peer": {"id": 33}}, "last_message": {}},
            ],
            "profiles": [{"id": 33, "first_name": "Имя", "last_name": "Фамилия"}],
        }
    }
    chats = asyncio.run(list_conversations(TOKEN, client=_replies(body)))
    assert [(c.peer_id, c.title, c.last_cmid) for c in chats] == [
        (PEER, "kotbot", 5),
        (33, "Имя Фамилия", 0),
    ]


def test_download_follows_redirect_inside_vk() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert "authorization" not in request.headers
        if request.url.host == "vk.com":
            return httpx.Response(302, headers={"location": "https://psv4.userapi.com/f.docx"})
        return httpx.Response(200, content=b"data")

    assert asyncio.run(download_document("https://vk.com/doc1", 10, client=_client(handler))) == (
        b"data"
    )


@pytest.mark.parametrize(
    "target",
    [
        "http://vk.com/doc",
        "https://evil.example/doc",
        "https://vk.com.evil.example/doc",
        "https://notvk.com/doc",
        "https://vk.com:8443/doc",
        "https://api:8000/api/v1/briefs",
    ],
)
def test_foreign_address_is_refused_even_after_redirect(target: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://vk.com/start", "ушли на чужой адрес"
        return httpx.Response(302, headers={"location": target})

    with pytest.raises(DocumentRefused):
        asyncio.run(download_document("https://vk.com/start", 10, client=_client(handler)))


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (httpx.Response(200, content=b"x" * 11), DocumentRefused),
        (httpx.Response(404), DocumentRefused),
        (httpx.Response(502), VkMessagesUnavailable),
    ],
)
def test_download_failures(response: httpx.Response, expected: type[Exception]) -> None:
    with pytest.raises(expected):
        asyncio.run(download_document("https://vk.com/d", 10, client=_client(lambda _: response)))
