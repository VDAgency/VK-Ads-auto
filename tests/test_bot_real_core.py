"""Бот целиком поверх настоящего ядра: кнопки, экраны и ответы API сходятся (ЕК-8).

Ядро отвечает из базы в памяти, подменены только VK, kotbot и отправка клиентам. Так
тесты ловят и опечатку в `callback_data`, и расхождение бота с ответом API.
"""

from __future__ import annotations

import ast
import asyncio
import io
import re
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import services.client_keys as client_keys
import services.kotbot_cabinets as kotbot_cabinets
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import File, PhotoSize
from bot import core_client, screen, step_secrets
from bot.api_client import CoreUnavailable
from bot.core_client import CoreRefused
from bot.handlers.analytics import _change
from bot.handlers.menu import MENU_BUTTONS
from bot.help_content import STEP_HOWTO
from bot.keyboards import LEGACY_BUTTONS
from config.settings import get_settings
from core.app import create_app
from cryptography.fernet import Fernet
from db.models import (
    AdAccount,
    Brief,
    Campaign,
    Client,
    ClientMaterial,
    Discount,
    KeyRequest,
    Referral,
    Stat,
)
from db.session import get_session
from integrations.adapter import CampaignPartlyStartedError
from integrations.kotbot_http import (
    KotbotAdvertiser,
    KotbotConfirmCabinet,
    KotbotFlowFailed,
    KotbotReauthRequired,
)
from integrations.vk_oauth import VkOAuthInvalidCredentials, VkOAuthToken
from PIL import Image
from pydantic import SecretStr
from services.secret_box import SecretBox
from services.telegram_link import create_link
from services.vk_identity import VkIdentity
from sqlalchemy import select

from tests._clients_db import Maker, database
from tests.test_bot_screen import (  # noqa: F401 — фикстура
    _OPERATOR,
    _Chat,
    _detach_routers,
    _Env,
    run,
)
from tests.test_launch_reliability import _PAYLOAD, FakeVk, _fake_vk  # noqa: F401 — фикстура

REAL_SCREEN = True

_KEYS = ("pair-id-1", "pair-secret-1")
_TAG = re.compile(r"<(/?)(\w+)>")


def _photo() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (1080, 1080), (10, 20, 30)).save(out, format="JPEG")
    return out.getvalue()


class _StrictChat(_Chat):
    """Чат, который отказывает там же, где отказал бы Telegram."""

    def __init__(self) -> None:
        super().__init__()
        self.labels: set[str] = set()
        self.texts: list[str] = []

    async def make_request(self, bot: Any, method: Any, timeout: int | None = None) -> Any:  # noqa: ASYNC109
        text = getattr(method, "text", None) or ""
        if type(method).__name__ in ("SendMessage", "EditMessageText"):
            self.texts.append(text)
            plain = _TAG.sub("", text) if method.parse_mode == "HTML" else text
            assert 0 < len(plain) <= 4096
            if method.parse_mode == "HTML":
                opened: list[str] = []
                for closing, tag in _TAG.findall(text):
                    if closing:
                        assert opened.pop() == tag, text
                    else:
                        opened.append(tag)
                assert not opened and "<" not in plain, text
            markup = method.reply_markup
            for row in getattr(markup, "inline_keyboard", []):
                for button in row:
                    assert button.text.strip(), text
                    assert len((button.callback_data or "").encode()) <= 64, button.callback_data
                    self.labels.add(button.text)
        if type(method).__name__ == "GetFile":
            return File(file_id=method.file_id, file_unique_id="u", file_path="photo.jpg")
        return await super().make_request(bot, method, timeout)

    async def stream_content(self, *args: Any, **kwargs: Any) -> AsyncGenerator[bytes, None]:
        yield _photo()


class _CoreEnv(_Env):
    def __init__(self, maker: Maker) -> None:
        super().__init__(MemoryStorage())
        self.chat: _StrictChat = _StrictChat()
        self.bot.session = self.chat
        self.maker = maker

    async def open(self, *path: str) -> None:
        """Пройти путь от главного меню; каждая кнопка должна быть на экране."""
        await self.write("/menu")
        for data in path:
            assert data in {*self.buttons, *MENU_BUTTONS.values()}, (data, self.buttons, self.text)
            await self.press(data)

    async def jump(self, data: str) -> None:
        """Открыть экран кнопкой уведомления, само уведомление убрать."""
        notice = self.chat.add("уведомление", own=True)
        await self.press(data, notice)
        del self.chat.messages[notice]

    async def guest(self, data: str) -> None:
        await self.press(data, max(self.chat.messages), user_id=777)

    async def photo(self) -> None:
        size = PhotoSize(file_id="f", file_unique_id="u", width=1080, height=1080, file_size=5000)
        await self.write(None, photo=[size])


CoreScenario = Callable[[_CoreEnv], Awaitable[None]]


