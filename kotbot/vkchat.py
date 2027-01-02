"""Личный чат VK с kotbot через сохранённую браузерную сессию (spec §6.3, У4).

Читаем снимок разметки открытого чата: ключ VK из страницы не достаём. Пишем только в
чат `KOTBOT_VK_PEER_ID`, не чаще раза в минуту и без повторов одного текста.

Разметка чата (`kotbot/selectors.py`) не проверена вживую. Поэтому нераспознанный чат
везде считается сбоем, а нажатие «Отправить» записывается в журнал ДО клика: если
подтверждения не видно, второй раз тот же текст не уйдёт.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

from kotbot.adsvk_flow import FlowError
from kotbot.browser import SETTLE_MS, PageHandle, PlaywrightBackend
from kotbot.config import KotbotSettings
from kotbot.markup import Node, parse_html, squash
from kotbot.selectors import (
    CAPTCHA_MARKER_TEXT,
    VK_BASE,
    VK_CHAT_PATH,
    VK_COMPOSER_INPUT,
    VK_COMPOSER_SEND,
    VK_HOSTS,
    VK_LOGIN_INPUT,
    VK_MESSAGE_CLASS,
    VK_MESSAGE_CMID_ATTR,
    VK_MESSAGE_OUT_CLASS,
    VK_MESSAGE_REPLY_CLASS,
    VK_MESSAGE_TEXT_CLASS,
    VK_MESSAGE_TIME_ATTR,
)
from kotbot.service import ReauthRequired
from kotbot.store import JournalStore, StateStore

logger = logging.getLogger(__name__)

MAX_DOCUMENT_BYTES = 1024 * 1024
_DUPLICATE_WINDOW_SECONDS = 3 * 3600.0
_SEND_INTERVAL_SECONDS = 60.0
# Сколько раз ждём отрисовку чата и появление отправленного сообщения.
_WAIT_ATTEMPTS = 10
# Сколько раз листаем историю вверх за один запрос.
_SCROLL_ATTEMPTS = 10
_VK_STRATEGY = "vk"
_DOCUMENT_PATH = re.compile(r"^/doc(-?\d+_\d+)$")


class RequestRefused(Exception):
    """Запрос отклонён правилами сервиса; `status` и `code` уходят в ответ API."""

    def __init__(self, status: int, code: str, *, retry_after: int | None = None) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.retry_after = retry_after


@dataclass(frozen=True, slots=True)
class Document:
    id: str
    title: str
    url: str


@dataclass(frozen=True, slots=True)
class Message:
    """Сообщение чата. `cmid`: порядковый номер внутри чата."""

    cmid: int
    outgoing: bool
    text: str
    reply_cmid: int | None
    documents: tuple[Document, ...]
    sent_at: float | None  # None: время в разметке не нашлось


def _number(raw: str | None) -> int | None:
    return int(raw) if raw and raw.isdecimal() else None


def _documents(node: Node) -> tuple[Document, ...]:
    found: dict[str, Document] = {}
    for link in node.walk(skip_class=VK_MESSAGE_REPLY_CLASS):
        if link.tag != "a" or not link.attrs.get("href"):
            continue
        url = urljoin(VK_BASE, link.attrs["href"])
        parts = urlsplit(url)
        match = _DOCUMENT_PATH.match(parts.path)
        if match and parts.scheme == "https" and parts.netloc in VK_HOSTS:
            title = squash(link.text()) or "document"
            found.setdefault(match[1], Document(match[1], title, url))
    return tuple(found.values())


def parse_messages(html: str) -> list[Message]:
    """Сообщения открытого чата по возрастанию `cmid`."""
    messages: dict[int, Message] = {}
    for node in parse_html(html).by_class(VK_MESSAGE_CLASS):
        cmid = _number(node.attrs.get(VK_MESSAGE_CMID_ATTR))
        if cmid is None:
            raise FlowError("read_messages")
        replies = node.by_class(VK_MESSAGE_REPLY_CLASS)
        texts = node.by_class(VK_MESSAGE_TEXT_CLASS, skip_class=VK_MESSAGE_REPLY_CLASS)
        messages[cmid] = Message(
            cmid=cmid,
            outgoing=node.has_class(VK_MESSAGE_OUT_CLASS),
            text=texts[0].text().strip() if texts else "",
            reply_cmid=_number(replies[0].attrs.get(VK_MESSAGE_CMID_ATTR)) if replies else None,
            documents=_documents(node),
            sent_at=_number(node.attrs.get(VK_MESSAGE_TIME_ATTR)),
        )
    return [messages[cmid] for cmid in sorted(messages)]


@contextmanager
def _step(name: str) -> Iterator[None]:
    """Любой неожиданный сбой браузера внутри превратить в `FlowError(name)`."""
    try:
        yield
    except (FlowError, ReauthRequired, RequestRefused):
        raise
    except Exception as exc:
        # Текст ошибки Playwright содержит введённые значения: пишем только тип.
        logger.warning("kotbot: чат VK, шаг %s: %s", name, type(exc).__name__)
        raise FlowError(name) from exc


class VkChat:
    """Чтение и отправка сообщений в единственном разрешённом чате."""

    def __init__(
        self,
        settings: KotbotSettings,
        browser: PlaywrightBackend,
        states: StateStore,
        journal: JournalStore,
        *,
        release_expired: Callable[[], Awaitable[None]],
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._peer_id = settings.vk_peer_id
        self._browser = browser
        self._states = states
        self._journal = journal
        # Брошенный на экране кода вход держит браузер, пока его не снимут.
        self._release_expired = release_expired
        self._clock = clock
        self._lock = asyncio.Lock()

    async def authorized(self) -> bool:
        """Открывается ли чат сохранённой сессией. Сбой браузера не равен «нет входа»."""
        try:
            async with self._lock, self._open(self._allowed_peer()):
                return True
        except ReauthRequired:
            return False

    async def read(self, peer_id: int, after_cmid: int = 0) -> list[Message]:
        """Сообщения новее `after_cmid`; без него только видимый конец чата."""
        async with self._lock, self._open(self._allowed_peer(peer_id)) as (page, messages):
            if after_cmid:
                # VK рисует только конец переписки. Неполный ответ хуже ошибки: курсор ядра
                # ушёл бы вперёд, и ответ с ключами потерялся бы молча.
                messages, complete = await self._scroll_up(
                    page, messages, lambda seen: seen[0].cmid <= after_cmid + 1
                )
                if not complete:
                    raise FlowError("history_gap")
            return [message for message in messages if message.cmid > after_cmid]

    async def send(self, peer_id: int, text: str) -> int:
        """Отправить текст и вернуть `cmid`; недавний такой же не дублируется."""
        peer = self._allowed_peer(peer_id)
        wanted = squash(text)
        key = hashlib.sha256(f"{peer}:{wanted}".encode()).hexdigest()
        async with self._lock, self._open(peer) as (page, messages):
            now = self._clock()
            for message in reversed(messages):
                # Время неизвестно: считаем сообщение недавним, лишний раз не пишем.
                recent = (
                    message.sent_at is None or now - message.sent_at < _DUPLICATE_WINDOW_SECONDS
                )
                if message.outgoing and recent and squash(message.text) == wanted:
                    return message.cmid

            sends = {
                known: record
                for known, record in self._journal.load().items()
                if now - record["at"] < _DUPLICATE_WINDOW_SECONDS
            }
            if key in sends:
                if sends[key]["cmid"] is None:
                    raise FlowError("send_unconfirmed")
                return int(sends[key]["cmid"])
            wait = _SEND_INTERVAL_SECONDS - (
                now - max((record["at"] for record in sends.values()), default=0.0)
            )
            if wait > 0:
                raise RequestRefused(429, "rate_limited", retry_after=int(wait) + 1)

            with _step("compose_message"):
                # fill, а не посимвольный ввод: перевод строки с клавиатуры отправил бы
                # сообщение на полуслове.
                await page.fill(VK_COMPOSER_INPUT, text)
                if squash(await page.inner_text(VK_COMPOSER_INPUT)) != wanted:
                    raise FlowError("compose_message")
                if not await page.is_visible(VK_COMPOSER_SEND):
                    raise FlowError("compose_message")

            sends[key] = {"at": now, "cmid": None}
            self._journal.save(sends)
            with _step("send_unconfirmed"):
                await page.click(VK_COMPOSER_SEND)
                for _ in range(_WAIT_ATTEMPTS):
                    await page.wait_for_timeout(SETTLE_MS)
                    for message in parse_messages(await page.html()):
                        if (
                            message.cmid > messages[-1].cmid
                            and message.outgoing
                            and squash(message.text) == wanted
                        ):
                            sends[key]["cmid"] = message.cmid
                            self._journal.save(sends)
                            return message.cmid
            raise FlowError("send_unconfirmed")

    async def document(self, document_id: str) -> bytes:
        """Содержимое файла, приложенного к сообщению чата, до 1 МБ."""

        def urls(seen: list[Message]) -> list[str]:
            return [
                document.url
                for message in seen
                for document in message.documents
                if document.id == document_id
            ]

        async with self._lock, self._open(self._allowed_peer()) as (page, messages):
            # Сообщение с файлом могло уйти вверх, пока ядро до него дошло.
            messages, found = await self._scroll_up(page, messages, lambda seen: bool(urls(seen)))
            if not found:
                raise RequestRefused(404, "document_not_found")
            url = urls(messages)[0]
            with _step("download_document"):
                file = await page.fetch(url, MAX_DOCUMENT_BYTES)
                # Страница вместо файла: вход слетел или VK показал просмотрщик.
                if file.status not in (200, 206) or "text/html" in file.content_type.lower():
                    raise FlowError("download_document")
            if len(file.body) > MAX_DOCUMENT_BYTES:
                raise RequestRefused(413, "document_too_large")
            return file.body

    async def _scroll_up(
        self,
        page: PageHandle,
        messages: list[Message],
        enough: Callable[[list[Message]], bool],
    ) -> tuple[list[Message], bool]:
        """Листать историю вверх, пока не `enough`; вернуть всё увиденное и удалось ли.

        Копим: при прокрутке VK может убирать с экрана новые сообщения.
        """
        seen = {message.cmid: message for message in messages}
        with _step("scroll_history"):
            for _ in range(_SCROLL_ATTEMPTS):
                if enough(messages):
                    return messages, True
                await page.scroll_to_first(f".{VK_MESSAGE_CLASS}")
                await page.wait_for_timeout(SETTLE_MS)
                seen.update({item.cmid: item for item in parse_messages(await page.html())})
                messages = [seen[cmid] for cmid in sorted(seen)]
        return messages, enough(messages)

    # --- открытие чата ----------------------------------------------------------------

    def _allowed_peer(self, peer_id: int | None = None) -> int:
        """Настроенный чат; любой другой, как и ненастроенный, запрещён."""
        if self._peer_id is None or (peer_id is not None and peer_id != self._peer_id):
            raise RequestRefused(403, "peer_not_allowed")
        return self._peer_id

    @asynccontextmanager
    async def _open(self, peer: int) -> AsyncIterator[tuple[PageHandle, list[Message]]]:
        """Открыть чат и отдать страницу с уже прочитанными сообщениями."""
        await self._release_expired()
        async with self._browser.open_session(self._load_state) as (context, page):
            path = VK_CHAT_PATH.format(peer_id=peer)
            with _step("open_chat"):
                await page.goto(f"{VK_BASE}{path}", wait_until="domcontentloaded")
                messages = await self._wait_messages(page, path)
            # Сессия жива: продлеваем её. Сбой здесь не должен отменять само действие.
            try:
                self._states.save_raw(_VK_STRATEGY, await context.storage_state())
            except Exception as exc:
                logger.warning("kotbot: сессия VK не сохранена (%s)", type(exc).__name__)
            yield page, messages

    def _load_state(self) -> bytes:
        state = self._states.load_raw(_VK_STRATEGY)
        if state is None:
            raise ReauthRequired("reauth_required")
        return state

    async def _wait_messages(self, page: PageHandle, path: str) -> list[Message]:
        for _ in range(_WAIT_ATTEMPTS):
            url = urlsplit(page.current_url())
            if (
                (url.hostname or "").startswith("id.vk.")
                or url.path.startswith("/login")
                or await page.is_visible(VK_LOGIN_INPUT)
            ):
                raise ReauthRequired("reauth_required")
            in_chat = url.hostname in VK_HOSTS and url.path.rstrip("/") == path
            if in_chat and parse_messages(await page.html()):
                # Сначала VK может показать запомненную переписку: даём ей обновиться.
                await page.wait_for_timeout(SETTLE_MS)
                messages = parse_messages(await page.html())
                if messages:
                    return messages
            elif CAPTCHA_MARKER_TEXT in await page.content_text():
                raise ReauthRequired("reauth_required")
            await page.wait_for_timeout(SETTLE_MS)
        raise FlowError("open_chat")
