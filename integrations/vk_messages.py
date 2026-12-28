"""Сообщения ВКонтакте от имени сообщества (spec 2026-12-22 §3-4).

Официальный путь: `messages.*` с ключом доступа СООБЩЕСТВА. Ключу пользователя
право `messages` новым приложениям VK не выдаёт, поэтому в чат с kotbot пишет бот
сообщества оператора, добавленный в беседу.

Историю беседы (`messages.getHistory`) сообществу читать нельзя, поэтому новые
сообщения берём по порядковым номерам: `messages.getByConversationMessageId`.

Документация: dev.vk.ru/ru/method/messages.send и соседние. Живым вызовом чтение
файлов из беседы пока не проверено.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlsplit

import httpx

from integrations.vk_community import API_VERSION, BASE_URL

_TIMEOUT = 20.0
# Предел VK на число номеров в одном запросе.
WINDOW = 100
_MAX_REDIRECTS = 5
# Файлы отдают домены VK; на другие адреса сервер ходить не должен (SSRF).
_FILE_HOSTS = ("vk.com", "vk.ru", "userapi.com", "vkuser.net")
# Коды, после которых имеет смысл просто повторить позже.
_TRANSIENT_CODES = frozenset({1, 6, 9, 10})


class VkMessagesError(Exception):
    """Базовая ошибка работы с сообщениями."""


class VkMessagesUnavailable(VkMessagesError):
    """VK временно не отвечает — повторить позже."""


class VkMessagesRejected(VkMessagesError):
    """VK отказал по существу: ключ отозван, бот удалён из чата, нет права."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(f"VK error {code}: {message}")
        self.code = code


class DocumentRefused(VkMessagesError):
    """Файл не скачать: чужой адрес, слишком большой или уже недоступен."""


@dataclass(frozen=True, slots=True)
class ChatDocument:
    """Файл, приложенный к сообщению."""

    title: str
    url: str
    size: int


@dataclass(frozen=True, slots=True)
class ChatMessage:
    """Сообщение чата. `cmid` — порядковый номер внутри этого чата."""

    cmid: int
    text: str
    outgoing: bool
    reply_cmid: int | None
    documents: tuple[ChatDocument, ...]


@dataclass(frozen=True, slots=True)
class Conversation:
    """Чат, доступный сообществу."""

    peer_id: int
    title: str
    last_cmid: int


async def _call(
    method: str,
    params: dict[str, str],
    token: str,
    *,
    client: httpx.AsyncClient | None = None,
) -> Any:
    """Вызвать метод и вернуть `response`. Ключ уходит только в заголовке."""
    owned = client is None
    http = client or httpx.AsyncClient(timeout=_TIMEOUT)
    try:
        response = await http.post(
            f"{BASE_URL}/{method}",
            data={**params, "v": API_VERSION},
            headers={"Authorization": f"Bearer {token}"},
        )
    except httpx.HTTPError as exc:
        raise VkMessagesUnavailable(f"VK request failed: {type(exc).__name__}") from exc
    finally:
        if owned:
            await http.aclose()
    if response.status_code >= 400:
        raise VkMessagesUnavailable(f"VK returned HTTP {response.status_code}")
    try:
        payload = response.json()
    except ValueError as exc:
        raise VkMessagesUnavailable("VK returned a non-JSON body") from exc
    if not isinstance(payload, dict):
        raise VkMessagesUnavailable("VK returned an unexpected body")
    error = payload.get("error")
    if isinstance(error, dict):
        raise _error(_int(error.get("error_code")), str(error.get("error_msg", "")))
    return payload.get("response")


def _error(code: int, message: str) -> VkMessagesError:
    if code in _TRANSIENT_CODES:
        return VkMessagesUnavailable(f"VK error {code}")
    return VkMessagesRejected(code, message[:150])


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _dicts(value: Any) -> Iterable[dict[str, Any]]:
    return (item for item in value if isinstance(item, dict)) if isinstance(value, list) else ()


async def send_message(
    token: str,
    peer_id: int,
    text: str,
    random_id: int,
    *,
    client: httpx.AsyncClient | None = None,
) -> int:
    """Отправить сообщение; вернуть его номер в чате (0 — VK номер не назвал).

    `random_id` защищает от дубля: повтор с тем же значением VK не отправляет.
    Адресат передаётся в `peer_ids` — только тогда VK сообщает номер сообщения.
    """
    result = await _call(
        "messages.send",
        {
            "peer_ids": str(peer_id),
            "message": text,
            "random_id": str(random_id),
            "disable_mentions": "1",
        },
        token,
        client=client,
    )
    sent = next(iter(_dicts(result)), None)
    if sent is None:
        raise VkMessagesUnavailable("VK did not confirm the message")
    error = sent.get("error")
    if isinstance(error, dict):
        code = _int(error.get("code", error.get("error_code")))
        raise _error(code, str(error.get("description", error.get("error_msg", ""))))
    return _int(sent.get("conversation_message_id"))