@pytest.fixture
def core(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Callable[..., None]]:
    settings = get_settings()
    key = Fernet.generate_key().decode()
    for name, value in {
        "vk_ads_secret_key": SecretStr(key),
        "vk_live_campaigns": True,
        "kotbot_base_url": "",
        "userbot_base_url": "",
        "public_base_url": "https://site.test",
        "creatives_dir": str(tmp_path),
        "operator_telegram_ids": frozenset({555}),
    }.items():
        monkeypatch.setattr(settings, name, value)
    space = SimpleNamespace(total=10**12, used=0, free=10**12)
    monkeypatch.setattr("services.materials.shutil.disk_usage", lambda _path: space)

    async def issue(_id: str, secret: str) -> VkOAuthToken:
        if secret != _KEYS[1]:
            raise VkOAuthInvalidCredentials("bad")
        return VkOAuthToken(
            SecretStr("tok-own"), SecretStr("refresh"), datetime.now(UTC) + timedelta(hours=24)
        )

    async def identity(_token: str, **_: object) -> VkIdentity:
        return VkIdentity("10000002", "u@agency_client", "Студия <А&Б>", "active")

    monkeypatch.setattr(client_keys, "request_own_account_token", issue)
    monkeypatch.setattr(client_keys, "fetch_identity", identity)

    def runner(scenario: CoreScenario, *, seed: bool = True) -> None:
        async def main() -> None:
            _detach_routers()
            async with database() as maker:
                if seed:
                    await _seed(maker, key)

                async def session() -> AsyncGenerator[Any, None]:
                    async with maker() as opened:
                        yield opened

                app = create_app()
                app.dependency_overrides[get_session] = session
                transport = httpx.ASGITransport(app=app)

                async def send(_client: Any, request: httpx.Request, **_: Any) -> httpx.Response:
                    assert "/api/v1/" in request.url.path, f"бот пошёл в сеть: {request.url}"
                    response = await transport.handle_async_request(request)
                    response.request = request
                    await response.aread()
                    return response

                monkeypatch.setattr(httpx.AsyncClient, "send", send)
                await scenario(_CoreEnv(maker))

        asyncio.run(main())

    yield runner
    _detach_routers()


async def _seed(maker: Maker, key: str) -> None:
    """Клиент с рекламой, его дубль, архивный, два запроса ключей и ещё десять для страниц."""
    now = datetime.now(UTC)
    ask = {"account_id": 1, "message_text": "Пришлите ключи", "random_id": 1, "sent_at": now}
    spec = {"name": "Подписчики · Тест", "budget_rub": 30000, "term_days": 30}
    async with maker() as session:
        session.add_all(
            [
                Client(id=1, account_id=1, full_name="Анна <b>", email="a@example.com"),
                Client(id=3, account_id=1, full_name="Старый", archived_at=now),
                *(Client(id=n, account_id=1, full_name=f"Клиент {n}") for n in range(10, 20)),
            ]
        )
        await session.flush()
        session.add_all(
            [
                Client(id=2, account_id=1, full_name="Анна Дубль", possible_duplicate_of_id=1),
                AdAccount(
                    id=1,
                    account_id=1,
                    client_id=1,
                    external_id="10000002",
                    title="Студия <А&Б>",
                    token_encrypted=SecretBox(key).encrypt("tok-own"),
                    health="healthy",
                ),
                Brief(id=1, account_id=1, client_id=1, variant="individual", payload=_PAYLOAD),
                Referral(account_id=1, referrer_client_id=1, referred_client_id=10),
                Discount(id=1, account_id=1, client_id=1, percent=10, month="2027-01"),
                KeyRequest(id=1, client_id=10, cabinet_ref="c10", status="sent", **ask),
                KeyRequest(
                    id=2,
                    client_id=11,
                    cabinet_ref="c11",
                    status="review",
                    found_external_id="10000005",
                    found_title="Чужая <студия>",
                    **ask,
                ),
            ]
        )
        await session.flush()
        common = {"account_id": 1, "brief_id": 1, "client_id": 1, "ad_account_id": 1}
        session.add_all(
            [
                Campaign(
                    id=number,
                    objective="subscribers",
                    status=status,
                    external_id=str(776 + number),
                    spec_json=spec,
                    **common,
                )
                for number, status in ((1, "prepared"), (2, "launched"))
            ]
        )
        session.add(
            Stat(account_id=1, campaign_id="778", shows=1000, clicks=20, spent=500, results=5)
        )
        await session.commit()


# --- обход всех кнопок ------------------------------------------------------------

# Необратимые действия и то, что уводит к чужим данным: у них свои тесты.
_SKIP = re.compile(
    r"^(cl:(delok|archive|merge|notdup|matdelok)|adacc:delok|camp:|creative_send|keys:(cancel|"
    r"confirm|reject|sent|send)|adaccbind|ubstatus|set:|an:sync)"
)


def test_every_reachable_button_opens_a_living_screen(core: Any) -> None:
    """Обход бота в ширину: ни одного тупика, «Назад» и меню есть везде."""

    async def scenario(env: _CoreEnv) -> None:
        queue: list[tuple[str, ...]] = [()]
        seen: set[str] = {screen.MENU_CD}
        broken: list[str] = []
        while queue:
            path = queue.pop(0)
            # Экраны `go:` открываются и с уведомления: путь до них можно не повторять.
            start = max((i for i, data in enumerate(path) if data.startswith("go:")), default=0)
            await env.write("/menu")
            for data in path[start:]:
                await (env.jump if data.startswith("go:") else env.press)(data)
            where = " → ".join(path)
            broken += [
                f"{where}: {text}"
                for text in (screen.STALE, "Не получилось выполнить", "Временный сбой")
                if text in env.text
            ]
            home = path[-1:] in ((), ("screen:resume",)) or path[-1].startswith("help:")
            if not home and env.buttons[-1] != screen.MENU_CD:
                broken.append(f"{where}: нет выхода, {env.buttons}")
            for data in [*env.buttons, *([] if path else MENU_BUTTONS.values())]:
                # Номера строк списка ведут на одинаковые экраны: хватит первого клиента.
                if data not in seen and not _SKIP.match(data) and len(path) < 7:
                    seen.add(data)
                    if not re.search(r":1[2-9]\b", data):
                        queue.append((*path, data))
        assert not broken
        assert len(seen) > 150
        technical = re.compile(r"[Бб]риф|[Юю]зер|[Тт]окен|[A-Z]+_[A-Z]+|None|/api/|(?<![/_])\bid\b")
        shown = {
            text[max(0, found.start() - 40) : found.end() + 20]
            for raw in {*env.chat.texts, *env.chat.labels}
            # В случайном коде ссылки может встретиться что угодно.
            for text in [re.sub(r"([?&]t=)[\w-]+", r"\1", raw)]
            for found in technical.finditer(text)
        }
        assert not shown

    core(scenario)


