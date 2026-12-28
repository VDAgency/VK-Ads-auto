"""Ответ 422 не возвращает введённое: в теле запроса бывают токены, ключи и пароли."""

from __future__ import annotations

import asyncio

import pytest
from core.app import create_app
from httpx import ASGITransport, AsyncClient, Response
from pydantic import BaseModel, field_validator, model_validator

LEAK = "FakeLeakedValue"


class _Body(BaseModel):
    token: str
    note: str = ""

    @field_validator("token")
    @classmethod
    def _token(cls, value: str) -> str:
        if value.startswith("bad"):
            raise ValueError(f"unexpected token {value}")
        assert not value.startswith("odd"), f"odd token {value}"
        return value

    @model_validator(mode="after")
    def _whole(self) -> _Body:
        if self.note:
            raise ValueError(f"note {self.note} does not fit {self.token}")
        return self


def _send(method: str, path: str, **kwargs: object) -> Response:
    async def main() -> Response:
        app = create_app()

        async def echo(body: _Body) -> None:
            return None

        # Раньше статики: она смонтирована на «/» и перехватила бы новый путь.
        app.router.add_api_route("/probe", echo, methods=["POST"])
        app.router.routes.insert(0, app.router.routes.pop())
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.request(method, path, **kwargs)  # type: ignore[arg-type]

    return asyncio.run(main())


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("PUT", "/api/v1/key-requests/chat", {"token": LEAK * 60}),
        ("POST", "/api/v1/key-requests/1/credentials", {"text": LEAK * 2000}),
        ("POST", "/api/v1/ad-accounts", {"token": LEAK * 60}),
        ("PUT", "/api/v1/key-requests/chat", {"key": LEAK}),
        ("POST", "/probe", {"token": f"bad{LEAK}"}),
        ("POST", "/probe", {"token": f"odd{LEAK}"}),
        ("POST", "/probe", {"token": "good", "note": LEAK}),
    ],
    ids=["chat-token", "keys", "cabinet-token", "missing", "value-error", "assertion", "model"],
)
def test_input_is_not_echoed(method: str, path: str, body: dict[str, str]) -> None:
    response = _send(method, path, json=body)
    assert response.status_code == 422
    assert LEAK not in response.text


def test_broken_json_is_not_echoed() -> None:
    response = _send("PUT", "/api/v1/key-requests/chat", content=f'{{"token": "{LEAK}')
    assert response.status_code == 422
    assert LEAK not in response.text


def test_error_shape_is_kept() -> None:
    response = _send("PUT", "/api/v1/key-requests/chat", json={"token": "short"})
    assert response.json() == {
        "detail": [
            {
                "type": "string_too_short",
                "loc": ["body", "token"],
                "msg": "String should have at least 8 characters",
            }
        ]
    }
