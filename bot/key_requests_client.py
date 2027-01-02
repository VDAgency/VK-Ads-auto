"""Клиент ядра для запросов ключей у kotbot (`/api/v1/key-requests`)."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from typing import Any

import httpx

from bot.api_client import CoreUnavailable, _base_url

# Ядро по пути ходит в VK с одним повтором — обычных секунд может не хватить.
_TIMEOUT = httpx.Timeout(120.0)
# Опрос личного чата открывает браузер, а у каждого файла своё скачивание.
_POLL_TIMEOUT = httpx.Timeout(900.0)

_REASONS = {
    "not_found": "Этот запрос не найден. Откройте «🔑 Ключи от kotbot» ещё раз.",
    "invalid_cabinet_ref": (
        "Не похоже на номер рекламного кабинета. Скопируйте его из kotbot целиком, "
        "например a1b2c3d4e5@agency_client или 12345678."
    ),
    "keys_not_found": "Ключей здесь нет. Нужны client_id и client_secret — файлом или текстом.",
    "unsupported_file": (
        "Не смог прочитать файл. Подойдут .docx, .txt и .json до 2 МБ. "
        "Если у вас .doc, PDF или картинка — скопируйте ключи и пришлите текстом."
    ),
    "bad_keys": "VK не принял эти ключи. Проверьте, что скопировано целиком, или запросите новые.",
    "token_limit": (
        "Ключи верные, но VK больше не даёт по ним доступ. Попросите у kotbot новые ключи."
    ),
    "other_client": (
        "Этот рекламный кабинет закреплён за другим клиентом. Проверьте в «💼 Рекламные кабинеты»."
    ),
    "community_unreachable": "VK не принял ключ сообщества. Проверьте, что он скопирован целиком.",
    "duplicate_request": "По этому рекламному кабинету запрос уже открыт: «🔑 Ключи от kotbot».",
    "wrong_status": "Запрос уже изменился. Откройте «🔑 Ключи от kotbot» ещё раз.",
    "chat_not_connected": (
        "Чат с kotbot не подключён. Отправьте текст сами или подключите чат в «🔑 Ключи от kotbot»."
    ),
    "chat_rejected": (
        "VK не пустил бота сообщества в сообщения. Проверьте, что у ключа есть право на "
        "сообщения, а бот добавлен в беседу."
    ),
    "vk_unavailable": "VK сейчас не отвечает. Попробуйте ещё раз через пару минут.",
    "encryption_key_missing": (
        "Сервер не может сохранить ключи: не хватает настройки. Нужна помощь администратора."
    ),
}


class KeyRequestRefused(RuntimeError):
    """Ядро отказало; `reason` — готовый текст для оператора."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class KeyRequestItem:
    id: int
    client_id: int
    brief_id: int | None
    client_name: str | None
    cabinet_ref: str | None
    status: str
    channel: str
    message_text: str
    found_external_id: str | None
    found_title: str | None
    last_error: str | None


@dataclass(frozen=True, slots=True)
class ChatItem:
    community_name: str
    peer_id: int | None
    peer_title: str | None
    last_error: str | None


async def _request(
    method: str,
    path: str = "",
    json: dict[str, Any] | None = None,
    *,
    request_timeout: httpx.Timeout = _TIMEOUT,
) -> Any:
    url = f"{_base_url()}/api/v1/key-requests{path}"
    try:
        async with httpx.AsyncClient(timeout=request_timeout) as client:
            response = await client.request(method, url, json=json)
    except httpx.HTTPError as exc:
        raise CoreUnavailable(type(exc).__name__) from exc
    if response.status_code < 400:
        return response.json() if response.content else None
    try:
        detail = response.json().get("detail")
    except (ValueError, AttributeError):
        detail = None
    if isinstance(detail, str) and detail in _REASONS:
        raise KeyRequestRefused(_REASONS[detail])
    if response.status_code == 422:
        raise KeyRequestRefused("Не получилось принять данные — проверьте и пришлите ещё раз.")
    raise CoreUnavailable(f"core {response.status_code}")


def _item(data: dict[str, Any]) -> KeyRequestItem:
    return KeyRequestItem(
        id=int(data["id"]),
        client_id=int(data["client_id"]),
        # Запрос автомата kotbot живёт без анкеты, а до создания кабинета и без номера.
        brief_id=data.get("brief_id"),
        client_name=data.get("client_name"),
        cabinet_ref=data.get("cabinet_ref"),
        status=str(data["status"]),
        channel=str(data["channel"]),
        message_text=str(data["message_text"]),
        found_external_id=data.get("found_external_id"),
        found_title=data.get("found_title"),
        last_error=data.get("last_error"),
    )


async def list_requests() -> tuple[list[KeyRequestItem], ChatItem | None]:
    """Открытые запросы и подключённый чат."""
    data = await _request("GET")
    chat = data.get("chat")
    return [_item(row) for row in data["items"]], ChatItem(**chat) if chat else None


async def create(brief_id: int, cabinet_ref: str) -> KeyRequestItem:
    return _item(
        await _request("POST", json={"brief_id": brief_id, "cabinet_ref": cabinet_ref[:200]})
    )


async def act(request_id: int, action: str) -> KeyRequestItem:
    """`send` | `sent` | `reject` | `cancel`."""
    return _item(await _request("POST", f"/{request_id}/{action}"))


async def confirm(request_id: int, external_id: str) -> KeyRequestItem:
    """Подтвердить кабинет, показанный оператору."""
    return _item(
        await _request("POST", f"/{request_id}/confirm", json={"external_id": external_id})
    )


async def submit(
    request_id: int, *, text: str = "", data: bytes | None = None, filename: str = ""
) -> KeyRequestItem:
    """Передать ключи. Уходят только в ядро, в ответе их нет."""
    payload: dict[str, Any] = {"text": text}
    if data is not None:
        payload = {"file_b64": base64.b64encode(data).decode(), "filename": filename[:255]}
    return _item(await _request("POST", f"/{request_id}/credentials", json=payload))


async def poll() -> str | None:
    """Проверить ответы kotbot. Возвращает код ошибки опроса, `None` — всё в порядке."""
    data = await _request("POST", "/poll", request_timeout=_POLL_TIMEOUT)
    error = data.get("error")
    return str(error) if error else None


async def connect_chat(token: str) -> list[tuple[int, str]]:
    """Подключить сообщество; вернуть его чаты `[(peer_id, название)]`."""
    data = await _request("PUT", "/chat", json={"token": token})
    return [(int(row["peer_id"]), str(row["title"])) for row in data["items"]]


async def choose_chat(peer_id: int) -> ChatItem:
    return ChatItem(**await _request("PUT", "/chat/peer", json={"peer_id": peer_id}))


async def disconnect_chat() -> None:
    await _request("DELETE", "/chat")
