"""Тесты хендлера `/send_brief` (PR#5): создание инвайта через ядро, сценарии §8.1."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from bot import userbot_watch
from bot.api_client import ContactNotRecognized, CoreUnavailable, InviteCreated
from bot.handlers import send_brief
from bot.states import SendBrief

_OPERATOR_ID = 111


class _FakeState:
    """Минимальный FSMContext: хранит state + data в памяти."""

    def __init__(self) -> None:
        self.state: Any = None
        self.data: dict[str, Any] = {}

    async def set_state(self, state: Any) -> None:
        self.state = state

    async def update_data(self, **kwargs: Any) -> None:
        self.data.update(kwargs)

    async def get_data(self) -> dict[str, Any]:
        return dict(self.data)

    async def clear(self) -> None:
        self.state = None
        self.data = {}


class _FakeMessage:
    def __init__(self, text: str = "") -> None:
        self.text = text
        self.from_user = SimpleNamespace(id=_OPERATOR_ID)
        self.answers: list[str] = []

    async def answer(self, text: str, **kwargs: Any) -> None:
        self.answers.append(text)


def _invite(
    status: str,
    channel: str,
    *,
    fallback: str | None = None,
    error: str | None = None,
    fallback_email: str | None = None,
) -> InviteCreated:
    return InviteCreated(
        invite_id=1,
        status=status,
        channel=channel,
        fallback_text=fallback,
        error=error,
        fallback_email=fallback_email,
    )


def _run_got_contact(
    monkeypatch: pytest.MonkeyPatch,
    result: InviteCreated | Exception,
    contact: str = "@ivanov",
) -> tuple[_FakeMessage, _FakeState, dict[str, Any]]:
    """Прогнать got_contact с замоканным create_invite; вернуть message/state/захват."""
    captured: dict[str, Any] = {}

    async def fake_create(variant: str, raw: str, operator_telegram_id: int) -> InviteCreated:
        captured.update(variant=variant, contact=raw, operator_telegram_id=operator_telegram_id)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr("bot.api_client.create_invite", fake_create)
    state = _FakeState()
    state.state = SendBrief.entering_contact
    state.data = {"variant": "individual"}
    message = _FakeMessage(contact)
    asyncio.run(send_brief.got_contact(message, state))
    return message, state, captured


# --- Три сценария §8.1 --------------------------------------------------------


def test_sent_via_telegram(monkeypatch: pytest.MonkeyPatch) -> None:
    message, state, captured = _run_got_contact(monkeypatch, _invite("sent", "telegram"))
    assert message.answers == ["✅ Отправлено клиенту @ivanov через Telegram. Ждём анкету."]
    assert state.state is None
    # Отправителем инвайта уходит вызвавший оператор.
    assert captured["operator_telegram_id"] == _OPERATOR_ID
    assert captured["variant"] == "individual"


def test_sent_via_email(monkeypatch: pytest.MonkeyPatch) -> None:
    message, _, _ = _run_got_contact(monkeypatch, _invite("sent", "email"), contact="ivan@mail.ru")
    assert message.answers == ["✅ Отправлено клиенту ivan@mail.ru через email. Ждём анкету."]


def test_sent_manual_shows_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    message, _, _ = _run_got_contact(
        monkeypatch,
        _invite("sent", "manual", fallback="Здравствуйте! Ссылка: https://x?t=abc"),
        contact="+79990001122",
    )
    text = message.answers[0]
    assert "вручную" in text
    assert "Здравствуйте! Ссылка: https://x?t=abc" in text


def test_failed_username_not_occupied(monkeypatch: pytest.MonkeyPatch) -> None:
    message, state, _ = _run_got_contact(
        monkeypatch,
        _invite("failed", "telegram", fallback="текст-фолбэк", error="username_not_occupied"),
    )
    text = message.answers[0]
    assert "пользователь не найден" in text
    assert "текст-фолбэк" in text
    assert "попробуйте ещё раз" in text
    assert state.state is None


def test_failed_sender_not_authorized_hints_link(monkeypatch: pytest.MonkeyPatch) -> None:
    message, _, _ = _run_got_contact(
        monkeypatch,
        _invite("failed", "telegram", fallback="текст", error="sender_not_authorized"),
    )
    assert "«⚙️ Настройки»" in message.answers[0]


def test_failed_email_smtp(monkeypatch: pytest.MonkeyPatch) -> None:
    message, _, _ = _run_got_contact(
        monkeypatch,
        _invite("failed", "email", fallback="текст", error="smtp_unreachable"),
        contact="ivan@mail.ru",
    )
    assert "не отправляются" in message.answers[0]


# --- Ошибки взаимодействия с ядром ---------------------------------------------


def test_unrecognized_contact_keeps_state(monkeypatch: pytest.MonkeyPatch) -> None:
    message, state, _ = _run_got_contact(monkeypatch, ContactNotRecognized("bad"), contact="???")
    assert any("Не распознал контакт" in a for a in message.answers)
    # Состояние не сброшено — оператор вводит контакт заново.
    assert state.state == SendBrief.entering_contact


def test_core_unavailable_clears_state(monkeypatch: pytest.MonkeyPatch) -> None:
    message, state, _ = _run_got_contact(monkeypatch, CoreUnavailable("down"))
    assert any("недоступен" in a for a in message.answers)
    assert state.state is None


# --- Баннер о неподключённой сессии ---------------------------------------------


def _run_start(monkeypatch: pytest.MonkeyPatch, authorized: bool | None) -> _FakeMessage:
    """Баннер теперь формирует `banner_for`: текст зависит от причины поломки."""
    banner = None
    if authorized is False:
        banner = userbot_watch.NOT_LINKED_BANNER
    monkeypatch.setattr("bot.userbot_watch.banner_for", lambda sender_id: banner)
    message = _FakeMessage("/send_brief")
    state = _FakeState()
    asyncio.run(send_brief.start_send_brief(message, state))
    return message


def test_banner_when_session_not_linked(monkeypatch: pytest.MonkeyPatch) -> None:
    message = _run_start(monkeypatch, authorized=False)
    assert any("не подключён" in a for a in message.answers)


def test_no_banner_when_authorized(monkeypatch: pytest.MonkeyPatch) -> None:
    message = _run_start(monkeypatch, authorized=True)
    assert not any("не подключён" in a for a in message.answers)


def test_banner_explains_network_block(monkeypatch: pytest.MonkeyPatch) -> None:
    """При сетевой блокировке совет «перепривяжите» был бы вредным."""
    monkeypatch.setattr(
        "bot.userbot_watch.banner_for", lambda sender_id: userbot_watch.UNREACHABLE_MESSAGE
    )
    message = _FakeMessage("/send_brief")
    asyncio.run(send_brief.start_send_brief(message, _FakeState()))
    assert any("заново не нужно" in a for a in message.answers)


def test_no_banner_when_state_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    # None = поллер ещё не опросил сервис — зря не пугаем.
    message = _run_start(monkeypatch, authorized=None)
    assert not any("не подключён" in a for a in message.answers)


# --- Запасная доставка на email -------------------------------------------------


class _FakeCallback:
    def __init__(self, data: str, message: _FakeMessage) -> None:
        self.data = data
        self.from_user = SimpleNamespace(id=_OPERATOR_ID)
        self.message = message
        self.answered = False

    async def answer(self, text: str | None = None, **kwargs: Any) -> None:
        self.answered = True


def test_channel_failure_offers_known_email(monkeypatch: pytest.MonkeyPatch) -> None:
    """Telegram не принял — предлагаем письмо, но не отправляем сами."""
    message, state, _ = _run_got_contact(
        monkeypatch,
        _invite(
            "failed",
            "telegram",
            fallback="текст",
            error="userbot_unreachable",
            fallback_email="ivan@mail.ru",
        ),
    )
    assert state.state == SendBrief.offering_email
    assert state.data["fallback_email"] == "ivan@mail.ru"
    assert "email" in message.answers[0]


def test_wrong_username_does_not_offer_email(monkeypatch: pytest.MonkeyPatch) -> None:
    """Опечатка в контакте — письмо ушло бы не тому; состояние сбрасываем."""
    _, state, _ = _run_got_contact(
        monkeypatch,
        _invite(
            "failed",
            "telegram",
            fallback="текст",
            error="username_not_occupied",
            fallback_email="ivan@mail.ru",
        ),
    )
    assert state.state is None


def test_unknown_email_asks_operator(monkeypatch: pytest.MonkeyPatch) -> None:
    message, state, _ = _run_got_contact(
        monkeypatch,
        _invite("failed", "telegram", fallback="текст", error="userbot_unreachable"),
    )
    assert state.state == SendBrief.entering_fallback_email
    assert "email" in message.answers[0]


def test_button_sends_exactly_one_email_invite(monkeypatch: pytest.MonkeyPatch) -> None:
    """Второй инвайт рождается только из явного нажатия — и ровно один."""
    calls: list[tuple[str, str]] = []

    async def fake_create(variant: str, raw: str, operator_telegram_id: int) -> InviteCreated:
        calls.append((variant, raw))
        return _invite("sent", "email")

    monkeypatch.setattr("bot.api_client.create_invite", fake_create)
    message = _FakeMessage()
    state = _FakeState()
    state.state = SendBrief.offering_email
    state.data = {"variant": "individual", "fallback_email": "ivan@mail.ru"}
    callback = _FakeCallback("invite_email", message)

    asyncio.run(send_brief.send_to_known_email(callback, state))

    assert calls == [("individual", "ivan@mail.ru")]
    assert state.state is None
    assert "через email" in message.answers[0]


def test_decline_keeps_manual_text(monkeypatch: pytest.MonkeyPatch) -> None:
    message = _FakeMessage()
    state = _FakeState()
    state.state = SendBrief.offering_email
    callback = _FakeCallback("invite_cancel", message)

    asyncio.run(send_brief.decline_email(callback, state))

    assert state.state is None
    assert callback.answered


def test_manual_email_is_validated(monkeypatch: pytest.MonkeyPatch) -> None:
    """Не похоже на email — остаёмся в состоянии, оператор поправит."""

    async def fake_create(variant: str, raw: str, operator_telegram_id: int) -> InviteCreated:
        raise ContactNotRecognized("bad")

    monkeypatch.setattr("bot.api_client.create_invite", fake_create)
    message = _FakeMessage("не-почта")
    state = _FakeState()
    state.state = SendBrief.entering_fallback_email
    state.data = {"variant": "individual"}

    asyncio.run(send_brief.got_fallback_email(message, state))

    assert state.state == SendBrief.entering_fallback_email
    assert "email" in message.answers[0].lower()
