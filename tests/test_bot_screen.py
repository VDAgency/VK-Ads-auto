"""Основа бота целиком, через диспетчер (spec 2027-01-02 §8.1, §8.4, У23; AC15–AC18).

Вместо Telegram — `_Chat`: помнит сообщения личного чата так, как их видит оператор.
"""

from __future__ import annotations

import asyncio
import inspect
import io
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    CallbackQuery,
    Chat,
    Document,
    InaccessibleMessage,
    InlineKeyboardMarkup,
    Message,
    PhotoSize,
    ReplyKeyboardMarkup,
    Update,
    User,
)
from aiohttp import ClientError
from bot import screen, states, step_secrets
from bot.api_client import BriefCard, CoreUnavailable, CreativeResult
from bot.handlers.menu import MENU_BUTTONS, SECTIONS
from bot.key_requests_client import KeyRequestRefused
from bot.keyboards import (
    BTN_PENDING,
    LEGACY_BUTTONS,
    buttons,
    code_keypad,
    launch_confirm_keyboard,
    relaunch_confirm_keyboard,
    relaunch_confirm_keyboard_no_creative,
)
from bot.main import build_dispatcher, build_storage, routers
from redis.exceptions import ConnectionError as RedisConnectionError

REAL_SCREEN = True

_OPERATOR = 555
_STRANGER = 777
_BOT_ID = 42
_NOW = datetime(2027, 1, 2, tzinfo=UTC)


class _Chat(BaseSession):
    """Личный чат: номер сообщения → текст и клавиатура."""

    def __init__(self) -> None:
        super().__init__()
        self.messages: dict[int, dict[str, Any]] = {}
        self.last_id = 0
        self.toasts: list[str] = []
        self.locked: set[int] = set()  # Telegram не даёт изменить или удалить
        self.undeletable: set[int] = set()  # старше 48 часов: изменить можно, удалить нет
        self.too_old = False  # нажатие просрочено, ответить на него нельзя
        self.edit_delay = 0.0

    def add(self, text: str, markup: InlineKeyboardMarkup | None = None, own: bool = False) -> int:
        self.last_id += 1
        self.messages[self.last_id] = {"text": text, "markup": markup, "own": own}
        return self.last_id

    def _refuse(self, method: Any, text: str) -> None:
        raise TelegramBadRequest(method=method, message=text)

    async def make_request(
        self,
        bot: Bot,
        method: Any,
        timeout: int | None = None,  # noqa: ASYNC109 — сигнатура aiogram
    ) -> Any:
        name = type(method).__name__
        if name == "SendMessage":
            number = self.add(method.text, method.reply_markup, own=True)
            return Message(
                message_id=number,
                date=_NOW,
                chat=Chat(id=method.chat_id, type="private"),
                from_user=User(id=_BOT_ID, is_bot=True, first_name="bot"),
                text=method.text,
            ).as_(bot)
        if name == "EditMessageText":
            await asyncio.sleep(self.edit_delay)
            shown = self.messages.get(method.message_id)
            if shown is None or method.message_id in self.locked:
                self._refuse(method, "Bad Request: message can't be edited")
            assert shown is not None
            if (shown["text"], shown["markup"]) == (method.text, method.reply_markup):
                self._refuse(method, "Bad Request: message is not modified")
            shown.update(text=method.text, markup=method.reply_markup)
            return True
        if name == "DeleteMessage":
            if method.message_id not in self.messages:
                self._refuse(method, "Bad Request: message to delete not found")
            if method.message_id in self.locked | self.undeletable:
                self._refuse(method, "Bad Request: message can't be deleted")
            del self.messages[method.message_id]
            return True
        if name == "EditMessageReplyMarkup":
            if method.message_id in self.locked:
                self._refuse(method, "Bad Request: message can't be edited")
            self.messages[method.message_id]["markup"] = method.reply_markup
            return True
        if name == "AnswerCallbackQuery":
            if self.too_old:
                self._refuse(method, "Bad Request: query is too old and response timeout expired")
            self.toasts.append(method.text or "")
            return True
        if name == "SetMyCommands":
            return True
        raise AssertionError(f"неожиданный запрос {name}")

    async def close(self) -> None: ...

    async def stream_content(self, *args: Any, **kwargs: Any) -> AsyncGenerator[bytes, None]:
        raise AssertionError("скачивания быть не должно")
        yield b""