def _documents(message: dict[str, Any], depth: int = 0) -> list[ChatDocument]:
    """Файлы сообщения и пересланных в нём сообщений."""
    found = []
    for attachment in _dicts(message.get("attachments")):
        doc = attachment.get("doc")
        if attachment.get("type") == "doc" and isinstance(doc, dict) and doc.get("url"):
            title = str(doc.get("title") or "файл")
            extension = str(doc.get("ext") or "")
            if extension and not title.lower().endswith(f".{extension.lower()}"):
                title = f"{title}.{extension}"
            found.append(ChatDocument(title, str(doc["url"]), _int(doc.get("size"))))
    if depth < 3:
        for forwarded in _dicts(message.get("fwd_messages")):
            found.extend(_documents(forwarded, depth + 1))
    return found


def _text(message: dict[str, Any], depth: int = 0) -> str:
    parts = [str(message.get("text") or "")]
    if depth < 3:
        parts += [_text(item, depth + 1) for item in _dicts(message.get("fwd_messages"))]
    return "\n".join(part for part in parts if part)


async def fetch_messages_after(
    token: str,
    peer_id: int,
    cmid: int,
    *,
    client: httpx.AsyncClient | None = None,
) -> list[ChatMessage]:
    """Сообщения чата с номерами после `cmid` (не больше `WINDOW`), по порядку."""
    result = await _call(
        "messages.getByConversationMessageId",
        {
            "peer_id": str(peer_id),
            "conversation_message_ids": ",".join(
                str(number) for number in range(cmid + 1, cmid + WINDOW + 1)
            ),
        },
        token,
        client=client,
    )
    items = result.get("items") if isinstance(result, dict) else None
    messages = []
    for item in _dicts(items):
        number = _int(item.get("conversation_message_id"))
        if number <= cmid:
            continue
        reply = item.get("reply_message")
        messages.append(
            ChatMessage(
                cmid=number,
                text=_text(item),
                outgoing=_int(item.get("out")) == 1,
                reply_cmid=_int(reply.get("conversation_message_id")) or None
                if isinstance(reply, dict)
                else None,
                documents=tuple(_documents(item)),
            )
        )
    return sorted(messages, key=lambda message: message.cmid)


async def list_conversations(
    token: str, *, client: httpx.AsyncClient | None = None
) -> list[Conversation]:
    """Последние чаты сообщества — чтобы оператор выбрал чат с kotbot из списка."""
    result = await _call(
        "messages.getConversations", {"count": "20", "extended": "1"}, token, client=client
    )
    if not isinstance(result, dict):
        return []
    names = {
        _int(item.get("id")): f"{item.get('first_name', '')} {item.get('last_name', '')}".strip()
        for item in _dicts(result.get("profiles"))
    }
    names |= {
        -_int(item.get("id")): str(item.get("name", "")) for item in _dicts(result.get("groups"))
    }
    chats = []
    for item in _dicts(result.get("items")):
        conversation = item.get("conversation")
        if not isinstance(conversation, dict):
            continue
        peer = conversation.get("peer")
        peer_id = _int(peer.get("id")) if isinstance(peer, dict) else 0
        if not peer_id:
            continue
        settings = conversation.get("chat_settings")
        title = str(settings.get("title", "")) if isinstance(settings, dict) else ""
        last = item.get("last_message")
        chats.append(
            Conversation(
                peer_id=peer_id,
                title=title or names.get(peer_id, "") or f"Чат {peer_id}",
                last_cmid=_int(last.get("conversation_message_id"))
                if isinstance(last, dict)
                else 0,
            )
        )
    return chats


def _check_file_url(url: str) -> None:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    trusted = any(host == domain or host.endswith(f".{domain}") for domain in _FILE_HOSTS)
    if parts.scheme != "https" or parts.port not in (None, 443) or not trusted:
        raise DocumentRefused("file is not on a VK domain")


async def download_document(
    url: str, max_bytes: int, *, client: httpx.AsyncClient | None = None
) -> bytes:
    """Скачать файл с доменов VK, проверяя каждый переход и размер по ходу чтения."""
    owned = client is None
    http = client or httpx.AsyncClient(timeout=_TIMEOUT)
    try:
        for _ in range(_MAX_REDIRECTS + 1):
            _check_file_url(url)
            async with http.stream("GET", url, follow_redirects=False) as response:
                if response.is_redirect:
                    url = urljoin(url, response.headers.get("location", ""))
                    continue
                if response.status_code >= 500 or response.status_code == 429:
                    raise VkMessagesUnavailable(f"VK returned HTTP {response.status_code}")
                if response.status_code >= 400:
                    raise DocumentRefused(f"VK returned HTTP {response.status_code}")
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    data += chunk
                    if len(data) > max_bytes:
                        raise DocumentRefused("file is too large")
                return bytes(data)
        raise DocumentRefused("too many redirects")
    except httpx.HTTPError as exc:
        raise VkMessagesUnavailable(f"file download failed: {type(exc).__name__}") from exc
    finally:
        if owned:
            await http.aclose()
