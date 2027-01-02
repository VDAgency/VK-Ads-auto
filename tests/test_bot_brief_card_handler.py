"""Тесты хендлера карточки брифа: открытие, FSM правок `номер.значение`, клавиатуры."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

import pytest
from bot.api_client import (
    AdAccountItem,
    BriefCard,
    BriefFieldItem,
    BriefNotFound,
    CoreUnavailable,
    CreativeRejected,
    CreativeResult,
    InviteItem,
)
from bot.handlers import brief_card
from bot.handlers.pending import _recent_buttons
from bot.keyboards import brief_card_keyboard, recent_briefs_keyboard
from bot.states import EditBrief


class _FakeState:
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
        self.answers: list[tuple[str, Any]] = []

    async def answer(self, text: str, reply_markup: Any = None, **kwargs: Any) -> None:
        self.answers.append((text, reply_markup))


class _FakeCallback:
    def __init__(self, data: str) -> None:
        self.data = data
        self.message = _FakeMessage()
        self.answered = False

    async def answer(self, *args: Any, **kwargs: Any) -> None:
        self.answered = True


def _card(
    status: str = "received", has_creative: bool = False, client_id: int | None = None
) -> BriefCard:
    return BriefCard(
        brief_id=7,
        variant="individual",
        status=status,
        client_name="Вячеслав",
        client_email="v@example.com",
        client_phone="+79990000000",
        client_telegram="@v",
        fields=[
            BriefFieldItem(n=1, label="Как обращаться", value="Вячеслав"),
            BriefFieldItem(n=2, label="География", value=""),
        ],
        has_creative=has_creative,
        campaign_status=None,
        client_id=client_id,
    )


# --- Клавиатуры ----------------------------------------------------------------


def test_recent_briefs_keyboard_builds_buttons() -> None:
    keyboard = recent_briefs_keyboard([(7, "1. Вячеслав"), (8, "2. Иван")])
    assert keyboard is not None
    datas = [b.callback_data for row in keyboard.inline_keyboard for b in row]
    assert datas == ["brief:7", "brief:8"]


def test_recent_briefs_keyboard_empty_is_none() -> None:
    assert recent_briefs_keyboard([]) is None


def test_brief_card_keyboard_has_edit() -> None:
    keyboard = brief_card_keyboard(7)
    datas = [b.callback_data for row in keyboard.inline_keyboard for b in row]
    assert "edit:7" in datas


def test_recent_buttons_skip_missing_brief_id() -> None:
    items = [
        InviteItem(
            contact="@a",
            variant="individual",
            channel="telegram",
            sent_at=None,
            received_at=None,
            waiting_days=0,
            contact_name="Аня",
            brief_id=7,
        ),
        InviteItem(
            contact="b@e.c",
            variant="individual",
            channel="email",
            sent_at=None,
            received_at=None,
            waiting_days=0,
            contact_name=None,
            brief_id=None,
        ),
    ]
    # Первый — с brief_id (кнопка), второй — без (пропущен); нумерация с 1.
    assert _recent_buttons(items) == [(7, "1. Аня — @a")]


# --- Открытие карточки ---------------------------------------------------------


def test_open_brief_renders_card(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, int] = {}

    async def fake_get(brief_id: int) -> BriefCard:
        captured["id"] = brief_id
        return _card()

    monkeypatch.setattr("bot.api_client.get_brief", fake_get)
    monkeypatch.setattr(brief_card, "Message", _FakeMessage)  # пройти isinstance-гард
    callback = _FakeCallback("brief:7")
    asyncio.run(brief_card.open_brief(callback, _FakeState()))

    assert captured["id"] == 7
    text, markup = callback.message.answers[0]
    assert "Анкета №7" in text
    assert "1. Как обращаться: Вячеслав" in text
    # Пустое поле показывается с прочерком.
    assert "2. География: —" in text
    assert "🖼 Картинка или видео: пока нет" in text
    assert markup is not None  # клавиатура карточки
    assert callback.answered


def test_open_brief_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_get(brief_id: int) -> BriefCard:
        raise BriefNotFound(str(brief_id))

    monkeypatch.setattr("bot.api_client.get_brief", fake_get)
    monkeypatch.setattr(brief_card, "Message", _FakeMessage)
    callback = _FakeCallback("brief:999")
    asyncio.run(brief_card.open_brief(callback, _FakeState()))

    assert any("не найден" in text.lower() for text, _ in callback.message.answers)


# --- FSM правок ----------------------------------------------------------------


def test_start_edit_sets_state_and_prompts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(brief_card, "Message", _FakeMessage)
    callback = _FakeCallback("edit:7")
    state = _FakeState()
    asyncio.run(brief_card.start_edit(callback, state))

    assert state.state == EditBrief.entering_edits
    assert state.data["brief_id"] == 7
    assert any("правки" in text.lower() for text, _ in callback.message.answers)


def test_apply_edits_updates_and_shows_card(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    async def fake_update(brief_id: int, edits: dict[int, str]) -> tuple[BriefCard, list[int]]:
        captured["brief_id"] = brief_id
        captured["edits"] = edits
        return _card(), []

    monkeypatch.setattr("bot.api_client.update_brief", fake_update)
    state = _FakeState()
    state.state = EditBrief.entering_edits
    state.data = {"brief_id": 7}
    message = _FakeMessage("1. Иван Петров\n2. Москва")
    asyncio.run(brief_card.apply_edits(message, state))

    assert captured["brief_id"] == 7
    assert captured["edits"] == {1: "Иван Петров", 2: "Москва"}
    assert state.state is None  # правки применены — вышли из состояния
    text, markup = message.answers[-1]
    assert "Анкета №7" in text
    assert markup is not None


def test_card_after_edits_keeps_launch_without_creative(monkeypatch: pytest.MonkeyPatch) -> None:
    """После правок карточка предлагала загрузить креатив там, где он не нужен."""

    async def fake_update(brief_id: int, edits: dict[int, str]) -> tuple[BriefCard, list[int]]:
        return replace(_card(), surface_needs_creative=False), []

    monkeypatch.setattr("bot.api_client.update_brief", fake_update)
    state = _FakeState()
    state.data = {"brief_id": 7}
    message = _FakeMessage("1. Иван Петров")
    asyncio.run(brief_card.apply_edits(message, state))

    _, markup = message.answers[-1]
    buttons = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert "launch:7" in buttons
    assert "creative:7" not in buttons


def test_apply_edits_empty_stays_in_state() -> None:
    state = _FakeState()
    state.state = EditBrief.entering_edits
    state.data = {"brief_id": 7}
    message = _FakeMessage("просто текст без номеров")
    asyncio.run(brief_card.apply_edits(message, state))

    assert state.state == EditBrief.entering_edits  # остаёмся, просим переввести
    assert any("формат" in text.lower() for text, _ in message.answers)


def test_apply_edits_reports_warnings(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_update(brief_id: int, edits: dict[int, str]) -> tuple[BriefCard, list[int]]:
        return _card(), [99]  # ядро сообщило: №99 вне диапазона

    monkeypatch.setattr("bot.api_client.update_brief", fake_update)
    state = _FakeState()
    state.state = EditBrief.entering_edits
    state.data = {"brief_id": 7}
    message = _FakeMessage("1. Иван\nстрока без номера\n99. вне диапазона")
    asyncio.run(brief_card.apply_edits(message, state))

    text = message.answers[-1][0]
    assert "не распознаны" in text.lower()
    assert "строка без номера" in text
    assert "99" in text


def test_apply_edits_core_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    async def boom(brief_id: int, edits: dict[int, str]) -> tuple[BriefCard, list[int]]:
        raise CoreUnavailable("down")

    monkeypatch.setattr("bot.api_client.update_brief", boom)
    state = _FakeState()
    state.state = EditBrief.entering_edits
    state.data = {"brief_id": 7}
    message = _FakeMessage("1. Иван")
    asyncio.run(brief_card.apply_edits(message, state))

    # Набранное не теряется: состояние и правки остаются для «Повторить».
    assert state.state is EditBrief.entering_edits
    assert state.data["edits"] == "1. Иван"
    assert any("недоступен" in text.lower() for text, _ in message.answers)


# --- Запуск без креатива: выбор кабинета ----------------------------------------


def _account(account_id: int, *, usable: bool = True, title: str = "Кабинет") -> AdAccountItem:
    return AdAccountItem(
        id=account_id,
        title=title,
        external_id=str(1000 + account_id),
        username=None,
        token_tail="abcd",
        advertiser_kind="owner",
        advertiser_name=None,
        advertiser_inn=None,
        status="active",
        health="ok",
        health_checked_at=None,
        health_error=None,
        balance_rub=None,
        is_usable=usable,
    )


def _stub_get_brief(monkeypatch: pytest.MonkeyPatch, card: BriefCard | None = None) -> None:
    async def fake_get(brief_id: int) -> BriefCard:
        return card or _card()

    monkeypatch.setattr("bot.api_client.get_brief", fake_get)


def test_launch_without_creative_single_cabinet_shows_confirmation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Один пригодный кабинет — выбирать не из чего, но запуск ждёт подтверждения
    (Т3): раньше кампания уходила в ядро сразу по нажатию кнопки карточки брифа."""

    async def fake_accounts(client_id: int | None = None) -> list[AdAccountItem]:
        return [_account(3)]

    async def fail_launch(brief_id: int, ad_account_id: int | None = None) -> CreativeResult:
        raise AssertionError("launch_brief не должен вызываться до подтверждения")

    _stub_get_brief(monkeypatch)
    monkeypatch.setattr("bot.api_client.list_ad_accounts", fake_accounts)
    monkeypatch.setattr("bot.api_client.launch_brief", fail_launch)
    monkeypatch.setattr(brief_card, "Message", _FakeMessage)
    callback = _FakeCallback("launch:7")
    asyncio.run(brief_card.launch_without_creative(callback))

    text, markup = callback.message.answers[-1]
    assert "кабинет" in text.lower()
    assert markup is not None
    datas = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert "nocre_confirm:7:3" in datas
    assert "nocre_cancel" in datas
    assert callback.answered


