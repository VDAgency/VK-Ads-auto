"""Личный чат VK на поддельном браузере: ни VK, ни настоящая сессия не используются."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from kotbot.adsvk_flow import FlowError
from kotbot.browser import FetchedFile, PlaywrightBackend
from kotbot.config import KotbotSettings
from kotbot.selectors import VK_COMPOSER_SEND, VK_LOGIN_INPUT
from kotbot.service import ReauthRequired
from kotbot.store import JournalStore, StateStore
from kotbot.vkchat import MAX_DOCUMENT_BYTES, RequestRefused, VkChat, parse_messages

KEY = Fernet.generate_key().decode("ascii")
PEER = -100
TEXT = "Здравствуйте!\nСоздан кабинет abc1"


def msg(cmid: int, text: str, *, out: bool = False, ts: int | None = None, extra: str = "") -> str:
    time = f' data-ts="{ts}"' if ts is not None else ""
    return (
        f'<div class="ConvoMessage{" ConvoMessage--out" if out else ""}" data-cmid="{cmid}"{time}>'
        f'{extra}<span class="MessageText">{text.replace(chr(10), "<br>")}</span></div>'
    )


def doc(doc_id: str, title: str = "api.json", host: str = "https://vk.com") -> str:
    return f'<a href="{host}/doc{doc_id}?hash=x">{title}</a>'


class FakeVk:
    """Поддельные VK и браузер сразу: страница, контекст, браузер и запускатор."""

    def __init__(self) -> None:
        self.messages = [msg(1, "Добрый день", ts=1_000)]
        self.url = f"https://vk.ru/im/convo/{PEER}"
        self.login = False
        self.delivers = True
        self.composer_works = True
        self.draft = ""
        self.sent: list[str] = []
        self.visited: list[str] = []
        self.file = FetchedFile(206, "application/json", b"{}")
        self.launches = 0
        self.older: list[list[str]] = []
        self.scrolls = 0
        self.state: bytes | None = None
        self.broken_context = False

    # --- страница
    async def goto(self, url: str, *, wait_until: str = "domcontentloaded") -> None:
        self.visited.append(url)

    def current_url(self) -> str:
        return self.url

    async def html(self) -> str:
        return "<main>" + "".join(self.messages) + "</main>"

    async def content_text(self) -> str:
        return ""

    async def inner_text(self, selector: str) -> str:
        return self.draft

    async def is_visible(self, selector: str) -> bool:
        return self.login if selector == VK_LOGIN_INPUT else True

    async def fill(self, selector: str, value: str) -> None:
        self.draft = value if self.composer_works else value[:3]

    async def click(self, selector: str) -> None:
        assert selector == VK_COMPOSER_SEND
        self.sent.append(self.draft)
        if self.delivers:
            self.messages.append(msg(len(self.messages) + 1, self.draft, out=True))

    async def scroll_to_first(self, selector: str) -> None:
        # Как во «вживую» рисуемом списке: старое появилось, самое новое ушло.
        self.scrolls += 1
        if self.older:
            self.messages = self.older.pop() + self.messages[:1]

    async def type_text(self, selector: str, value: str) -> None:
        raise AssertionError("посимвольный ввод отправил бы сообщение на переводе строки")

    async def wait_for_timeout(self, ms: int) -> None: ...

    async def screenshot(self, path: str) -> None:
        raise AssertionError("личную переписку не снимаем")

    async def fetch(self, url: str, max_bytes: int) -> FetchedFile:
        self.visited.append(url)
        return self.file

    # --- контекст, браузер, запускатор
    async def new_page(self) -> FakeVk:
        return self

    async def storage_state(self) -> bytes:
        return b'{"cookies": ["fresh"]}'

    async def new_context(self, storage_state: bytes | None) -> FakeVk:
        self.state = storage_state
        if self.broken_context:
            self.broken_context = False
            raise RuntimeError("browser crashed")
        return self

    async def close(self) -> None:
        return None

    async def launch(self, *, headless: bool, channel: str, args: Sequence[str]) -> FakeVk:
        self.launches += 1
        return self


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def vk(tmp_path: Path) -> FakeVk:
    StateStore(KEY, str(tmp_path)).save_raw("vk", b'{"cookies": []}')
    return FakeVk()


def _chat(
    tmp_path: Path, vk: FakeVk, clock: Clock | None = None, peer: int | None = PEER
) -> VkChat:
    """Новый экземпляр на том же каталоге равен перезапуску сервиса."""
    settings = KotbotSettings(secret_key=KEY, secrets_dir=str(tmp_path), vk_peer_id=peer)

    async def nothing() -> None: ...

    return VkChat(
        settings,
        PlaywrightBackend(settings, vk),
        StateStore(KEY, str(tmp_path)),
        JournalStore(KEY, str(tmp_path), "vkchat"),
        release_expired=nothing,
        clock=clock or Clock(),
    )


def _refusal(chat: VkChat, peer: int, text: str = TEXT) -> RequestRefused:
    with pytest.raises(RequestRefused) as error:
        asyncio.run(chat.send(peer, text))
    return error.value


def _failed_step(chat: VkChat, text: str = TEXT) -> str:
    with pytest.raises(FlowError) as error:
        asyncio.run(chat.send(PEER, text))
    return error.value.step


def test_send_returns_cmid_and_keeps_session_fresh(tmp_path: Path, vk: FakeVk) -> None:
    assert asyncio.run(_chat(tmp_path, vk).send(PEER, TEXT)) == 2
    assert vk.sent == [TEXT]
    assert vk.visited == [f"https://vk.ru/im/convo/{PEER}"]
    assert StateStore(KEY, str(tmp_path)).load_raw("vk") == b'{"cookies": ["fresh"]}'


def test_same_recent_text_is_not_sent_twice(tmp_path: Path, vk: FakeVk) -> None:
    clock = Clock()
    vk.messages.append(msg(5, TEXT, out=True, ts=int(clock.now) - 3600))
    assert asyncio.run(_chat(tmp_path, vk, clock).send(PEER, TEXT)) == 5
    assert vk.sent == []


@pytest.mark.parametrize(
    "old",
    [msg(5, TEXT, out=True, ts=1_800_000_000 - 3 * 3600 - 1), msg(5, TEXT, ts=1_800_000_000)],
    ids=["older than 3 hours", "incoming"],
)
def test_old_or_foreign_same_text_does_not_block(tmp_path: Path, vk: FakeVk, old: str) -> None:
    vk.messages = [msg(n, "x") for n in range(1, 5)] + [old]
    assert asyncio.run(_chat(tmp_path, vk).send(PEER, TEXT)) == 6


def test_unconfirmed_send_is_never_repeated(tmp_path: Path, vk: FakeVk) -> None:
    clock = Clock()
    vk.delivers = False
    assert _failed_step(_chat(tmp_path, vk, clock)) == "send_unconfirmed"
    clock.now += 600
    assert _failed_step(_chat(tmp_path, vk, clock)) == "send_unconfirmed"
    assert len(vk.sent) == 1


def test_one_message_per_minute_survives_restart(tmp_path: Path, vk: FakeVk) -> None:
    clock = Clock()
    asyncio.run(_chat(tmp_path, vk, clock).send(PEER, TEXT))
    clock.now += 20
    refusal = _refusal(_chat(tmp_path, vk, clock), PEER, "Напоминаем: " + TEXT)
    assert (refusal.status, refusal.code, refusal.retry_after) == (429, "rate_limited", 41)
    clock.now += 41
    assert asyncio.run(_chat(tmp_path, vk, clock).send(PEER, "Напоминаем: " + TEXT)) == 3


@pytest.mark.parametrize("configured", [PEER, None])
def test_only_configured_peer_is_allowed(
    tmp_path: Path, vk: FakeVk, configured: int | None
) -> None:
    refusal = _refusal(_chat(tmp_path, vk, peer=configured), 777)
    assert (refusal.status, refusal.code) == (403, "peer_not_allowed")
    assert vk.launches == 0


def test_another_chat_opened_by_vk_is_a_failure(tmp_path: Path, vk: FakeVk) -> None:
    vk.url = "https://vk.ru/im/convo/777"
    assert _failed_step(_chat(tmp_path, vk)) == "open_chat"
    assert vk.sent == []


def test_unrecognised_markup_is_a_failure(tmp_path: Path, vk: FakeVk) -> None:
    vk.messages = ['<div class="Renamed">текст</div>']
    with pytest.raises(FlowError):
        asyncio.run(_chat(tmp_path, vk).read(PEER))
    assert _failed_step(_chat(tmp_path, vk)) == "open_chat"


def test_truncated_draft_is_not_sent(tmp_path: Path, vk: FakeVk) -> None:
    vk.composer_works = False
    assert _failed_step(_chat(tmp_path, vk)) == "compose_message"
    assert vk.sent == []


def test_lost_session(tmp_path: Path, vk: FakeVk) -> None:
    chat = _chat(tmp_path, vk)
    assert asyncio.run(chat.authorized()) is True
    states = StateStore(KEY, str(tmp_path))
    states.save_raw("vk", b"saved-before-loss")
    vk.login = True
    assert asyncio.run(chat.authorized()) is False
    with pytest.raises(ReauthRequired):
        asyncio.run(chat.send(PEER, TEXT))
    vk.login, vk.url = False, "https://id.vk.ru/auth?app_id=1"
    with pytest.raises(ReauthRequired):
        asyncio.run(chat.read(PEER))
    # Протухшая сессия не перезаписывает сохранённую.
    assert states.load_raw("vk") == b"saved-before-loss"
    assert vk.sent == []


def test_missing_session_needs_operator_without_browser(tmp_path: Path) -> None:
    vk = FakeVk()
    with pytest.raises(ReauthRequired):
        asyncio.run(_chat(tmp_path, vk).read(PEER))
    assert vk.launches == 0


def test_login_finished_while_waiting_is_used(tmp_path: Path, vk: FakeVk) -> None:
    async def scenario() -> None:
        states = StateStore(KEY, str(tmp_path))
        chat = _chat(tmp_path, vk)
        await chat._browser._lock.acquire()  # браузер занят входом оператора
        reading = asyncio.create_task(chat.read(PEER))
        await asyncio.sleep(0.01)
        states.save_raw("vk", b"new-login")
        chat._browser._lock.release()
        await reading

    asyncio.run(scenario())
    assert vk.state == b"new-login"


def test_crashed_browser_is_relaunched(tmp_path: Path, vk: FakeVk) -> None:
    async def scenario() -> None:
        chat = _chat(tmp_path, vk)
        vk.broken_context = True
        with pytest.raises(FlowError):
            await chat.read(PEER)
        assert await chat.read(PEER)

    asyncio.run(scenario())
    assert vk.launches == 2


def test_busy_browser_does_not_hang(
    tmp_path: Path, vk: FakeVk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("kotbot.browser.LOCK_WAIT_SECONDS", 0.01)

    async def scenario() -> str:
        settings = KotbotSettings(secrets_dir=str(tmp_path))
        backend = PlaywrightBackend(settings, vk)
        async with backend.open_session(lambda: b"{}"):
            with pytest.raises(FlowError) as error:
                async with backend.open_session(lambda: b"{}"):
                    pass
        return error.value.step

    assert asyncio.run(scenario()) == "browser_busy"


def test_read_returns_new_messages_with_documents(tmp_path: Path, vk: FakeVk) -> None:
    quote = f'<div class="ConvoMessage__reply" data-cmid="1">цитата {doc("-1_9")}</div>'
    vk.messages.append(
        msg(2, "Держите", extra=quote + doc("-1_7") + doc("-1_8", host="https://e.example"))
    )
    (message,) = asyncio.run(_chat(tmp_path, vk).read(PEER, after_cmid=1))
    assert (message.cmid, message.outgoing, message.text) == (2, False, "Держите")
    assert message.reply_cmid == 1
    # Ни файла из цитаты, ни ссылки на чужой узел.
    assert [(item.id, item.title) for item in message.documents] == [("-1_7", "api.json")]


def test_missing_history_is_scrolled_up(tmp_path: Path, vk: FakeVk) -> None:
    vk.messages = [msg(n, f"m{n}") for n in (8, 9)]
    vk.older = [[msg(n, f"m{n}") for n in (2, 3)], [msg(n, f"m{n}") for n in (5, 6, 7)]]
    found = asyncio.run(_chat(tmp_path, vk).read(PEER, after_cmid=3))
    assert [message.cmid for message in found] == [5, 6, 7, 8, 9]
    assert vk.scrolls == 2


def test_unreachable_history_is_an_explicit_failure(tmp_path: Path, vk: FakeVk) -> None:
    vk.messages = [msg(9, "m9")]
    with pytest.raises(FlowError) as error:
        asyncio.run(_chat(tmp_path, vk).read(PEER, after_cmid=3))
    assert error.value.step == "history_gap"
    assert 0 < vk.scrolls <= 20


def test_document_above_visible_part_is_found(tmp_path: Path, vk: FakeVk) -> None:
    vk.messages = [msg(9, "m9")]
    vk.older = [[msg(5, "", extra=doc("-1_7"))]]
    assert asyncio.run(_chat(tmp_path, vk).document("-1_7")) == b"{}"


def test_document(tmp_path: Path, vk: FakeVk) -> None:
    vk.messages.append(msg(2, "", extra=doc("-1_7")))
    assert asyncio.run(_chat(tmp_path, vk).document("-1_7")) == b"{}"
    assert vk.visited[-1] == "https://vk.com/doc-1_7?hash=x"


@pytest.mark.parametrize(
    ("document_id", "size", "status"), [("-1_7", MAX_DOCUMENT_BYTES + 1, 413), ("-1_8", 1, 404)]
)
def test_refused_document(
    tmp_path: Path, vk: FakeVk, document_id: str, size: int, status: int
) -> None:
    vk.messages.append(msg(2, "", extra=doc("-1_7")))
    vk.file = FetchedFile(206, "application/json", b"x" * size)
    with pytest.raises(RequestRefused) as error:
        asyncio.run(_chat(tmp_path, vk).document(document_id))
    assert error.value.status == status


def test_page_instead_of_document_is_a_failure(tmp_path: Path, vk: FakeVk) -> None:
    vk.messages.append(msg(2, "", extra=doc("-1_7")))
    vk.file = FetchedFile(200, "text/html; charset=utf-8", b"<html>")
    with pytest.raises(FlowError):
        asyncio.run(_chat(tmp_path, vk).document("-1_7"))


def test_message_without_number_is_a_failure() -> None:
    with pytest.raises(FlowError):
        parse_messages('<div class="ConvoMessage"><span class="MessageText">x</span></div>')
