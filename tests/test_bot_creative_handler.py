"""Тесты хендлера загрузки креатива: FSM медиа → описание → отправка (триггер РК)."""

from __future__ import annotations

import asyncio
import io
from types import SimpleNamespace
from typing import Any

import pytest
from bot.api_client import (
    AdAccountItem,
    BriefCard,
    CreativeRejected,
    CreativeResult,
    HashtagRejected,
)
from bot.handlers import creative
from bot.states import UploadCreative


def _account(**over: Any) -> AdAccountItem:
    base: dict[str, Any] = {
        "id": 1,
        "title": "Студия «Пример»",
        "external_id": "10000001",
        "username": None,
        "token_tail": "0000",
        "advertiser_kind": "owner",
        "advertiser_name": None,
        "advertiser_inn": None,
        "status": "active",
        "health": "healthy",
        "health_checked_at": None,
        "health_error": None,
        "balance_rub": None,
        "is_usable": True,
    }
    base.update(over)
    return AdAccountItem(**base)


def _card(**over: Any) -> BriefCard:
    base: dict[str, Any] = {
        "brief_id": 7,
        "variant": "individual",
        "status": "received",
        "client_name": "Иван Петров",
        "client_email": None,
        "client_phone": None,
        "client_telegram": None,
        "fields": [],
        "has_creative": False,
        "campaign_status": None,
        "client_id": 42,
    }
    base.update(over)
    return BriefCard(**base)


def _stub_get_brief(monkeypatch: pytest.MonkeyPatch, card: BriefCard | None = None) -> None:
    async def fake(brief_id: int) -> BriefCard:
        return card or _card(brief_id=brief_id)

    monkeypatch.setattr("bot.api_client.get_brief", fake)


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
    def __init__(self, text: str = "", photo: Any = None, video: Any = None) -> None:
        self.text = text
        self.photo = photo
        self.video = video
        self.document = None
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


class _FakeBot:
    """Bot-заглушка: download возвращает поток байтов по file_id."""

    def __init__(self, payload: bytes = b"\xff\xd8\xff\x00") -> None:
        self.payload = payload
        self.downloaded: list[str] = []

    async def download(self, file_id: str) -> io.BytesIO:
        self.downloaded.append(file_id)
        return io.BytesIO(self.payload)


def _photo(size: int = 1000) -> Any:
    return SimpleNamespace(file_id="fid", width=800, height=800, file_size=size)


def test_start_creative_asks_for_cabinet_first(monkeypatch: pytest.MonkeyPatch) -> None:
    """Запуск начинается с выбора кабинета и цели (spec 2026-07-27 §9).

    Раньше здесь сразу просили медиа; теперь материалы запрашиваются только
    после того, как выяснилось, что запускать вообще есть куда.
    """
    monkeypatch.setattr(creative, "Message", _FakeMessage)
    _stub_get_brief(monkeypatch)

    async def no_accounts(client_id: int | None = None) -> list[Any]:
        return []

    monkeypatch.setattr("bot.api_client.list_ad_accounts", no_accounts)
    callback = _FakeCallback("creative:7")
    state = _FakeState()
    asyncio.run(creative.start_creative(callback, state))

    assert state.state is None
    assert any("нет рекламного кабинета" in text for text, _ in callback.message.answers)


def test_got_media_photo_advances_to_description() -> None:
    state = _FakeState()
    state.state = UploadCreative.waiting_media
    state.data = {"brief_id": 7}
    message = _FakeMessage(photo=[_photo()])
    asyncio.run(creative.got_media(message, state))

    assert state.state == UploadCreative.waiting_description
    assert state.data["file_id"] == "fid"
    assert state.data["media_type"] == "photo"
    assert state.data["width"] == 800


def test_got_media_too_big_stays() -> None:
    state = _FakeState()
    state.state = UploadCreative.waiting_media
    state.data = {"brief_id": 7}
    message = _FakeMessage(photo=[_photo(size=21 * 1024 * 1024)])  # >20 МБ
    asyncio.run(creative.got_media(message, state))

    assert state.state == UploadCreative.waiting_media  # не продвинулись
    assert any("20 МБ" in text for text, _ in message.answers)


def test_got_media_non_media_asks_again() -> None:
    state = _FakeState()
    state.state = UploadCreative.waiting_media
    message = _FakeMessage(text="просто текст")
    asyncio.run(creative.got_media(message, state))

    assert state.state == UploadCreative.waiting_media
    assert message.answers


def test_got_description_asks_hashtags_choice() -> None:
    """После описания бот сначала спрашивает про хэштеги (Task 5), а не сразу
    показывает подтверждение запуска — единственный вызов ядра должен нести
    уже готовую строку хэштегов."""
    state = _FakeState()
    state.state = UploadCreative.waiting_description
    state.data = {
        "brief_id": 7,
        "file_id": "fid",
        "media_type": "photo",
        "width": 800,
        "height": 800,
        "ad_account_id": 1,
        "ad_account_title": "Студия «Пример»",
    }
    message = _FakeMessage(text="Заголовок\nТекст объявления")
    asyncio.run(creative.got_description(message, state))

    assert state.state == UploadCreative.waiting_hashtags_choice
    assert state.data["title"] == "Заголовок"
    assert state.data["body"] == "Текст объявления"
    text, markup = message.answers[-1]
    assert "хэштег" in text.lower()
    assert markup is not None  # кнопки «Добавить» / «Без хэштегов»