# --- полный рабочий день ----------------------------------------------------------


def test_full_day_from_new_client_to_stopped_ads(core: Any, caplog: Any) -> None:
    """Клиент, анкета, ключи, картинка, кампания, показы, остановка: одно сообщение в чате."""
    caplog.set_level("DEBUG")

    async def scenario(env: _CoreEnv) -> None:
        await env.open("nav:clients", "go:addclient")
        await env.write("Мария <Тест>")
        await env.write("maria@example.com")
        await env.press("cl:create")
        assert "Мария &lt;Тест&gt;" in env.text
        async with env.maker() as session:
            client = (await session.scalars(select(Client))).one()
            number = client.id
        assert {f"go:cinv:{number}", f"go:conn:{number}", f"go:newad:{number}"} <= set(env.buttons)

        await env.press(f"go:newad:{number}")
        assert "ещё нет анкеты" in env.text
        await env.press(f"go:cinv:{number}")
        rows = env.chat.messages[env.screen_id]["markup"].inline_keyboard
        apps = [b.web_app.url for row in rows for b in row if b.web_app]
        assert apps == [f"https://site.test/app?client={number}"]  # заполнить за клиента
        await env.press(f"cl:inv:{number}:individual")
        async with env.maker() as session:
            session.add(
                Brief(id=1, account_id=1, client_id=number, variant="individual", payload=_PAYLOAD)
            )
            await session.commit()

        await env.write("/menu")
        await env.open("nav:clients", "go:clients", f"go:client:{number}", f"go:conn:{number}")
        await env.press(f"conn:keys:{number}")
        await env.write(_KEYS[0])
        await env.write(_KEYS[1])
        assert "подключён" in env.text
        assert await env.state() == (None, {}) and step_secrets.get(555) == {}

        await env.press(f"go:newad:{number}")
        await env.press("brief:1")
        await env.press("creative:1")
        while (await env.state())[0] != "UploadCreative:waiting_media":
            pick = ("adacc:", "goal:")
            await env.press(next(b for b in env.buttons if b.startswith(pick)))
        await env.photo()
        await env.write("Заголовок\nТекст <объявления>")
        await env.press("hashtags_skip")
        assert "выключенными показами" in env.text
        assert FakeVk.calls == []
        await env.press("creative_send")
        assert ("launch", "tok-own") not in FakeVk.calls
        campaign = next(b for b in env.buttons if b.startswith("go:start:")).rsplit(":", 1)[1]

        await env.press(f"go:start:{campaign}")
        assert "Бюджет в день" in env.text and "Рекламный кабинет" in env.text
        assert ("launch", "tok-own") not in FakeVk.calls
        await env.press(f"camp:start:{campaign}")
        assert ("launch", "tok-own") in FakeVk.calls
        assert "показы идут" in env.text or "на проверке" in env.text

        await env.press(f"go:stop:{campaign}")
        await env.press(f"camp:stop:{campaign}")
        assert ("stop", "tok-own") in FakeVk.calls and "остановлена" in env.text
        assert len(env.chat.messages) == 2, "кнопки внизу и экран"

        everything = "\n".join([*env.chat.texts, caplog.text])
        assert not any(secret in everything for secret in _KEYS)

    core(scenario, seed=False)


# --- клиенты ----------------------------------------------------------------------


def test_list_pages_search_and_archive(core: Any) -> None:
    async def scenario(env: _CoreEnv) -> None:
        await env.open("nav:clients", "go:clients")
        assert sum(b.startswith("go:client:") for b in env.buttons) == 8
        await env.press("go:clients~active:2")
        assert sum(b.startswith("go:client:") for b in env.buttons) == 4
        # «Назад» из карточки возвращает на ту же страницу, а не в начало списка.
        await env.press(next(b for b in env.buttons if b.startswith("go:client:")))
        assert env.buttons[-2] == "go:clients~active:2"
        await env.press("go:clients~active:2")
        assert env.buttons[-2] == "nav:clients"

        await env.open("nav:clients", "go:clients~archived:1")
        assert "go:client:3" in env.buttons

        await env.open("nav:clients", "go:findclient")
        await env.write("Дубль")  # SQLite сравнивает русские буквы с учётом регистра
        assert [b for b in env.buttons if b.startswith("go:client:")] == ["go:client:2"]
        await env.open("nav:clients", "go:findclient")
        await env.write("ы" * 200)
        assert "go:findclient" in env.buttons or "никого" in env.text.lower()

    core(scenario)


def test_existing_contact_opens_that_client(core: Any) -> None:
    async def scenario(env: _CoreEnv) -> None:
        await env.open("nav:clients", "go:addclient")
        await env.write("Анна Вторая")
        await env.write("a@example.com")
        if "cl:create" in env.buttons:
            await env.press("cl:create")
        assert "go:client:1" in env.buttons

    core(scenario)