class _Env:
    """Оператор за клавиатурой: пишет, жмёт кнопки и смотрит в чат."""

    def __init__(self, storage: MemoryStorage) -> None:
        self.chat = _Chat()
        self.bot = Bot("42:TEST", session=self.chat)
        self.storage = storage
        self.dispatcher: Dispatcher = build_dispatcher(storage)
        self._update = 0

    async def _feed(self, **event: Any) -> None:
        self._update += 1
        await self.dispatcher.feed_update(self.bot, Update(update_id=self._update, **event))

    async def write(
        self, text: str | None, user_id: int = _OPERATOR, chat: Chat | None = None, **content: Any
    ) -> int:
        number = self.chat.add(text or "<файл>")
        await self._feed(
            message=Message(
                message_id=number,
                date=_NOW,
                chat=chat or Chat(id=user_id, type="private"),
                from_user=User(id=user_id, is_bot=False, first_name="op"),
                text=text,
                **content,
            )
        )
        return number

    async def press(
        self,
        data: str,
        message_id: int | None = None,
        *,
        inaccessible: bool = False,
        user_id: int = _OPERATOR,
    ) -> None:
        if message_id is None and data in MENU_BUTTONS.values() and data not in self.buttons:
            await self.section(data)
            return
        number = message_id or self.screen_id
        chat = Chat(id=user_id, type="private")
        message: Any = (
            InaccessibleMessage(chat=chat, message_id=number, date=0)
            if inaccessible
            else Message(
                message_id=number,
                date=_NOW,
                chat=chat,
                from_user=User(id=_BOT_ID, is_bot=True, first_name="bot"),
                text="x",
            )
        )
        await self._feed(
            callback_query=CallbackQuery(
                id="1",
                from_user=User(id=user_id, is_bot=False, first_name="op"),
                chat_instance="1",
                message=message,
                data=data,
            )
        )

    async def draw(self, text: str, markup: InlineKeyboardMarkup | None = None) -> int:
        """Показать в рабочем сообщении нужный тесту экран."""
        await self.write("/menu")
        number = max(self.chat.messages)
        await screen.show(self.own(number), text, markup)
        return number

    def own(self, number: int) -> Message:
        return Message(
            message_id=number,
            date=_NOW,
            chat=Chat(id=_OPERATOR, type="private"),
            from_user=User(id=_BOT_ID, is_bot=True, first_name="bot"),
        ).as_(self.bot)

    @property
    def last(self) -> str:
        """Текст нижнего сообщения чата."""
        return str(self.chat.messages[max(self.chat.messages)]["text"])

    @property
    def keyboards(self) -> dict[int, ReplyKeyboardMarkup]:
        """Сообщения, с которыми пришли кнопки под строкой ввода."""
        shown = {number: message["markup"] for number, message in self.chat.messages.items()}
        return {n: markup for n, markup in shown.items() if isinstance(markup, ReplyKeyboardMarkup)}

    @property
    def screen_id(self) -> int:
        """Номер единственного сообщения чата, не считая кнопок под строкой ввода."""
        assert len(self.keyboards) <= 1, self.chat.messages
        (number,) = self.chat.messages.keys() - self.keyboards.keys()
        return number

    async def section(self, data: str) -> None:
        """Нажать раздел под строкой ввода."""
        (markup,) = self.keyboards.values()
        titles = [button.text for row in markup.keyboard for button in row]
        await self.write(next(title for title in titles if MENU_BUTTONS[title] == data))

    @property
    def text(self) -> str:
        return str(self.chat.messages[self.screen_id]["text"])

    @property
    def buttons(self) -> list[str]:
        markup = self.chat.messages[self.screen_id]["markup"]
        return [b.callback_data for row in markup.inline_keyboard for b in row if b.callback_data]

    def _key(self) -> StorageKey:
        return StorageKey(bot_id=_BOT_ID, chat_id=_OPERATOR, user_id=_OPERATOR)

    async def enter(self, state: State, **data: Any) -> None:
        await self.storage.set_state(self._key(), state)
        await self.storage.set_data(self._key(), data)

    async def state(self) -> tuple[str | None, dict[str, Any]]:
        return (
            await self.storage.get_state(self._key()),
            dict(await self.storage.get_data(self._key())),
        )


def _detach_routers() -> None:
    # Роутеры — синглтоны модулей: без отвязки второй диспетчер за процесс не собрать.
    for router in routers():
        router._parent_router = None


_CREATED = CreativeResult(campaign_status="prepared", campaign_id=12, message="Кампания создана")