def test_skip_hashtags_shows_launch_confirmation(monkeypatch: pytest.MonkeyPatch) -> None:
    """«Без хэштегов» ведёт прямо к подтверждению запуска, как раньше без этого шага."""
    monkeypatch.setattr(creative, "Message", _FakeMessage)
    _stub_get_brief(monkeypatch)
    state = _FakeState()
    state.state = UploadCreative.waiting_hashtags_choice
    state.data = {
        "brief_id": 7,
        "file_id": "fid",
        "media_type": "photo",
        "width": 800,
        "height": 800,
        "ad_account_id": 1,
        "ad_account_title": "Студия «Пример»",
        "title": "Заголовок",
        "body": "Текст объявления",
    }
    callback = _FakeCallback("hashtags_skip")
    asyncio.run(creative.skip_hashtags(callback, state))

    assert state.data.get("hashtags") is None
    text, markup = callback.message.answers[-1]
    assert markup is not None  # клавиатура подтверждения
    assert "Заголовок" in text
    assert "Текст объявления" in text


def test_choose_add_hashtags_asks_for_input(monkeypatch: pytest.MonkeyPatch) -> None:
    """«Добавить» переводит в состояние ввода строки хэштегов."""
    monkeypatch.setattr(creative, "Message", _FakeMessage)
    state = _FakeState()
    state.state = UploadCreative.waiting_hashtags_choice
    state.data = {"brief_id": 7}
    callback = _FakeCallback("hashtags_add")
    asyncio.run(creative.ask_hashtags(callback, state))

    assert state.state == UploadCreative.waiting_hashtags
    text, markup = callback.message.answers[-1]
    assert markup is not None  # кнопка «Без хэштегов» как путь наружу


def test_got_hashtags_shows_confirmation_with_tags(monkeypatch: pytest.MonkeyPatch) -> None:
    """Введённая строка хэштегов запоминается как есть и попадает в карточку
    подтверждения — нормализацию делает только ядро."""
    _stub_get_brief(monkeypatch)
    state = _FakeState()
    state.state = UploadCreative.waiting_hashtags
    state.data = {
        "brief_id": 7,
        "file_id": "fid",
        "media_type": "photo",
        "width": 800,
        "height": 800,
        "ad_account_id": 1,
        "ad_account_title": "Студия «Пример»",
        "title": "",
        "body": "",
    }
    message = _FakeMessage(text="кофе, утро")
    asyncio.run(creative.got_hashtags(message, state))

    assert state.data["hashtags"] == "кофе, утро"
    text, markup = message.answers[-1]
    assert markup is not None
    assert "кофе, утро" in text