def test_archive_restore_and_delete_need_confirmation(core: Any) -> None:
    async def scenario(env: _CoreEnv) -> None:
        async def find(number: int) -> Client | None:
            async with env.maker() as session:
                return await session.get(Client, number)

        await env.open("nav:clients", "go:clients", "go:client:19", "go:clarch:19")
        before = await find(19)
        assert before is not None and before.archived_at is None
        await env.press("cl:archive:19")
        archived = await find(19)
        assert archived is not None and archived.archived_at is not None
        await env.press("go:client:19")
        await env.press("cl:restore:19")
        restored = await find(19)
        assert restored is not None and restored.archived_at is None

        await env.press("go:clarch:19")
        await env.press("cl:archive:19")
        await env.press("go:cldel:19")
        await env.press("cl:del:19")
        assert await find(19) is not None, "первое подтверждение ничего не стирает"
        await env.press("cl:delok:19")
        assert await find(19) is None

    core(scenario)


def test_merge_shows_what_moves_and_asks_about_email(core: Any) -> None:
    async def scenario(env: _CoreEnv) -> None:
        await env.write("/menu")
        await env.jump("go:dup:2")
        assert "Анна" in env.text and "cl:notdup:2" in env.buttons
        merge = [b for b in env.buttons if b.startswith("cl:merge:")]
        assert merge, env.buttons
        await env.press(next(b for b in merge if b.endswith(":0")))
        async with env.maker() as session:
            left = set(await session.scalars(select(Client.id).where(Client.id.in_([1, 2]))))
        assert len(left) == 1

    core(scenario)


def test_discount_is_applied_and_undone(core: Any) -> None:
    async def scenario(env: _CoreEnv) -> None:
        async def status() -> str:
            async with env.maker() as session:
                row = await session.get(Discount, 1)
                assert row is not None
                return row.status

        await env.write("/menu")
        await env.jump("go:disc:1")
        await env.press("cl:disc:1:1:apply")
        assert await status() == "applied"
        await env.press("cl:disc:1:1:unapply")
        assert await status() == "pending"

    core(scenario)


def test_material_is_saved_and_used_in_ad(core: Any) -> None:
    async def scenario(env: _CoreEnv) -> None:
        await env.write("/menu")
        await env.jump("go:mats:1")
        await env.press("cl:matadd:1")
        await env.photo()
        async with env.maker() as session:
            material = (await session.scalars(select(ClientMaterial))).one()
        await env.press(f"go:mat:1:{material.id}")
        await env.write("/menu")
        await env.jump("brief:1")
        await env.press("creative:1")
        while (await env.state())[0] != "UploadCreative:waiting_media":
            pick = ("adacc:", "goal:")
            await env.press(next(b for b in env.buttons if b.startswith(pick)))
        await env.press("crmat:1")
        await env.press(f"crmat:use:{material.id}")
        await env.write("-")
        await env.press("hashtags_skip")
        await env.press("creative_send")
        if "creative_relaunch:1" in env.buttons:
            await env.press("creative_relaunch:1")
        assert any(b.startswith("go:start:") for b in env.buttons), env.text

    core(scenario)


# --- ключи ------------------------------------------------------------------------


def test_wrong_keys_are_forgotten_and_named(core: Any) -> None:
    async def scenario(env: _CoreEnv) -> None:
        await env.write("/menu")
        await env.jump("go:conn:12")
        await env.press("conn:keys:12")
        await env.write("pair-id-1\nwrong-secret")
        assert "⚠️" in env.text and "conn:keys:12" in env.buttons
        assert step_secrets.get(555) == {} and (await env.state())[1] == {}
        assert len(env.chat.messages) == 2, "кнопки внизу и экран: сообщение с ключами удалено"

        await env.press("conn:keys:12")
        await env.write("pair-id-1")
        state, data = await env.state()
        assert state == "ClientKeys:entering_secret" and data == {"client_id": 12}
        await env.press(f"{screen.HOWTO_PREFIX}enter_keys")
        await env.press("screen:resume")
        assert "Шаг 2 из 2" in env.text
        step_secrets.drop(555)  # бот перезапускался
        await env.write("pair-secret-1")
        assert step_secrets.LOST in env.text

    core(scenario)


# --- аналитика --------------------------------------------------------------------


def test_analytics_periods_dates_and_missing_data(core: Any) -> None:
    async def scenario(env: _CoreEnv) -> None:
        await env.write("/stats")
        for cd in ("go:an:t:0~30d", "go:an:t:0~all"):
            await env.press(cd)
        assert "500" in env.text and "Показы: 1 000" in env.text
        await env.jump("go:an:m:1~all")
        assert "Пока нет данных" in env.text and "0 ₽" not in env.text
        await env.jump("go:an:c:1")
        await env.press("an:dates:c:1")
        await env.write("32.01.2026 - 01.02.2026")
        assert "Не понял" in env.text
        await env.write("01.12.2026 - 15.12.2026")
        assert "go:an:c:1~7d" in env.buttons and "01.12.2026" in env.text
        assert (await env.state())[0] is None

    core(scenario)


# --- клиент и незнакомец ----------------------------------------------------------


def test_link_code_is_spent_only_after_yes(core: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "bot_username", "test_bot")

    async def scenario(env: _CoreEnv) -> None:
        async def linked() -> int | None:
            async with env.maker() as session:
                client = await session.get(Client, 1)
                assert client is not None
                return client.telegram_user_id

        async with env.maker() as session:
            client = await session.get(Client, 1)
            assert client is not None
            code = (await create_link(session, client)).partition("start=")[2]
            await session.commit()

        await env.write(f"/start {code}", user_id=777)
        assert "Подключить этот Telegram" in env.last and "a@example.com" not in env.last
        assert await linked() is None
        await env.guest("guest:help")
        await env.guest("guest:check")
        await env.guest("guest:link")
        assert "подключён" in env.last and await linked() == 777
        assert code not in "".join(env.chat.texts)

        await env.write("/start c_wrongcode", user_id=778)
        assert "⚠️" in env.last

    core(scenario)