def test_launch_without_creative_several_cabinets_shows_keyboard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Несколько пригодных кабинетов — показываем выбор, запуск не трогаем."""

    async def fake_accounts(client_id: int | None = None) -> list[AdAccountItem]:
        return [_account(3, title="Первый"), _account(4, title="Второй")]

    async def fail_launch(brief_id: int, ad_account_id: int | None = None) -> CreativeResult:
        raise AssertionError("launch_brief не должен вызываться до выбора кабинета")

    _stub_get_brief(monkeypatch)
    monkeypatch.setattr("bot.api_client.list_ad_accounts", fake_accounts)
    monkeypatch.setattr("bot.api_client.launch_brief", fail_launch)
    monkeypatch.setattr(brief_card, "Message", _FakeMessage)
    callback = _FakeCallback("launch:7")
    asyncio.run(brief_card.launch_without_creative(callback))

    text, markup = callback.message.answers[-1]
    assert "кабинет" in text.lower()
    assert markup is not None
    datas = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert "adacc:nocre:7:3" in datas
    assert "adacc:nocre:7:4" in datas
    assert callback.answered


def test_launch_without_creative_zero_cabinets_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    """Кабинетов нет вовсе — честный отказ вместо попытки запуска."""

    async def fake_accounts(client_id: int | None = None) -> list[AdAccountItem]:
        return []

    async def fail_launch(brief_id: int, ad_account_id: int | None = None) -> CreativeResult:
        raise AssertionError("launch_brief не должен вызываться без единого кабинета")

    _stub_get_brief(monkeypatch)
    monkeypatch.setattr("bot.api_client.list_ad_accounts", fake_accounts)
    monkeypatch.setattr("bot.api_client.launch_brief", fail_launch)
    monkeypatch.setattr(brief_card, "Message", _FakeMessage)
    callback = _FakeCallback("launch:7")
    asyncio.run(brief_card.launch_without_creative(callback))

    assert any("нет рекламного кабинета" in text for text, _ in callback.message.answers)
    assert callback.answered


def test_picked_cabinet_for_launch_shows_confirmation(monkeypatch: pytest.MonkeyPatch) -> None:
    """После выбора кабинета из клавиатуры показываем карточку, а не запускаем сразу."""

    async def fake_accounts(client_id: int | None = None) -> list[AdAccountItem]:
        return [_account(3, title="Первый"), _account(4, title="Второй")]

    async def fail_launch(brief_id: int, ad_account_id: int | None = None) -> CreativeResult:
        raise AssertionError("launch_brief не должен вызываться до подтверждения")

    _stub_get_brief(monkeypatch)
    monkeypatch.setattr("bot.api_client.list_ad_accounts", fake_accounts)
    monkeypatch.setattr("bot.api_client.launch_brief", fail_launch)
    monkeypatch.setattr(brief_card, "Message", _FakeMessage)
    callback = _FakeCallback("adacc:nocre:7:4")
    asyncio.run(brief_card.picked_cabinet_for_launch(callback))

    text, markup = callback.message.answers[-1]
    assert "Второй" in text
    assert markup is not None
    datas = [b.callback_data for row in markup.inline_keyboard for b in row]
    assert "nocre_confirm:7:4" in datas
    assert callback.answered


def test_picked_cabinet_for_launch_filters_by_brief_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ревью 2.5: список кабинетов запрашивается для клиента ЭТОГО брифа, не всего
    пула — иначе по старому/повторному колбэку можно вытащить в карточку кабинет
    чужого клиента (ядро отклонит запуск, но карточка соврёт про привязку)."""
    captured: dict[str, Any] = {}

    async def fake_accounts(client_id: int | None = None) -> list[AdAccountItem]:
        captured["client_id"] = client_id
        return [_account(3, title="Первый"), _account(4, title="Второй")]

    _stub_get_brief(monkeypatch, _card(client_id=42))
    monkeypatch.setattr("bot.api_client.list_ad_accounts", fake_accounts)
    monkeypatch.setattr(brief_card, "Message", _FakeMessage)
    callback = _FakeCallback("adacc:nocre:7:4")
    asyncio.run(brief_card.picked_cabinet_for_launch(callback))

    assert captured["client_id"] == 42


