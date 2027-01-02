"""HTTP-клиент Bot API мессенджера MAX (dev.max.ru/docs-api).

Токен — секрет: уходит только заголовком на адрес API, в ошибки и журнал не попадает.
Сертификат у MAX выдан Минцифры, его корня в системе нет. Доверяет ему только этот клиент:
корень сверен с опубликованным на gosuslugi.ru (SHA-256 D26D2D02…8ECF31).
"""

from __future__ import annotations

import asyncio
import ssl
from pathlib import Path
from typing import Any, Final

import httpx

BASE_URL: Final = "https://platform-api2.max.ru"
# Больше символов MAX в сообщении не принимает.
TEXT_LIMIT: Final = 4000

_ROOT_CA = Path(__file__).with_name("russian_trusted_root_ca.crt")
# MAX даёт не больше двух правок в секунду на чат, остальное отклоняет с кодом 429.
_ATTEMPTS = 3
_PAUSE = 1.0


class MaxApiError(Exception):
    """MAX отказал или не ответил. `status` 0 — ответа не было."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"MAX API {status}: {message}")
        self.status = status


def ssl_context() -> ssl.SSLContext:
    """Обычные центры сертификации и корень Минцифры."""
    context = httpx.create_ssl_context()
    context.load_verify_locations(cafile=_ROOT_CA)
    return context


class MaxApi:
    """Запросы к MAX от имени одного бота."""

    def __init__(self, token: str, *, timeout: float = 20.0) -> None:
        self._headers = {"Authorization": token}
        self.http = httpx.AsyncClient(timeout=timeout, verify=ssl_context())

    async def call(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Выполнить запрос. Отказ в любом виде, в том числе `success: false`, — `MaxApiError`."""
        for attempt in range(1, _ATTEMPTS + 1):
            try:
                response = await self.http.request(
                    method, BASE_URL + path, params=params, json=json, headers=self._headers
                )
            except httpx.HTTPError as exc:
                raise MaxApiError(0, type(exc).__name__) from exc
            if response.status_code != httpx.codes.TOO_MANY_REQUESTS or attempt == _ATTEMPTS:
                break
            await asyncio.sleep(_PAUSE)
        try:
            body = response.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        if not response.is_success or body.get("success") is False:
            raise MaxApiError(response.status_code, str(body.get("message") or body.get("code")))
        return body

    async def close(self) -> None:
        await self.http.aclose()


def callback_button(text: str, payload: str) -> dict[str, str]:
    return {"type": "callback", "text": text[:128], "payload": payload}


def keyboard(rows: list[list[dict[str, str]]]) -> list[dict[str, Any]]:
    """Вложения сообщения с кнопками. Пустой список снимает кнопки при правке."""
    rows = [row for row in rows if row]
    return [{"type": "inline_keyboard", "payload": {"buttons": rows}}] if rows else []
