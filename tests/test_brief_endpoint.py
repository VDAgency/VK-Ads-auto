import asyncio
from typing import Any

import pytest
from core.app import create_app
from db.base import Base
from db.models import Account
from db.session import get_session
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from tests.test_brief_intake import VALID_INDIVIDUAL


async def _post_briefs(*bodies: dict[str, Any]) -> list[tuple[int, dict[str, Any]]]:
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as session:
        session.add(Account(id=1, name="default"))
        await session.commit()

    async def _override() -> Any:
        async with maker() as session:
            yield session

    app = create_app()
    app.dependency_overrides[get_session] = _override
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        responses = [await client.post("/api/v1/briefs", json=body) for body in bodies]
    await engine.dispose()
    return [(response.status_code, response.json()) for response in responses]


async def _post_brief(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    return (await _post_briefs(body))[0]


def test_submit_brief_ok() -> None:
    code, data = asyncio.run(_post_brief({"variant": "individual", "payload": VALID_INDIVIDUAL}))
    assert code == 201
    assert data["status"] == "received"
    assert data["brief_id"] >= 1
    assert data["client_id"] >= 1


def test_submit_brief_missing_returns_422() -> None:
    code, data = asyncio.run(_post_brief({"variant": "individual", "payload": {"full_name": "x"}}))
    assert code == 422
    assert "missing" in data["detail"]


def test_submit_brief_returns_valid_cabinet_url() -> None:
    from urllib.parse import parse_qs, urlparse

    from config.settings import get_settings
    from services.auth_magiclink import verify_token

    code, data = asyncio.run(_post_brief({"variant": "individual", "payload": VALID_INDIVIDUAL}))
    assert code == 201
    assert data["cabinet_url"]  # авто-переброс в кабинет (C4)
    token = parse_qs(urlparse(data["cabinet_url"]).query)["token"][0]
    # Токен ссылки — валидный magic-link на этого же клиента.
    assert verify_token(token, get_settings().secret_key.get_secret_value()) == data["client_id"]


@pytest.mark.parametrize("known_contact", ["phone", "email"])
def test_submit_brief_with_known_contact_does_not_return_login_link(
    monkeypatch: pytest.MonkeyPatch, known_contact: str
) -> None:
    """Чужой контакт в анкете не даёт входа в кабинет: ссылка уходит на почту клиента."""
    sent: list[tuple[str, str]] = []

    async def fake_send(email: str, magic_link: str, **kwargs: Any) -> bool:
        sent.append((email, magic_link))
        return True

    monkeypatch.setattr("core.api.v1.briefs.send_login_link", fake_send)

    victim = {**VALID_INDIVIDUAL, "email": "victim@e.com", "phone": "+79990000001"}
    stranger = {**VALID_INDIVIDUAL, "email": "stranger@e.com", "phone": "+79990000002"}
    stranger[known_contact] = victim[known_contact]

    (_, first), (code, second) = asyncio.run(
        _post_briefs(
            {"variant": "individual", "payload": victim},
            {"variant": "individual", "payload": stranger},
        )
    )

    assert code == 201
    assert second["client_id"] == first["client_id"]  # анкета принята и привязана к клиенту
    assert second["cabinet_url"] is None
    assert [email for email, _ in sent] == ["victim@e.com"]
    assert "token=" in sent[0][1]