def test_send_creative_uploads_and_confirms(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    async def fake_upload(
        brief_id: int,
        media_b64: str,
        media_type: str,
        width: int,
        height: int,
        title: str,
        body: str,
        **kwargs: Any,
    ) -> CreativeResult:
        captured.update(brief_id=brief_id, media_type=media_type, title=title)
        return CreativeResult(campaign_status="prepared", campaign_id=5, message="🚀 подготовлена")

    monkeypatch.setattr("bot.api_client.upload_creative", fake_upload)
    monkeypatch.setattr(creative, "Message", _FakeMessage)
    state = _FakeState()
    state.state = UploadCreative.waiting_description
    state.data = {
        "brief_id": 7,
        "file_id": "fid",
        "media_type": "photo",
        "width": 800,
        "height": 800,
        "title": "T",
        "body": "B",
    }
    callback = _FakeCallback("creative_send")
    bot = _FakeBot()
    asyncio.run(creative.send_creative(callback, state, bot))

    assert bot.downloaded == ["fid"]
    assert captured["brief_id"] == 7
    assert state.state is None
    text, markup = callback.message.answers[-1]
    assert "подготовлена" in text
    assert markup is not None  # карточка с кнопками


def test_send_creative_passes_hashtags(monkeypatch: pytest.MonkeyPatch) -> None:
    """Строка хэштегов из FSM уходит в ядро тем же вызовом, что медиа и описание."""
    captured: dict[str, Any] = {}

    async def fake_upload(
        brief_id: int,
        media_b64: str,
        media_type: str,
        width: int,
        height: int,
        title: str,
        body: str,
        **kwargs: Any,
    ) -> CreativeResult:
        captured.update(kwargs)
        return CreativeResult(campaign_status="prepared", campaign_id=5, message="🚀 подготовлена")

    monkeypatch.setattr("bot.api_client.upload_creative", fake_upload)
    monkeypatch.setattr(creative, "Message", _FakeMessage)
    state = _FakeState()
    state.state = UploadCreative.waiting_hashtags
    state.data = {
        "brief_id": 7,
        "file_id": "fid",
        "media_type": "photo",
        "width": 800,
        "height": 800,
        "title": "T",
        "body": "B",
        "hashtags": "кофе утро",
    }
    callback = _FakeCallback("creative_send")
    asyncio.run(creative.send_creative(callback, state, _FakeBot()))

    assert captured["hashtags"] == "кофе утро"


def test_send_creative_hashtag_rejected_stays_for_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Отказ ядра по хэштегам возвращает оператора к вводу строки, а не сбрасывает
    весь сценарий загрузки креатива (медиа и описание уже приняты)."""

    async def fake_upload(*args: Any, **kwargs: Any) -> CreativeResult:
        raise HashtagRejected("В хэштегах разрешены только буквы, цифры и «_».")

    monkeypatch.setattr("bot.api_client.upload_creative", fake_upload)
    monkeypatch.setattr(creative, "Message", _FakeMessage)
    state = _FakeState()
    state.state = UploadCreative.waiting_hashtags
    state.data = {
        "brief_id": 7,
        "file_id": "fid",
        "media_type": "photo",
        "width": 800,
        "height": 800,
        "title": "",
        "body": "",
        "hashtags": "кофе!",
    }
    callback = _FakeCallback("creative_send")
    asyncio.run(creative.send_creative(callback, state, _FakeBot()))

    assert state.state == UploadCreative.waiting_hashtags  # не сбрасываем сценарий
    text, markup = callback.message.answers[-1]
    assert "буквы, цифры" in text
    assert markup is not None  # кнопка «Без хэштегов»


def test_send_creative_rejected_shows_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_upload(*args: Any, **kwargs: Any) -> CreativeResult:
        raise CreativeRejected("Минимальный размер 600×600.")

    monkeypatch.setattr("bot.api_client.upload_creative", fake_upload)
    monkeypatch.setattr(creative, "Message", _FakeMessage)
    state = _FakeState()
    state.state = UploadCreative.waiting_description
    state.data = {
        "brief_id": 7,
        "file_id": "fid",
        "media_type": "photo",
        "width": 100,
        "height": 100,
        "title": "",
        "body": "",
    }
    callback = _FakeCallback("creative_send")
    asyncio.run(creative.send_creative(callback, state, _FakeBot()))

    assert state.state is None
    assert any("600" in text for text, _ in callback.message.answers)


def test_cancel_creative_clears(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(creative, "Message", _FakeMessage)
    state = _FakeState()
    state.state = UploadCreative.waiting_media
    callback = _FakeCallback("creative_cancel")
    asyncio.run(creative.cancel_creative(callback, state))

    assert state.state is None
    assert any("Отменено" in text for text, _ in callback.message.answers)


def test_ask_goal_escapes_cabinet_title_with_html_special_chars() -> None:
    """Заголовок кабинета приходит из VK и может содержать `<`/`&` — тот же класс
    бага, что чинили в `/surfaces`: без экранирования Telegram отклоняет весь
    `sendMessage` целиком (parse_mode="HTML"), а aiogram эту ошибку молча глотает,
    и оператор не получает вообще никакого ответа."""
    state = _FakeState()
    message = _FakeMessage()
    dangerous_title = "Кабинет <b>Тест</b> & Co"

    asyncio.run(
        creative._ask_goal(message, state, 7, _account(title=dangerous_title))  # type: ignore[arg-type]
    )

    text, _markup = message.answers[-1]
    assert "<b>Тест</b>" not in text  # неэкранированный тег не должен утечь в текст
    assert "&lt;b&gt;Тест&lt;/b&gt;" in text
    assert "&amp; Co" in text


def test_start_creative_escapes_cabinet_title_end_to_end(monkeypatch: pytest.MonkeyPatch) -> None:
    """Тот же дефект, но через боевой путь: один рекламный кабинет с опасным
    заголовком — `start_creative` сразу зовёт `_ask_goal` с этим заголовком."""
    monkeypatch.setattr(creative, "Message", _FakeMessage)
    _stub_get_brief(monkeypatch)
    dangerous_title = "ООО «Ромашка» <script>alert(1)</script> & Партнёры"

    async def one_account(client_id: int | None = None) -> list[Any]:
        return [_account(title=dangerous_title)]

    monkeypatch.setattr("bot.api_client.list_ad_accounts", one_account)
    callback = _FakeCallback("creative:7")
    state = _FakeState()
    asyncio.run(creative.start_creative(callback, state))

    text, _markup = callback.message.answers[-1]
    assert "<script>" not in text
    assert "&lt;script&gt;" in text
    assert "&amp; Партнёры" in text


def test_all_four_goals_are_marked_available() -> None:
    """Логика запуска всех четырёх целей боевая — ни одна кнопка не «серая».

    «Заявка через Senler» технически работает тем же пакетом VK, что и
    «Сообщения» (решение 2026-08-24, tests/test_senler_goal.py) — собственный
    боевой прогон под именем Senler ещё не проведён, но это не блокирует явный
    выбор цели оператором здесь.
    """
    goals_by_code = {code: enabled for code, _, enabled in creative.GOALS}
    assert goals_by_code["lead_form"] is True
    assert goals_by_code["subscribers"] is True
    assert goals_by_code["messages"] is True
    assert goals_by_code["senler"] is True