@pytest.mark.parametrize(
    "data",
    [
        "go:client:1", "go:clients~active:1", "cl:delok:1", "cl:merge:1:2:1", "cl:disc:1:1:apply",
        "conn:keys:1", "conn:kotbot:1:create", "conn:method:1:kotbot", "camp:start:1",
        "camp:stop:2", "go:start:1", "go:an:t:0", "an:sync:t:0:7d", "set:method:kotbot",
        "set:email", "go:panel_email", "crmat:1", "go:newad", "adacc:delok:1", "go:adacc:1",
    ],
)  # fmt: skip
def test_operator_buttons_do_nothing_for_others(core: Any, data: str) -> None:
    async def scenario(env: _CoreEnv) -> None:
        await env.write("/start", user_id=777)
        await env.guest(data)
        assert "Здравствуйте" in env.last
        assert FakeVk.calls == []
        async with env.maker() as session:
            assert await session.get(Client, 1) is not None
            assert await session.get(Client, 2) is not None

    core(scenario)


# --- «Как это сделать» ------------------------------------------------------------


def test_every_step_has_instruction() -> None:
    from bot.help_content import HOWTO

    from tests.test_bot_screen import _ALL_STATES

    assert {state.state for state in _ALL_STATES} == set(STEP_HOWTO)
    assert set(STEP_HOWTO.values()) <= set(HOWTO)
    assert all(len(text) <= 4096 for text in HOWTO.values())


def test_every_howto_in_code_exists() -> None:
    from bot.help_content import HOWTO

    used: set[str] = set()
    for path in Path("bot").rglob("*.py"):
        used |= set(re.findall(r'howto="(\w+)"', path.read_text(encoding="utf-8")))
    assert used - {"ключ"} <= set(HOWTO)


