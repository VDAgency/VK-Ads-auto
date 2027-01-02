"""Кнопки уведомлений оператору открывают экран и ничего не выполняют (AC21)."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import respx
from bot import screen
from bot.handlers.menu import SECTIONS
from bot.handlers.notify_go import _OPEN
from services.notifier import NotifyButton
from services.notifier_telegram import build_operator_sender

from tests.test_bot_screen import _Env, _stub, run  # noqa: F401 — фикстура

REAL_SCREEN = True


@pytest.fixture
def _core(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("list_campaigns", "list_ad_accounts"):
        _stub(monkeypatch, name, [])
    card = SimpleNamespace(
        brief_id=7,
        variant="individual",
        status="received",
        client_name="Клиент",
        client_email=None,
        client_phone=None,
        client_telegram=None,
        fields=[],
        surface_title=None,
        surface_needs_creative=True,
        has_creative=False,
    )
    _stub(monkeypatch, "get_brief", card)

    async def no_requests() -> tuple[list[Any], None]:
        return [], None

    monkeypatch.setattr("bot.key_requests_client.list_requests", no_requests)


@pytest.mark.parametrize(
    ("action", "expected"),
    [
        ("brief", "Анкета №7"),
        ("client", "Клиент №7"),
        ("campaign", "Активных кампаний нет"),
        ("key", "уже закрыт"),
        ("adacc", "Рекламные кабинеты"),
    ],
)
@pytest.mark.usefixtures("_core")
def test_button_opens_a_screen_below_the_notification(
    run: Any,  # noqa: F811
    action: str,
    expected: str,
) -> None:
    async def scenario(env: _Env) -> None:
        await env.write("/menu")
        notice = env.chat.add("уведомление", own=True)
        await env.press(f"go:{action}:7", notice)
        assert env.chat.messages[notice]["text"] == "уведомление"
        assert expected in env.last
        shown = env.chat.messages[max(env.chat.messages)]["markup"]
        data = [b.callback_data for row in shown.inline_keyboard for b in row]
        assert screen.MENU_CD in data

    run(scenario)


@pytest.mark.parametrize("data", ["go:unknown:7", "go:brief:abc", "go:nothing"])
def test_unknown_action_is_answered(run: Any, data: str) -> None:  # noqa: F811
    async def scenario(env: _Env) -> None:
        await env.write("/menu")
        notice = env.chat.add("уведомление", own=True)
        await env.press(data, notice)
        assert screen.STALE in env.last and "Главное меню" in env.last

    run(scenario)


def test_buttons_fit_telegram_limit() -> None:
    for action in _OPEN:
        data = NotifyButton("x", action, 2**31 - 1).callback_data
        assert data == f"go:{action}:{2**31 - 1}" and len(data.encode()) <= 64
    with pytest.raises(ValueError, match="too long"):
        NotifyButton("x", "a" * 64, 1)


def test_section_buttons_lead_to_existing_sections() -> None:
    known = {data for section in SECTIONS.values() for _, data in section.items}
    assert {NotifyButton("x", action).callback_data for action in ("keys", "stats")} <= known


async def _sent_body() -> dict[str, Any]:
    with respx.mock() as router:
        route = router.post("https://api.telegram.org/bot1:T/sendMessage").mock(
            return_value=httpx.Response(200, json={"ok": True})
        )
        await build_operator_sender("1:T", [1])("текст", [NotifyButton("Открыть", "brief", 7)])
    body: dict[str, Any] = json.loads(route.calls[0].request.content)
    return body


def test_sender_attaches_buttons() -> None:
    import asyncio

    body = asyncio.run(_sent_body())
    assert body["reply_markup"] == {
        "inline_keyboard": [[{"text": "Открыть", "callback_data": "go:brief:7"}]]
    }