Scenario = Callable[[_Env], Awaitable[None]]


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[Scenario], None]]:
    """Прогнать сценарий на чистом чате. Сеть закрыта: ядро бот видит только в заглушках."""

    async def no_network(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("бот пошёл в сеть")

    monkeypatch.setattr(httpx.AsyncClient, "send", no_network)

    def runner(scenario: Scenario) -> None:
        async def main() -> None:
            _detach_routers()
            await scenario(_Env(MemoryStorage()))

        asyncio.run(main())

    yield runner
    _detach_routers()


def _stub(monkeypatch: pytest.MonkeyPatch, name: str, result: Any) -> list[tuple[Any, ...]]:
    calls: list[tuple[Any, ...]] = []

    async def fake(*args: Any, **kwargs: Any) -> Any:
        calls.append(args)
        return result

    monkeypatch.setattr(f"bot.api_client.{name}", fake)
    return calls


# --- одно рабочее сообщение и меню (AC15, AC16) --------------------------------


def test_bottom_menu_is_sent_once_and_renewed_by_start(run: Any) -> None:
    async def scenario(env: _Env) -> None:
        await env.write("/menu")
        (first,) = env.keyboards
        await env.press("nav:clients")
        await env.press(screen.MENU_CD)
        assert list(env.keyboards) == [first], "кнопки уже стоят, второе сообщение ни к чему"
        await env.write("/start")
        (second,) = env.keyboards
        assert second > first and env.screen_id > second

    run(scenario)


def test_bottom_menu_appears_for_operator_who_never_pressed_start(run: Any) -> None:
    """Бот обновился: у оператора висит прежний экран с кнопками разделов под сообщением."""

    async def scenario(env: _Env) -> None:
        await env.write("/menu")
        (number,) = env.keyboards
        del env.chat.messages[number]
        await env.storage.set_data(
            StorageKey(bot_id=_BOT_ID, chat_id=_OPERATOR, user_id=_OPERATOR, destiny="keyboard"), {}
        )
        await env.write("/help")
        assert not env.keyboards
        await env.press(screen.MENU_CD)
        (number,) = env.keyboards
        assert env.screen_id > number

    run(scenario)


def test_bottom_button_opens_section_below_notifications(run: Any) -> None:
    async def scenario(env: _Env) -> None:
        await env.write("/menu")
        old = env.screen_id
        notice = env.chat.add("Пришла анкета", own=True)
        await env.section("nav:clients")
        assert old not in env.chat.messages and max(env.chat.messages) > notice
        assert "Клиенты" in env.last

    run(scenario)


@pytest.mark.parametrize("title", MENU_BUTTONS)
def test_bottom_button_opens_section_and_interrupts_input(run: Any, title: str) -> None:
    async def scenario(env: _Env) -> None:
        await env.write("/set_password")
        assert (await env.state())[0] == states.SetPassword.entering_password.state
        await env.write(title)
        assert await env.state() == (None, {})
        assert title.split(" ", 1)[1] in env.text or "Справочник" in env.text
        if title != "❓ Помощь":
            assert env.buttons[-2:] == [screen.MENU_CD, screen.MENU_CD], "назад — в главное меню"

    run(scenario)


def test_start_opens_menu_with_six_sections(run: Any) -> None:
    async def scenario(env: _Env) -> None:
        await env.write("/start")
        assert "Главное меню" in env.text
        assert env.buttons == ["howto:menu"]
        (below,) = env.keyboards.values()
        assert [[MENU_BUTTONS[button.text] for button in row] for row in below.keyboard] == [
            ["nav:clients", "nav:ads"],
            ["nav:stats", "nav:settings"],
            ["help:menu", "nav:site"],
        ]
        assert below.is_persistent and below.resize_keyboard

    run(scenario)


def test_every_section_has_back_and_menu(run: Any) -> None:
    async def scenario(env: _Env) -> None:
        await env.write("/menu")
        for section in SECTIONS:
            await env.section(section)
            opened = env.screen_id
            assert env.buttons[-2:] == [screen.MENU_CD, screen.MENU_CD]
            await env.press(screen.MENU_CD)
            assert env.screen_id == opened, "кнопка под сообщением меняет его на месте"

    run(scenario)


def test_every_section_button_is_handled(run: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Каждая кнопка разделов открывает экран с «Назад» и «Главное меню»."""
    for name in ("get_pending", "get_recent", "list_ad_accounts"):
        _stub(monkeypatch, name, [])
    monkeypatch.setattr("bot.api_client.userbot_configured", lambda: False)
    monkeypatch.setattr("bot.api_client.kotbot_configured", lambda: False)

    async def no_requests() -> tuple[list[Any], None]:
        return [], None

    monkeypatch.setattr("bot.key_requests_client.list_requests", no_requests)

    async def down(*args: Any, **kwargs: Any) -> Any:
        raise CoreUnavailable("down")

    monkeypatch.setattr("bot.core_client.request", down)

    async def scenario(env: _Env) -> None:
        for cd, section in SECTIONS.items():
            for _, button in section.items:
                await env.write("/menu")
                await env.press(cd)
                await env.press(button)
                assert screen.STALE not in env.text, button
                assert "Не получилось" not in env.text, button
                assert env.buttons[-1] == screen.MENU_CD, button
                assert env.buttons[-2].startswith(("nav:", "go:")), button

    run(scenario)


def test_full_dialog_leaves_one_message(run: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    result = SimpleNamespace(
        status="sent", channel="email", error=None, fallback_text="", fallback_email=None
    )
    calls = _stub(monkeypatch, "create_invite", result)

    async def scenario(env: _Env) -> None:
        await env.write("/menu")
        for button in ("nav:clients", "go:send_brief", "variant:individual"):
            await env.press(button)
        await env.write("client@example.com")
        assert "Отправлено клиенту client@example.com" in env.text
        assert calls == [("individual", "client@example.com", _OPERATOR)]
        assert (await env.state())[0] is None

    run(scenario)


def test_command_moves_screen_below_notification(run: Any) -> None:
    async def scenario(env: _Env) -> None:
        await env.write("/menu")
        old = env.screen_id
        notification = env.chat.add("Пришла анкета", own=True)
        await env.write("/menu")
        assert old not in env.chat.messages
        assert max(env.chat.messages) > notification
        assert len(env.chat.messages) == 3, "кнопки внизу, уведомление и экран"

    run(scenario)


def test_uneditable_message_is_replaced(run: Any) -> None:
    async def scenario(env: _Env) -> None:
        await env.write("/menu")
        old = env.screen_id
        env.chat.locked.add(old)
        await env.press("howto:menu")
        newest = max(env.chat.messages)
        assert newest != old
        assert "С чего начать" in env.chat.messages[newest]["text"]
        # Удалить старое Telegram не дал, но дальше живёт только новое.
        await env.press("nav:menu", newest)
        assert max(env.chat.messages) == newest

    run(scenario)


def test_simultaneous_presses_keep_one_message(run: Any) -> None:
    async def scenario(env: _Env) -> None:
        await env.write("/menu")
        env.chat.locked.add(env.screen_id)  # худший случай: каждое нажатие шлёт новое
        number = env.screen_id
        env.chat.edit_delay = 0.01
        await asyncio.gather(*(env.press("howto:menu", number) for _ in range(3)))
        assert len(env.chat.messages) == 3, "кнопки внизу, старое и одно новое"

    run(scenario)


def test_second_press_does_not_repeat_action(run: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Двойное нажатие «Запустить»: один запуск, его результат остаётся на экране."""
    calls = _stub(monkeypatch, "launch_brief", _CREATED)

    async def scenario(env: _Env) -> None:
        await env.write("/menu")
        number = env.screen_id
        message = Message(
            message_id=number,
            date=_NOW,
            chat=Chat(id=_OPERATOR, type="private"),
            from_user=User(id=_BOT_ID, is_bot=True, first_name="bot"),
        ).as_(env.bot)
        await screen.show(message, "Запускаем?", launch_confirm_keyboard(7, 3))
        await asyncio.gather(*(env.press("nocre_confirm:7:3", number) for _ in range(2)))
        assert len(calls) == 1
        assert "Кампания создана" in env.text

    run(scenario)


def test_long_text_is_paged_and_keeps_buttons(run: Any) -> None:
    async def scenario(env: _Env) -> None:
        await env.write("/menu")
        message = Message(
            message_id=env.screen_id,
            date=_NOW,
            chat=Chat(id=_OPERATOR, type="private"),
            from_user=User(id=_BOT_ID, is_bot=True, first_name="bot"),
        ).as_(env.bot)
        lines = [f"<b>строка {i}</b> &lt;🙂🙂🙂🙂🙂🙂🙂🙂🙂🙂" for i in range(300)]
        await screen.show(message, "\n".join(lines), parse_mode="HTML")
        seen = ""
        while True:
            assert len(env.text.encode("utf-16-le")) // 2 <= 4096
            assert env.buttons[-1] == screen.MENU_CD
            seen += env.text
            following = [b for b in env.buttons if b.startswith(screen.PAGE_PREFIX)]
            page = int(following[-1].rsplit(":", 1)[1])
            if f"Страница {page + 2} " in env.text:
                break  # на последней странице осталась только кнопка назад
            await env.press(following[-1])
        assert all(f"строка {i} <" in seen for i in range(300))

    run(scenario)


# --- прерывание ввода (AC17) ----------------------------------------------------

_ALL_STATES = [
    state
    for _, group in inspect.getmembers(states, inspect.isclass)
    if issubclass(group, StatesGroup) and group is not StatesGroup
    for state in group.__states__
]


@pytest.mark.parametrize("state", _ALL_STATES, ids=lambda s: s.state)
@pytest.mark.parametrize("text", ["/menu", "/cancel", "/no_such_command", BTN_PENDING])
def test_command_interrupts_every_input(
    run: Any, monkeypatch: pytest.MonkeyPatch, state: State, text: str
) -> None:
    """Ни один шаг не принимает команду за данные: сеть закрыта, состояние очищено."""
    for name in ("get_pending", "get_recent"):
        _stub(monkeypatch, name, [])

    async def scenario(env: _Env) -> None:
        await env.write("/menu")
        await env.enter(state, brief_id=7, request_id=3, variant="individual")
        step_secrets.put(_OPERATOR, login="ops@example.com", code="")
        await env.write(text)
        assert await env.state() == (None, {})
        assert step_secrets.get(_OPERATOR) == {}
        expected = "Ждём анкеты" if text in LEGACY_BUTTONS else "Главное меню"
        assert expected in env.text or "Пока никого не ждём" in env.text

    run(scenario)


def test_menu_and_back_buttons_interrupt_input(run: Any) -> None:
    async def scenario(env: _Env) -> None:
        for button in (screen.MENU_CD, "nav:settings"):
            await env.write("/set_password")
            assert (await env.state())[0] == states.SetPassword.entering_password.state
            assert button in env.buttons
            await env.press(button)
            assert await env.state() == (None, {})

    run(scenario)


def test_notification_button_interrupts_input(run: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _stub(monkeypatch, "list_ad_accounts", [])

    async def scenario(env: _Env) -> None:
        await env.write("/set_password")
        notification = env.chat.add("Кампания остановлена", own=True)
        await env.press("go:cabinets", notification)
        assert (await env.state())[0] is None
        assert notification in env.chat.messages, "уведомление остаётся в чате"
        assert len(env.chat.messages) == 2

    run(scenario)


# --- перезапуск и устаревшие кнопки (AC18, У23) ----------------------------------


def test_dialog_survives_restart(run: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _stub(monkeypatch, "update_brief", None)

    async def scenario(env: _Env) -> None:
        await env.write("/send_brief")
        await env.press("variant:individual")
        _detach_routers()
        restarted = _Env(env.storage)
        restarted.chat = env.chat
        restarted.bot = env.bot
        assert (await restarted.state())[1]["variant"] == "individual"
        result = SimpleNamespace(
            status="sent", channel="email", error=None, fallback_text="", fallback_email=None
        )
        _stub(monkeypatch, "create_invite", result)
        await restarted.write("client@example.com")
        assert "Отправлено" in restarted.text

    run(scenario)
    assert calls == []


@pytest.mark.parametrize(
    "data", ["creative_send", "creative_relaunch:7", "code:d:1", "variant:individual", "nope"]
)
def test_stale_button_opens_menu(run: Any, data: str) -> None:
    async def scenario(env: _Env) -> None:
        old = env.chat.add("Экран из прошлой жизни", own=True)
        await env.press(data, old)
        assert env.chat.toasts[0] == screen.STALE
        assert env.chat.messages.pop(old)["text"] == "Экран из прошлой жизни"
        assert screen.STALE in env.text
        assert "Главное меню" in env.text

    run(scenario)


def test_press_on_inaccessible_message_opens_menu(run: Any) -> None:
    async def scenario(env: _Env) -> None:
        old = env.chat.add("Очень старый экран", own=True)
        env.chat.locked.add(old)
        await env.press("brief:7", old, inaccessible=True)
        assert env.chat.toasts[0] == screen.STALE
        assert "Главное меню" in env.chat.messages[max(env.chat.messages)]["text"]

    run(scenario)


def test_handler_crash_is_reported(run: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    async def broken() -> Any:
        raise KeyError("boom")

    monkeypatch.setattr("bot.api_client.list_ad_accounts", broken)

    async def scenario(env: _Env) -> None:
        await env.write("/cabinets")
        assert "Не получилось" in env.text

    run(scenario)


def test_userbot_code_never_reaches_storage(run: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("bot.api_client.userbot_configured", lambda: True)
    _stub(monkeypatch, "userbot_status", SimpleNamespace(authorized=False))
    _stub(monkeypatch, "userbot_start_auth", "hash-abc")

    async def scenario(env: _Env) -> None:
        await env.write("/link_userbot")
        await env.write("+79990001122")
        for digit in "54321":
            await env.press(f"code:d:{digit}")
        assert "5 4 3 2 1" in env.text
        stored = repr([vars(record) for record in env.storage.storage.values()])
        for secret in ("79990001122", "hash-abc", "5 4 3 2 1", "54321"):
            assert secret not in stored
        step_secrets.drop(_OPERATOR)  # перезапуск
        await env.press("code:ok")
        assert step_secrets.LOST in env.text

    run(scenario)


# --- непонятный текст, инструкция, секреты ---------------------------------------


def test_unknown_text_is_deleted_and_menu_shown(run: Any) -> None:
    async def scenario(env: _Env) -> None:
        await env.write("привет")
        assert "Главное меню" in env.text

    run(scenario)


def test_text_on_button_step_keeps_the_step(run: Any) -> None:
    async def scenario(env: _Env) -> None:
        await env.write("/send_brief")
        await env.write("что-то")
        assert "variant:individual" in env.buttons
        assert (await env.state())[0] == states.SendBrief.choosing_variant.state

    run(scenario)


def test_howto_returns_to_the_same_step(run: Any) -> None:
    async def scenario(env: _Env) -> None:
        await env.write("/send_brief")
        await env.press("variant:community")
        before, step = (env.text, env.buttons), await env.state()
        await env.press("howto:client_contact")
        assert "Какой контакт" in env.text
        assert env.buttons == [screen.RESUME_CD, screen.MENU_CD]
        await env.press(screen.RESUME_CD)
        assert (env.text, env.buttons) == before
        assert await env.state() == step

    run(scenario)


def test_undeleted_secret_is_reported(run: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _stub(monkeypatch, "set_operator_password", None)

    async def me(*_: Any, **__: Any) -> dict[str, Any]:
        return {"email": None}

    monkeypatch.setattr("bot.core_client.request", me)

    async def scenario(env: _Env) -> None:
        await env.write("/set_password")
        env.chat.locked.add(env.chat.last_id + 1)
        await env.write("very-long-password")
        texts = [message["text"] for message in env.chat.messages.values()]
        assert any("Не смог удалить" in text for text in texts)
        assert any("Пароль сохранён" in text for text in texts)

    run(scenario)


def test_stranger_gets_no_operator_menu(run: Any) -> None:
    async def scenario(env: _Env) -> None:
        number = await env.write("/menu", user_id=_STRANGER)
        assert number in env.chat.messages, "чужие сообщения не удаляем"
        assert not any("Главное меню" in m["text"] for m in env.chat.messages.values())

    run(scenario)


def test_private_screen_with_howto_is_rejected(run: Any) -> None:
    async def scenario(env: _Env) -> None:
        await env.write("/menu")
        with pytest.raises(ValueError, match="секрет"):
            await screen.show(SimpleNamespace(), "x", private=True, howto="k")  # type: ignore[arg-type]

    run(scenario)


# --- долгие запросы и запоздалые нажатия ------------------------------------------


@pytest.mark.parametrize("queued", ["nav:menu", "nocre_confirm:7:3", "/menu", "привет"])
def test_queued_action_keeps_launch_result(
    run: Any, monkeypatch: pytest.MonkeyPatch, queued: str
) -> None:
    calls = 0

    async def scenario(env: _Env) -> None:
        started, finish = asyncio.Event(), asyncio.Event()

        async def slow(*args: Any, **kwargs: Any) -> Any:
            nonlocal calls
            calls += 1
            started.set()
            await finish.wait()
            return _CREATED

        monkeypatch.setattr("bot.api_client.launch_brief", slow)
        number = await env.draw("Запускаем?", launch_confirm_keyboard(7, 3))
        launch = asyncio.create_task(env.press("nocre_confirm:7:3", number))
        await started.wait()
        assert env.text.startswith("⏳")
        assert env.buttons == []
        tap = ":" in queued
        later = asyncio.create_task(env.press(queued, number) if tap else env.write(queued))
        await asyncio.sleep(0.05)
        finish.set()
        await asyncio.gather(launch, later)
        assert calls == 1
        assert "Кампания создана" in env.text
        # Следующее нажатие сделано уже по новому экрану и работает.
        await env.press(screen.MENU_CD)
        assert "Главное меню" in env.text

    run(scenario)


def test_crash_during_long_call_does_not_block_chat(
    run: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*args: Any, **kwargs: Any) -> Any:
        raise KeyError("boom")

    monkeypatch.setattr("bot.api_client.launch_brief", broken)

    async def scenario(env: _Env) -> None:
        number = await env.draw("Запускаем?", launch_confirm_keyboard(7, 3))
        await env.press("nocre_confirm:7:3", number)
        assert "Не получилось" in env.text
        await env.write("/menu")
        assert "Главное меню" in env.text

    run(scenario)


def test_fast_keypad_taps_are_not_lost(run: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("bot.api_client.userbot_configured", lambda: True)
    _stub(monkeypatch, "userbot_status", SimpleNamespace(authorized=False))
    _stub(monkeypatch, "userbot_start_auth", "hash-abc")

    async def scenario(env: _Env) -> None:
        await env.write("/link_userbot")
        await env.write("+79990001122")
        env.chat.edit_delay = 0.01
        number = env.screen_id
        await asyncio.gather(*(env.press(f"code:d:{d}", number) for d in "54321"))
        assert "5 4 3 2 1" in env.text

    run(scenario)


def test_busy_screen_keeps_parent(run: Any) -> None:
    async def scenario(env: _Env) -> None:
        number = await env.draw("x")
        await screen.show(env.own(number), "Шаг", back="go:keys")
        await screen.busy(env.own(number))
        await screen.show(env.own(number), "Итог")
        assert env.buttons == ["go:keys", screen.MENU_CD]

    run(scenario)


def test_undeletable_old_screen_loses_buttons(run: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _stub(monkeypatch, "launch_brief", _CREATED)

    async def scenario(env: _Env) -> None:
        old = await env.draw("Запускаем?", launch_confirm_keyboard(7, 3))
        env.chat.undeletable.add(old)
        await env.write("/menu")
        assert env.chat.messages[old]["markup"] is None
        for _ in range(2):  # кнопку успели нажать до снятия клавиатуры
            await env.press("nocre_confirm:7:3", old)
        assert calls == []
        assert "Главное меню" in env.last

    run(scenario)


def test_notification_survives_lost_record(run: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _stub(monkeypatch, "list_ad_accounts", [])

    async def scenario(env: _Env) -> None:
        number = env.chat.add("Пришла анкета", own=True)
        await env.press("go:cabinets", number)
        await env.write("/menu")
        assert env.chat.messages.pop(number)["text"] == "Пришла анкета"
        assert "Главное меню" in env.text

    run(scenario)


def test_expired_press_is_still_processed(run: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, ...]] = []

    async def refuse(*args: Any) -> Any:
        calls.append(args)
        raise KeyRequestRefused("чат закрыт")

    monkeypatch.setattr("bot.key_requests_client.act", refuse)

    async def scenario(env: _Env) -> None:
        number = await env.draw("Запрос", buttons(("Отправить", "keys:send:1")))
        env.chat.too_old = True
        await env.press("keys:send:1", number)
        assert calls == [(1, "send")]
        assert "чат закрыт" in env.text

    run(scenario)


def test_expired_alert_becomes_a_screen(run: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    async def down() -> Any:
        raise CoreUnavailable("x")

    monkeypatch.setattr("bot.api_client.list_ad_accounts", down)

    async def scenario(env: _Env) -> None:
        number = await env.draw("Кабинеты", buttons(("Проверить", "adacc:check")))
        env.chat.too_old = True
        await env.press("adacc:check", number)
        assert "недоступен" in env.text

    run(scenario)


# --- группы, файлы, повторы ---------------------------------------------------------


def test_bot_is_silent_in_groups(run: Any) -> None:
    async def scenario(env: _Env) -> None:
        group = Chat(id=-100, type="supergroup", title="g")
        numbers = [await env.write(t, chat=group) for t in ("коллеги, привет", "/menu")]
        numbers.append(await env.write("кто это?", user_id=_STRANGER, chat=group))
        assert list(env.chat.messages) == numbers

    run(scenario)


_PHOTO: dict[str, Any] = {
    "photo": [PhotoSize(file_id="p", file_unique_id="p", width=1080, height=1080)]
}
_DOCUMENT: dict[str, Any] = {
    "document": Document(file_id="d", file_unique_id="d", mime_type="image/png")
}


@pytest.mark.parametrize("content", [_PHOTO, _DOCUMENT], ids=["photo", "document"])
def test_file_outside_dialog_is_explained(run: Any, content: dict[str, Any]) -> None:
    async def scenario(env: _Env) -> None:
        await env.write("/menu")
        number = await env.write(None, **content)
        assert number in env.chat.messages
        assert len(env.chat.messages) == 3, "кнопки внизу, файл и экран"
        assert "Создать рекламу" in env.last and "ключи" in env.last
        del env.chat.messages[number]
        assert {"go:pending", "go:keys"} <= set(env.buttons)

    run(scenario)


def test_image_sent_as_file_is_explained(run: Any) -> None:
    async def scenario(env: _Env) -> None:
        await env.draw("Пришлите фото")
        await env.enter(states.UploadCreative.waiting_media, brief_id=7)
        await env.write(None, **_DOCUMENT)
        assert "файлом" in env.last
        assert (await env.state())[0] == states.UploadCreative.waiting_media.state

    run(scenario)


def test_album_does_not_become_empty_description(run: Any) -> None:
    async def scenario(env: _Env) -> None:
        await env.draw("Пришлите фото")
        await env.enter(states.UploadCreative.waiting_media, brief_id=7)
        for _ in range(3):
            await env.write(None, media_group_id="1", **_PHOTO)
        state, data = await env.state()
        assert state == states.UploadCreative.waiting_description.state
        assert "title" not in data
        assert "нужен текст" in env.text and "текст рекламы" in env.text

    run(scenario)


def test_repeated_error_is_visible(run: Any) -> None:
    async def scenario(env: _Env) -> None:
        await env.draw("Правки")
        await env.enter(states.EditBrief.entering_edits, brief_id=7)
        seen = []
        for _ in range(3):
            await env.write("без номера")
            seen.append(env.text)
        assert seen[0] != seen[1] != seen[2]
        assert all("Не понял правки" in text for text in seen)

    run(scenario)


# --- ядро недоступно: введённое не теряется -------------------------------------------


def _flaky(monkeypatch: pytest.MonkeyPatch, name: str, result: Any) -> list[tuple[Any, Any]]:
    """Первый вызов падает, дальше ядро отвечает."""
    calls: list[tuple[Any, Any]] = []

    async def fake(*args: Any, **kwargs: Any) -> Any:
        calls.append((args, kwargs))
        if len(calls) == 1:
            raise CoreUnavailable("x")
        return result

    monkeypatch.setattr(f"bot.api_client.{name}", fake)
    return calls


def _card() -> BriefCard:
    return BriefCard(
        brief_id=7,
        variant="individual",
        status="received",
        client_name="Тест",
        client_email=None,
        client_phone=None,
        client_telegram=None,
        fields=[],
        has_creative=False,
        campaign_status=None,
    )


def _retry_button(env: _Env) -> str:
    markup = env.chat.messages[env.screen_id]["markup"]
    found = [b.callback_data for row in markup.inline_keyboard for b in row if "Повтор" in b.text]
    return str(found[0])


def test_edits_survive_core_outage(run: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _flaky(monkeypatch, "update_brief", (_card(), []))

    async def scenario(env: _Env) -> None:
        await env.draw("Правки")
        await env.enter(states.EditBrief.entering_edits, brief_id=7)
        await env.write("1. Иван\n7. Москва")
        await env.press(_retry_button(env))
        assert [args for args, _ in calls] == [(7, {1: "Иван", 7: "Москва"})] * 2
        assert "Анкета №7" in env.text
        assert await env.state() == (None, {})

    run(scenario)


_CREATIVE = {
    "brief_id": 7,
    "file_id": "p",
    "media_type": "photo",
    "width": 1,
    "height": 1,
    "title": "Заголовок",
    "body": "Текст",
    "goal": "subscribers",
    "ad_account_id": 3,
}


def test_creative_survives_core_outage(run: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _flaky(monkeypatch, "upload_creative", _CREATED)

    async def download(*args: Any, **kwargs: Any) -> Any:
        return io.BytesIO(b"x")

    monkeypatch.setattr(Bot, "download", download)

    async def scenario(env: _Env) -> None:
        number = await env.draw("Запускаем?", relaunch_confirm_keyboard(7))
        await env.enter(states.UploadCreative.waiting_hashtags, hashtags="кофе", **_CREATIVE)
        await env.press("creative_relaunch:7", number)
        await env.press(_retry_button(env))
        assert "Кампания создана" in env.text
        # Первый запуск мог дойти до ядра: повтор не должен молча создать второй.
        assert [kwargs["allow_relaunch"] for _, kwargs in calls] == [True, False]
        assert calls[1][1]["hashtags"] == "кофе"
        assert calls[1][0][-2:] == ("Заголовок", "Текст")
        assert await env.state() == (None, {})

    run(scenario)


@pytest.mark.parametrize("error", [TimeoutError(), ClientError("x"), OSError("x")], ids=repr)
def test_failed_download_offers_retry(
    run: Any, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    calls = _stub(monkeypatch, "upload_creative", _CREATED)
    attempts = 0

    async def download(*args: Any, **kwargs: Any) -> Any:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise error
        return io.BytesIO(b"x")

    monkeypatch.setattr(Bot, "download", download)

    async def scenario(env: _Env) -> None:
        number = await env.draw("Запускаем?", buttons(("Запустить", "creative_send")))
        await env.enter(states.UploadCreative.waiting_hashtags, **_CREATIVE)
        await env.press("creative_send", number)
        assert calls == []
        assert _retry_button(env) == "creative_send"
        await env.press("creative_send")
        assert "Кампания создана" in env.text

    run(scenario)


@pytest.mark.parametrize("error", [TimeoutError(), OSError("x"), KeyError("x")], ids=repr)
def test_any_crash_after_busy_draws_screen(
    run: Any, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    async def broken(*args: Any, **kwargs: Any) -> Any:
        raise error

    monkeypatch.setattr("bot.api_client.launch_brief", broken)

    async def scenario(env: _Env) -> None:
        number = await env.draw("Запускаем?", launch_confirm_keyboard(7, 3))
        await env.press("nocre_confirm:7:3", number)
        assert "Не получилось" in env.text
        assert screen.MENU_CD in env.buttons

    run(scenario)


async def _restart_while_busy(env: _Env) -> _Env:
    number = await env.draw("Запускаем?", launch_confirm_keyboard(7, 3))
    await screen.busy(env.own(number), "⏳ Запускаю")
    _detach_routers()
    restarted = _Env(env.storage)
    restarted.chat, restarted.bot = env.chat, env.bot
    return restarted


@pytest.mark.parametrize("text", ["что там?", "/menu", "/stats"])
@pytest.mark.parametrize("state", [None, states.SetPassword.entering_password])
def test_message_after_restart_during_busy_is_answered(
    run: Any, text: str, state: State | None
) -> None:
    async def scenario(old: _Env) -> None:
        env = await _restart_while_busy(old)
        if state:
            await env.enter(state)
        await env.write(text)
        assert "Бот перезапускался" in env.text and "Проверьте кампании" in env.text
        assert "Главное меню" in env.text
        assert await env.state() == (None, {})
        await env.write("/menu")
        assert "перезапускался" not in env.text

    run(scenario)


def test_press_after_restart_during_busy_is_answered(run: Any) -> None:
    async def scenario(old: _Env) -> None:
        env = await _restart_while_busy(old)
        await env.press("nocre_confirm:7:3")
        assert "Бот перезапускался" in env.text
        assert "Главное меню" in env.text

    run(scenario)


def test_file_after_restart_during_busy_stays(run: Any) -> None:
    async def scenario(old: _Env) -> None:
        env = await _restart_while_busy(old)
        await env.enter(states.UploadCreative.waiting_media, brief_id=7)
        number = await env.write(None, **_PHOTO)
        assert number in env.chat.messages
        assert "Бот перезапускался" in env.last

    run(scenario)


def test_hashtags_survive_core_outage(run: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _flaky(monkeypatch, "get_brief", _card())

    async def scenario(env: _Env) -> None:
        await env.draw("Хэштеги")
        await env.enter(states.UploadCreative.waiting_hashtags, **_CREATIVE)
        await env.write("кофе утро")
        await env.press(_retry_button(env))
        assert "Хэштеги: кофе утро" in env.text
        assert "creative_send" in env.buttons

    run(scenario)


def test_launch_without_creative_offers_retry(run: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _flaky(monkeypatch, "launch_brief", _CREATED)

    async def scenario(env: _Env) -> None:
        number = await env.draw("Ещё одну?", relaunch_confirm_keyboard_no_creative(7, 3))
        await env.press("nocre_relaunch:7:3", number)
        await env.press(_retry_button(env))
        assert "Кампания создана" in env.text
        assert [kwargs["allow_relaunch"] for _, kwargs in calls] == [True, False]

    run(scenario)


# --- клавиатура кода -----------------------------------------------


def test_erase_on_empty_code_answers(run: Any) -> None:
    async def scenario(env: _Env) -> None:
        number = await env.draw("Код", code_keypad())
        await env.enter(states.LinkUserbot.entering_code)
        step_secrets.put(_OPERATOR, code="")
        env.chat.toasts.clear()
        await env.press("code:del", number)
        assert len(env.chat.toasts) == 1

    run(scenario)


# --- хранилище --------------------------------------------------------------------


def test_unreachable_redis_falls_back_to_memory(caplog: pytest.LogCaptureFixture) -> None:
    url = "redis://:hidden@127.0.0.1:1/0"
    storage = asyncio.run(build_storage(url, retry_delay=0))
    assert isinstance(storage, MemoryStorage)
    assert "Redis is unreachable" in caplog.text
    assert "hidden" not in caplog.text


def test_storage_failure_is_answered_and_secret_deleted(run: Any) -> None:
    async def scenario(env: _Env) -> None:
        await env.write("/set_password")
        number = env.screen_id

        async def down(*args: Any, **kwargs: Any) -> Any:
            raise RedisConnectionError("down")

        for name in ("get_state", "get_data", "set_state", "set_data"):
            setattr(env.storage, name, down)
        secret = await env.write("my-secret-pass")
        assert secret not in env.chat.messages
        assert "Временный сбой" in env.last
        await env.press(screen.MENU_CD, number)
        assert "Временный сбой" in env.chat.toasts[-1]

    run(scenario)


def test_result_is_shown_when_storage_dies_during_launch(
    run: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario(env: _Env) -> None:
        number = await env.draw("Запускаем?", launch_confirm_keyboard(7, 3))

        async def down(*args: Any, **kwargs: Any) -> Any:
            raise RedisConnectionError("down")

        async def launch(*args: Any, **kwargs: Any) -> Any:
            monkeypatch.setattr(env.storage, "get_data", down)
            monkeypatch.setattr(env.storage, "set_data", down)
            return _CREATED

        monkeypatch.setattr("bot.api_client.launch_brief", launch)
        await env.press("nocre_confirm:7:3", number)
        assert "Кампания создана" in env.last

    run(scenario)


def test_reachable_redis_is_used_with_ttl(monkeypatch: pytest.MonkeyPatch) -> None:
    from aiogram.fsm.storage.redis import RedisStorage

    async def ping(self: Any, **kwargs: Any) -> bool:
        return True

    monkeypatch.setattr("redis.asyncio.Redis.ping", ping)
    storage = asyncio.run(build_storage("redis://127.0.0.1:1/0", retry_delay=0))
    assert isinstance(storage, RedisStorage)
    assert storage.state_ttl and storage.data_ttl
    # Запись о рабочем сообщении лежит под отдельным ключом рядом с состоянием диалога.
    key = StorageKey(bot_id=1, chat_id=2, user_id=2, destiny="screen")
    assert "screen" in storage.key_builder.build(key, "data")