def _shown_strings(path: Path) -> Iterator[str]:
    """Строки модуля без докстрингов и комментариев."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docs = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
        and node.body
        and isinstance(node.body[0], ast.Expr)
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
            yield node.value


def test_people_never_read_the_word_brief() -> None:
    """Слово «бриф» осталось только в кнопках старой клавиатуры: их бот узнаёт на входе."""
    found = {
        text
        for path in Path("bot").rglob("*.py")
        for text in _shown_strings(path)
        if "бриф" in text.lower()
    }
    assert found == set(LEGACY_BUTTONS)


def test_operator_is_told_that_a_client_link_is_not_for_them(core: Any) -> None:
    async def scenario(env: _CoreEnv) -> None:
        await env.write("/start c_somecode")
        assert "ссылка для клиента" in env.text and "Главное меню" in env.text

    core(scenario)


# --- автомат kotbot ---------------------------------------------------------------
# Ответы экрана по отдельности: ядро подменено. Вся цепочка через ядро — ниже.


def _kotbot_core(monkeypatch: pytest.MonkeyPatch, *answers: Any) -> list[tuple[str, Any]]:
    """Ответы автомата по очереди; экран подключения показывает «ждём ключи»."""
    queue, calls = list(answers), []
    view = {
        "state": "waiting_keys",
        "state_title": "Ждём ключи",
        "method": "kotbot",
        "method_title": "Через kotbot",
        "method_is_default": True,
        "methods": [],
        "ad_account": None,
        "request": {
            "id": 5,
            "status": "draft",
            "cabinet_ref": None,
            "cabinet_title": "Анна",
            "sent_at": None,
            "channel": "vk_personal",
            "repeated_at": None,
            "last_error": None,
            "message_text": "Пришлите ключи <срочно>",
        },
    }

    async def request(method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        if "/kotbot/" in path:
            calls.append((path.rsplit("/", 1)[1], kwargs["json"]))
            answer = queue.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return {"candidates": [], "connection": view, **answer}
        if path.endswith("/connection"):
            return view
        return {"display_name": "Анна", "archived_at": None, "connection": view}

    monkeypatch.setattr("bot.core_client.request", request)
    return calls


def test_kotbot_asks_which_cabinet_is_right(
    run: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    found = [{"external_ref": f"{n}@agency_client", "title": f"Анна {n}"} for n in (1, 2)]
    ask = {"outcome": "confirm_cabinet", "candidates": found}
    calls = _kotbot_core(monkeypatch, ask, {"outcome": "sent"}, ask, {"outcome": "queued"})

    async def scenario(env: _Env) -> None:
        for choice in ("conn:pick:1", "conn:pick:none"):
            await env.write("/menu")
            notice = env.chat.add("уведомление", own=True)
            await env.press("go:conn:7", notice)
            del env.chat.messages[notice]
            await env.press("conn:kotbot:7:repeat")
            assert "непонятно, этого ли он клиента" in env.text
            await env.press("howto:kotbot_pick")
            await env.press("screen:resume")
            await env.press(choice)
            assert (await env.state()) == (None, {})
        refs = [item["external_ref"] for item in found]
        assert calls == [
            ("repeat", {}),
            ("create", {"confirm_ref": refs[1]}),
            ("repeat", {}),
            ("create", {"reject_refs": refs}),
        ]

    run(scenario)


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ({"outcome": "copy_text"}, "Пришлите ключи &lt;срочно&gt;"),
        ({"outcome": "cancelled"}, "Запрос отменён"),
        ({"outcome": "failed"}, "Не получилось"),
        (CoreRefused("too_early", "", {}), "⚠️"),
        (CoreUnavailable("down"), "недоступен"),
    ],
)
def test_kotbot_outcomes_leave_a_way_out(
    run: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    answer: Any,
    expected: str,
) -> None:
    _kotbot_core(monkeypatch, answer)

    async def scenario(env: _Env) -> None:
        await env.write("/menu")
        notice = env.chat.add("уведомление", own=True)
        await env.press("go:conn:7", notice)
        del env.chat.messages[notice]
        await env.press("conn:kotbot:7:repeat")
        assert expected in env.text and env.buttons[-1] == screen.MENU_CD

    run(scenario)


# --- ключи и почта: отказы --------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "button", "shared"),
    [("needs_operator", "conn:take", True), ("vk_unavailable", "conn:again", False)],
)
def test_client_keys_survive_a_question(
    run: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    code: str,
    button: str,
    shared: bool,
) -> None:
    """Ответ «решите сами» не заставляет вводить ключи заново, в хранилище их нет."""
    _kotbot_core(monkeypatch)
    screens, sent = core_client.request, []

    async def request(method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        if not path.endswith("/keys"):
            return await screens(method, path, **kwargs)
        sent.append(kwargs["json"])
        if len(sent) == 1:
            raise CoreRefused(code, "Нужно решение.", {})
        return {}

    monkeypatch.setattr("bot.core_client.request", request)

    async def scenario(env: _Env) -> None:
        await env.write("/menu")
        notice = env.chat.add("уведомление", own=True)
        await env.press("go:conn:7", notice)
        del env.chat.messages[notice]
        await env.press("conn:keys:7")
        for secret in ("fake-oauth-id", "fake-oauth-secret"):
            assert await env.write(secret) not in env.chat.messages
        assert "fake-oauth" not in str(await env.state())
        await env.press(button)
        assert [item["take_shared"] for item in sent] == [False, shared]
        assert sent[1]["client_secret"] == "fake-oauth-secret"
        assert "подключён" in env.text and step_secrets._values == {}

    run(scenario)


def test_panel_email_is_saved_only_after_the_button(
    run: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    async def request(method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        calls.append(path)
        if path == "/admin/me":
            return {"password_set": True, "email": None}
        if path.endswith("/confirm") and calls.count(path) == 1:
            raise CoreUnavailable("down")
        return {"email_pending": "owner@example.com"}

    monkeypatch.setattr("bot.core_client.request", request)

    async def scenario(env: _Env) -> None:
        await env.write("/menu")
        await env.press("nav:settings")
        await env.press("go:panel_email")
        await env.write("owner@example.com")
        assert calls[-1] == "/operator/email" and "owner@example.com" in env.text
        await env.press("set:email")
        assert "недоступен" in env.text
        await env.press("set:email")
        assert "подтверждена" in env.text and calls[-1] == "/operator/email/confirm"

    run(scenario)


# --- деньги: включение и остановка без ответа --------------------------------------


def _lose_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ядро выполнило действие, но ответ до бота не дошёл."""
    real = core_client.request

    async def request(method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        answer = await real(method, path, **kwargs)
        if path.endswith(("/start", "/stop")):
            raise CoreUnavailable("ReadTimeout")
        return answer

    monkeypatch.setattr("bot.core_client.request", request)


def test_uncertain_start_can_be_stopped_at_once(core: Any) -> None:
    async def scenario(env: _CoreEnv) -> None:
        FakeVk.launch_error = CampaignPartlyStartedError("x")
        FakeVk.stop_error = RuntimeError("y")
        await env.write("/menu")
        await env.jump("go:start:1")
        await env.press("camp:start:1")
        assert "могут идти и тратить деньги" in env.text
        assert "go:stop:1" in env.buttons

        # Остановка тоже не прошла: повторить можно с этого же экрана.
        await env.press("go:stop:1")
        await env.press("camp:stop:1")
        assert "показы могут продолжаться" in env.text and "go:stop:1" in env.buttons

        # Экран включения, открытый позже, тоже ведёт к остановке.
        await env.jump("go:start:1")
        assert "уже включены" in env.text and "go:stop:1" in env.buttons

        FakeVk.stop_error = None
        await env.press("go:stop:1")
        await env.press("camp:stop:1")
        assert "остановлена в VK" in env.text and "go:start:1" in env.buttons

    core(scenario)


def test_rejected_start_says_nothing_is_running(core: Any) -> None:
    async def scenario(env: _CoreEnv) -> None:
        FakeVk.launch_error = RuntimeError("x")
        await env.write("/menu")
        await env.jump("go:start:1")
        await env.press("camp:start:1")
        assert "Показы не включены" in env.text
        assert "go:start:1" in env.buttons and "go:stop:1" not in env.buttons

    core(scenario)


def test_lost_answers_warn_about_money(core: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _lose_answers(monkeypatch)

    async def scenario(env: _CoreEnv) -> None:
        await env.write("/menu")
        await env.jump("go:start:1")
        await env.press("camp:start:1")
        assert "Показы могли включиться" in env.text
        assert {"go:stop:1", "go:campaign:1"} <= set(env.buttons)
        assert "camp:start:1" not in env.buttons, "повторять вслепую нельзя"

        await env.press("go:stop:1")
        await env.press("camp:stop:1")
        assert "могут продолжаться" in env.text and "go:stop:1" in env.buttons

    core(scenario)


def test_stop_of_a_campaign_that_never_reached_vk_is_honest(core: Any) -> None:
    async def scenario(env: _CoreEnv) -> None:
        async with env.maker() as session:
            campaign = await session.get_one(Campaign, 2)
            campaign.external_id = None
            await session.commit()
        await env.write("/stop_campaign 2")
        await env.press("camp:stop:2")
        assert "В VK её не создавали" in env.text and FakeVk.calls == []

        await env.write("/stop_campaign 999")
        await env.press("camp:stop:999")
        assert "не найдена" in env.text and "go:stop:999" not in env.buttons

    core(scenario)


def test_long_client_name_does_not_hide_the_campaign_state(core: Any) -> None:
    async def scenario(env: _CoreEnv) -> None:
        async with env.maker() as session:
            client = await session.get_one(Client, 1)
            client.full_name = "Общество с ограниченной ответственностью " * 3
            await session.commit()
        await env.write("/menu")
        await env.jump("go:campaigns")
        markup = env.chat.messages[env.screen_id]["markup"]
        labels = {b.callback_data: b.text for row in markup.inline_keyboard for b in row}
        assert labels["go:campaign:1"].startswith("№1 · ⏸ готова, показы выключены")
        assert labels["go:campaign:2"].startswith("№2 · ▶️ показы идут · Общество")

    core(scenario)


# --- автомат kotbot через настоящее ядро --------------------------------------------


class _Kotbot:
    """Сервис kotbot по сценарию: ответы по очереди, исключение вместо ответа — отказ."""

    def __init__(self, created: list[Any], sent: list[Any] | None = None) -> None:
        self.created, self.sent = created, sent or []
        self.calls: list[str] = []

    async def create_advertiser(self, *args: Any, **kwargs: Any) -> KotbotAdvertiser:
        self.calls.append("create")
        await asyncio.sleep(0.01)
        answer: KotbotAdvertiser = self._next(self.created)
        return answer

    async def send_chat_message(self, peer_id: int, text: str) -> int:
        self.calls.append("send")
        answer: int = self._next(self.sent)
        return answer

    @staticmethod
    def _next(queue: list[Any]) -> Any:
        answer = queue.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


_FIRST = KotbotAdvertiser("aaa1@agency_client", "Один")
_SECOND = KotbotAdvertiser("bbb2@agency_client", "Два")


def _kotbot_on(monkeypatch: pytest.MonkeyPatch, service: _Kotbot) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "kotbot_auto_enabled", True)
    monkeypatch.setattr(settings, "kotbot_base_url", "http://kotbot.test")
    monkeypatch.setattr(settings, "kotbot_vk_peer_id", 2000000001)
    monkeypatch.setattr(kotbot_cabinets, "_adapter", lambda _settings: service)


async def _kotbot_client(env: _CoreEnv) -> None:
    async with env.maker() as session:
        client = await session.get_one(Client, 12)
        client.full_name, client.tax_id = "ООО Ромашка", "7707083893"
        client.connection_method = "kotbot"
        await session.commit()
    await env.write("/menu")
    await env.jump("go:conn:12")


async def _kotbot_request(env: _CoreEnv) -> KeyRequest:
    async with env.maker() as session:
        row = await session.scalar(select(KeyRequest).where(KeyRequest.client_id == 12))
        assert row is not None
        return row


def test_kotbot_chain_by_hand(core: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Выбор кабинета, текст для ручной отправки, ожидание, отмена."""
    service = _Kotbot([KotbotConfirmCabinet((_FIRST, _SECOND)), _SECOND], [KotbotReauthRequired()])
    _kotbot_on(monkeypatch, service)

    async def scenario(env: _CoreEnv) -> None:
        await _kotbot_client(env)
        number = env.screen_id
        await asyncio.gather(*(env.press("conn:kotbot:12:create", number) for _ in range(3)))
        assert "непонятно, этого ли он клиента" in env.text and service.calls == ["create"]
        await env.press("conn:pick:1")
        assert "Отправьте просьбу сами" in env.text
        row = await _kotbot_request(env)
        assert row.cabinet_ref == _SECOND.external_ref
        await env.press(f"keys:sent:{row.id}")
        assert "ждём ответ kotbot" in env.text

        # Просьбу отправил человек: бот сам в чат не пишет, и кнопки напоминания нет.
        await env.press("go:conn:12")
        assert "conn:kotbot:12:wait" in env.buttons
        assert "conn:kotbot:12:repeat" not in env.buttons and "напомнить" not in env.text
        await env.press("conn:kotbot:12:wait")
        assert "ждём ответа" in env.text
        await env.press("conn:off:12")
        await env.press("conn:kotbot:12:cancel")
        assert "Запрос отменён" in env.text and "conn:kotbot:12:create" in env.buttons

    core(scenario)


def test_kotbot_is_reminded_only_once(core: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    service = _Kotbot([_SECOND], [7, 8])
    _kotbot_on(monkeypatch, service)

    async def scenario(env: _CoreEnv) -> None:
        await _kotbot_client(env)
        await env.press("conn:kotbot:12:create")
        assert "получил просьбу" in env.text
        await env.press("conn:kotbot:12:repeat")
        assert "через 30 минут" in env.text
        async with env.maker() as session:
            row = await session.get_one(KeyRequest, (await _kotbot_request(env)).id)
            row.sent_at = datetime.now(UTC) - timedelta(hours=1)
            await session.commit()
        await env.jump("go:conn:12")
        await env.press("conn:kotbot:12:repeat")
        assert service.calls == ["create", "send", "send"]
        assert "conn:kotbot:12:repeat" not in env.buttons

    core(scenario)


def test_stopped_kotbot_notice_opens_a_living_request(
    core: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _kotbot_on(monkeypatch, _Kotbot([KotbotFlowFailed("cabinet_pending"), _SECOND], [7]))

    async def scenario(env: _CoreEnv) -> None:
        await _kotbot_client(env)
        await env.press("conn:kotbot:12:create")
        number = (await _kotbot_request(env)).id
        await env.jump(f"go:key:{number}")
        assert "не удалось создать" in env.text and "ещё не показал" in env.text
        # Ключи к несозданному кабинету ядро не примет: таких кнопок нет.
        assert not [data for data in env.buttons if data.startswith("keys:")]
        await env.press("go:conn:12")
        await env.press("conn:kotbot:12:repeat")
        await env.jump(f"go:key:{number}")
        assert "ждём ответ kotbot" in env.text and "go:conn:12" in env.buttons
        await env.jump("go:keys")
        assert f"keys:open:{number}" in env.buttons

    core(scenario)


def test_busy_kotbot_says_that_nothing_has_started(
    core: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _kotbot_on(monkeypatch, _Kotbot([]))
    monkeypatch.setattr(kotbot_cabinets, "_chains", kotbot_cabinets.MAX_CHAINS)

    async def scenario(env: _CoreEnv) -> None:
        await _kotbot_client(env)
        await env.press("conn:kotbot:12:create")
        assert "Сейчас создаются другие кабинеты" in env.text
        assert "Уже выполняется" not in env.text and "conn:kotbot:12:create" in env.buttons

    core(scenario)


def test_switched_off_method_says_why_instead_of_a_dead_button(core: Any) -> None:
    async def scenario(env: _CoreEnv) -> None:
        await env.jump("go:conn:12")  # способ из настроек: kotbot, а он выключен
        assert "сейчас недоступен" in env.text and "выключено" in env.text
        assert "conn:kotbot:12:create" not in env.buttons
        assert "go:method:12" in env.buttons

    core(scenario)


@pytest.mark.parametrize(
    ("percent", "shown"),
    [(54.5, " (+55%)"), (-54.5, " (−55%)"), (-0.2, " (+0%)"), (None, "")],
)
def test_change_is_rounded_like_on_the_site(percent: float | None, shown: str) -> None:
    assert _change(percent) == shown


def test_method_change_asks_before_cancelling_the_request(
    core: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _kotbot_on(monkeypatch, _Kotbot([_SECOND], [7]))

    async def scenario(env: _CoreEnv) -> None:
        await _kotbot_client(env)
        await env.press("conn:kotbot:12:create")
        await env.press("go:method:12")
        await env.press("conn:method:12:client_keys")
        assert "будет отменён" in env.text
        assert (await _kotbot_request(env)).status == "sent"
        await env.press("conn:methodok:12:client_keys")
        assert "Способ изменён" in env.text
        assert (await _kotbot_request(env)).status == "cancelled"
        # Запроса больше нет: терять нечего, вопрос не нужен.
        await env.press("go:method:12")
        await env.press("conn:method:12:kotbot")
        assert "Способ изменён" in env.text

    core(scenario)


# --- клиент и подсказки на экранах с секретом ---------------------------------------


def test_double_yes_keeps_the_good_news(core: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "bot_username", "test_bot")

    async def scenario(env: _CoreEnv) -> None:
        async with env.maker() as session:
            client = await session.get_one(Client, 1)
            code = (await create_link(session, client)).partition("start=")[2]
            await session.commit()
        await env.write(f"/start {code}", user_id=777)
        number = max(env.chat.messages)
        await asyncio.gather(
            *(env.press("guest:link", number, user_id=777) for _ in range(3)),
        )
        assert "Telegram подключён" in env.last
        async with env.maker() as session:
            assert (await session.get_one(Client, 1)).telegram_user_id == 777
        # Следующая, уже потраченная ссылка честно называется устаревшей.
        await env.write(f"/start {code}", user_id=777)
        assert "устарела" in env.last

    core(scenario)


def test_help_on_the_sign_in_link_screen(core: Any) -> None:
    async def scenario(env: _CoreEnv) -> None:
        await env.write("/menu")
        await env.jump("go:admin")
        assert "token=" in env.text and "howto:panel_link" in env.buttons
        await env.press("howto:panel_link")
        assert "token=" not in env.text
        await env.press(env.buttons[-2])
        assert "token=" in env.text
        assert "token=" not in str(await screen._load(env.bot, _OPERATOR))

    core(scenario)


def test_help_on_the_telegram_code_step_keeps_the_digits(
    core: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("bot.api_client.userbot_configured", lambda: True)

    async def status(_user: int) -> Any:
        return SimpleNamespace(authorized=False, unreachable=False)

    async def start(_user: int, _phone: str) -> str:
        return "fake-hash"

    monkeypatch.setattr("bot.api_client.userbot_status", status)
    monkeypatch.setattr("bot.api_client.userbot_start_auth", start)

    async def scenario(env: _CoreEnv) -> None:
        await env.write("/link_userbot")
        await env.write("+70000000000")
        await env.press("code:d:1")
        await env.press("code:d:2")
        await env.press("howto:userbot_phone")
        assert "Наберите код кнопками" in env.text
        await env.press(env.buttons[-2])
        assert "Код: 1 2" in env.text and "code:ok" in env.buttons
        assert (await env.state())[0] == "LinkUserbot:entering_code"

    core(scenario)