def test_no_creative_confirmation_text_names_the_button(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ревью 2.2: карточка без креатива не должна говорить «Отправка», раз кнопка
    называется «🚀 Запустить» — иначе текст противоречит самой кнопке."""

    async def fake_accounts(client_id: int | None = None) -> list[AdAccountItem]:
        return [_account(3)]

    _stub_get_brief(monkeypatch)
    monkeypatch.setattr("bot.api_client.list_ad_accounts", fake_accounts)
    monkeypatch.setattr(brief_card, "Message", _FakeMessage)
    callback = _FakeCallback("launch:7")
    asyncio.run(brief_card.launch_without_creative(callback))

    text, _markup = callback.message.answers[-1]
    assert "Кампания создастся с выключенными показами, деньги тратиться не начнут." in text
    assert "Отправка запустит" not in text


def test_confirm_launch_without_creative_shows_rejection_in_shared_format(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ревью 2.3: отказ ядра здесь подаётся тем же `⚠️ {причина}`, что и в
    сценарии с креативом (`bot/handlers/creative.py:send_creative`) — один и
    тот же класс отказа не должен звучать по-разному в зависимости от сценария."""

    async def fake_launch(
        brief_id: int, ad_account_id: int | None = None, *, allow_relaunch: bool = False
    ) -> CreativeResult:
        raise CreativeRejected("Конечный рекламодатель кабинета не совпадает с клиентом брифа.")

    monkeypatch.setattr("bot.api_client.launch_brief", fake_launch)
    monkeypatch.setattr(brief_card, "Message", _FakeMessage)
    callback = _FakeCallback("nocre_confirm:7:4")
    asyncio.run(brief_card.confirm_launch_without_creative(callback))

    text, _markup = callback.message.answers[-1]
    assert text == "⚠️ Конечный рекламодатель кабинета не совпадает с клиентом брифа."


def test_confirm_launch_without_creative_reaches_the_core(monkeypatch: pytest.MonkeyPatch) -> None:
    """Подтверждение карточки — единственный путь, которым запуск доезжает до ядра."""
    captured: dict[str, Any] = {}

    async def fake_launch(
        brief_id: int, ad_account_id: int | None = None, *, allow_relaunch: bool = False
    ) -> CreativeResult:
        captured["brief_id"] = brief_id
        captured["ad_account_id"] = ad_account_id
        return CreativeResult(campaign_status="prepared", campaign_id=2, message="🚀 подготовлена")

    monkeypatch.setattr("bot.api_client.launch_brief", fake_launch)
    monkeypatch.setattr(brief_card, "Message", _FakeMessage)
    callback = _FakeCallback("nocre_confirm:7:4")
    asyncio.run(brief_card.confirm_launch_without_creative(callback))

    assert captured == {"brief_id": 7, "ad_account_id": 4}
    assert any("подготовлена" in text for text, _ in callback.message.answers)
    assert callback.answered


def test_cancel_launch_without_creative_does_not_reach_the_core(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Отмена на карточке — в ядро ничего не уходит."""

    async def fail_launch(brief_id: int, ad_account_id: int | None = None) -> CreativeResult:
        raise AssertionError("launch_brief не должен вызываться после отмены")

    monkeypatch.setattr("bot.api_client.launch_brief", fail_launch)
    monkeypatch.setattr(brief_card, "Message", _FakeMessage)
    callback = _FakeCallback("nocre_cancel")
    asyncio.run(brief_card.cancel_launch_without_creative(callback))

    assert any("Отменено" in text for text, _ in callback.message.answers)
    assert callback.answered
