"""Рекламодатель и рекламный кабинет в kotbot обычными HTTP-запросами (spec §6.3, У4).

Главное правило: второй кабинет не создаётся никогда. kotbot называет новый кабинет
сам, наше имя появляется только после переименования, поэтому одного поиска по имени
мало. Перед созданием пишем в журнал список уже существующих кабинетов. Новый берём
сами, только если kotbot подтвердил создание без очереди в этом же вызове и появился
ровно один кабинет. После обрыва новым мог оказаться и кабинет, заведённый человеком для другого
клиента, поэтому выбирает оператор (`ConfirmCabinet`).

Формы запросов известны по разведке в августе 2026 года, этим кодом не проверено вживую.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, TypeVar

import httpx

from kotbot.adsvk_flow import FlowError
from kotbot.config import KotbotSettings
from kotbot.markup import parse_html, squash
from kotbot.selectors import (
    KOTBOT_AUTO_NAME_MARKER,
    KOTBOT_CABINETS_PATH,
    KOTBOT_CARD_CLASS,
    KOTBOT_CARD_ID_CLASS,
    KOTBOT_CARD_NAME_CLASS,
    KOTBOT_CREATE_TAXPAYER_PATH,
    KOTBOT_LOGOUT_MARKER,
    KOTBOT_NEW_CABINET_PATH,
    KOTBOT_RENAME_PATH,
    KOTBOT_TAXPAYER_ITEM_CLASS,
    KOTBOT_TAXPAYER_LIST_CLASS,
)
from kotbot.service import STRATEGIES, ReauthRequired
from kotbot.site import (
    HTTP_TIMEOUT,
    Cookie,
    client_cookies,
    is_anonymous,
    rotated_state,
    session_cookie,
)
from kotbot.store import JournalStore, NotConfiguredError, StateStore

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

# Сколько раз и с какой паузой ждём новый кабинет в списке после создания.
_WAIT_ATTEMPTS = 6
_WAIT_SECONDS = 5.0
# За сутки не появилось ни одного нового кабинета: прошлый запрос не сработал, создаём снова.
_PENDING_TTL_SECONDS = 24 * 3600.0
# Известные виды номера. Всё остальное, например «Кабинет обновляется», ещё не номер.
CABINET_REF_PATTERN = r"^#?(vkads_[0-9]+@vk@[0-9]+|[0-9A-Za-z]+@agency_client)$"
_CABINET_REF = re.compile(CABINET_REF_PATTERN)
# Площадка кабинета видна по ссылке на карточке: в списке лежат и Avito, и Директ.
_PLATFORM_LINK = re.compile(r"^/cabinet/union/([^/]+)/")


@dataclass(frozen=True, slots=True)
class Advertiser:
    """Кабинет клиента в kotbot: номер VK, как его показывает kotbot, и название."""

    external_ref: str
    title: str


@dataclass(frozen=True, slots=True)
class _Card:
    kotbot_id: str
    title: str
    external_ref: str  # пусто, пока kotbot «обновляет» кабинет


class ConfirmCabinet(Exception):
    """Появился кабинет, про который неясно, чей он: выбирает оператор."""

    def __init__(self, candidates: tuple[Advertiser, ...]) -> None:
        super().__init__("confirm_cabinet")
        self.candidates = candidates


class _NotSent(FlowError):
    """Запрос не дошёл до kotbot: повторять безопасно."""


def parse_cards(html: str) -> list[_Card]:
    """Карточки кабинетов со страницы `/cabinet`.

    Пустой или непонятный список считаем сбоем: иначе смена вёрстки выглядела бы как
    «кабинета ещё нет» и привела бы к созданию второго.
    """
    cards: list[_Card] = []
    for node in parse_html(html).by_class(KOTBOT_CARD_CLASS):
        links = [_PLATFORM_LINK.match(item.attrs.get("href", "")) for item in node.walk()]
        if any(link is not None and link[1] != "vkads" for link in links):
            continue
        ids = node.by_class(KOTBOT_CARD_ID_CLASS)
        names = node.by_class(KOTBOT_CARD_NAME_CLASS)
        if not ids or not names or not ids[0].attrs.get("data-id"):
            raise FlowError("list_cabinets")
        ref = squash(ids[0].text())
        cards.append(
            _Card(
                ids[0].attrs["data-id"],
                squash(names[0].text()),
                ref if _CABINET_REF.fullmatch(ref) else "",
            )
        )
    if not cards:
        raise FlowError("list_cabinets")
    return cards


def find_taxpayer(html: str, tax_id: str) -> str | None:
    """Номер рекламодателя с этим ИНН из списка формы (непроверенных в списке нет)."""
    for dropdown in parse_html(html).by_class(KOTBOT_TAXPAYER_LIST_CLASS):
        for item in dropdown.by_class(KOTBOT_TAXPAYER_ITEM_CLASS):
            if item.attrs.get("data-value") and tax_id in re.findall(r"\d+", item.text()):
                return item.attrs["data-value"]
    return None


def taxpayer_form(name: str, tax_id: str) -> dict[str, str]:
    """Поля `create_taxpayer`. ИНН из 10 цифр у компании, из 12 у человека или ИП.

    Телефон форма kotbot спрашивает, в контракте ядра его нет: отправляем пустым.
    Какие поля нужны компании, не проверено вживую.
    """
    last = first = father = ""
    kind = "LEGAL"
    if len(tax_id) == 12:
        person, prefixes = re.subn(
            r"^(ИП|индивидуальный предприниматель)\s+", "", squash(name), flags=re.IGNORECASE
        )
        kind = "INDIVIDUAL" if prefixes else "PHYSICAL"
        parts = person.split(" ", 2)
        if len(parts) < 2:
            raise FlowError("advertiser_name")
        last, first, father = (*parts, "")[:3]
    return {
        "create_taxpayer": "true",
        "tintype": kind,
        "tin": tax_id,
        "lastname": last,
        "firstname": first,
        "fathername": father,
        "phone": "",
        "foreigner_oksm_country_code": "",
        "foreigner_opf": "",
        "foreigner_fullname": "",
        "foreigner_regnumber": tax_id,
    }


class AdvertiserService:
    """Создание и поиск кабинета клиента под учётной записью оператора."""

    def __init__(
        self,
        settings: KotbotSettings,
        states: StateStore,
        journal: JournalStore,
        *,
        relogin: Callable[[], Awaitable[bool]],
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._settings = settings
        self._states = states
        self._journal = journal
        self._relogin = relogin
        self._transport = transport
        self._clock = clock
        self._sleep = sleep
        self._lock = asyncio.Lock()
        # Сессия текущего действия; меняется только под `_lock`.
        self._session: tuple[str, bytes, Cookie] | None = None

    async def find(self, cabinet_name: str) -> Advertiser | None:
        """Кабинет с нашим именем или `None`."""
        async with self._lock:
            return await self._with_relogin(lambda: self._find(cabinet_name))

    async def create(
        self,
        name: str,
        tax_id: str,
        cabinet_name: str,
        confirm_ref: str | None = None,
        reject_refs: Sequence[str] = (),
    ) -> Advertiser:
        """Вернуть кабинет `cabinet_name`, при отсутствии создать. Повтор безопасен.

        `confirm_ref`: номер, который оператор выбрал из `ConfirmCabinet`. С ним новый
        кабинет не создаётся никогда. `reject_refs`: номера, про которые оператор сказал
        «не наш»; они запоминаются, но срок ожидания после обрыва не сокращают.
        """
        form = taxpayer_form(name, tax_id)
        if not self._settings.head_account_id:
            raise NotConfiguredError("KOTBOT_HEAD_ACCOUNT_ID is empty")
        async with self._lock:
            return await self._with_relogin(
                lambda: self._create(form, tax_id, cabinet_name, confirm_ref, reject_refs)
            )

    async def _with_relogin(self, action: Callable[[], Awaitable[_T]]) -> _T:
        """Сессия слетела: один раз войти сохранёнными данными и начать действие заново.

        Повтор создания безопасен: состоявшееся видно по журналу и списку кабинетов.
        """
        try:
            return await action()
        except ReauthRequired:
            if not await self._relogin():
                raise
        return await action()

    async def _find(self, cabinet_name: str) -> Advertiser | None:
        async with self._client() as client:
            cards = await self._cards(client)
            entry = self._journal.load().get("cabinets", {}).get(cabinet_name, {})
            card = self._by_id(cards, entry.get("id")) or self._by_name(cards, cabinet_name)
            if card is None or not card.external_ref:
                return None
            return Advertiser(card.external_ref, card.title)

    async def _create(
        self,
        form: dict[str, str],
        tax_id: str,
        cabinet_name: str,
        confirm_ref: str | None,
        reject_refs: Sequence[str],
    ) -> Advertiser:
        async with self._client() as client:
            cards = await self._cards(client)
            journal = self._journal.load()
            entries: dict[str, dict[str, Any]] = journal.setdefault("cabinets", {})
            if reject_refs and self._reject(cards, entries, cabinet_name, reject_refs):
                self._journal.save(journal)
            card = self._existing(cards, entries, cabinet_name, confirm_ref)
            if card is None:
                self._refuse_if_pending(cards, entries, cabinet_name)
                taxpayer = await self._taxpayer(client, journal, form, tax_id)
                done = await self._submit(client, journal, cards, cabinet_name, taxpayer)
                card = await self._wait_new(client, entries, cabinet_name, adopt=done)
            return await self._finish(client, journal, card, cabinet_name)

    # --- поиск ------------------------------------------------------------------------

    @staticmethod
    def _by_id(cards: list[_Card], kotbot_id: str | None) -> _Card | None:
        return next((card for card in cards if card.kotbot_id == kotbot_id), None)

    @staticmethod
    def _by_name(cards: list[_Card], cabinet_name: str) -> _Card | None:
        found = [card for card in cards if card.title == cabinet_name]
        if len(found) > 1:
            raise FlowError("ambiguous_cabinet")
        return found[0] if found else None

    def _is_pending(self, entry: dict[str, Any]) -> bool:
        """Создание отправлено, чем кончилось, неизвестно."""
        return "id" not in entry and self._clock() - entry["sent_at"] < _PENDING_TTL_SECONDS

    def _existing(
        self,
        cards: list[_Card],
        entries: dict[str, dict[str, Any]],
        cabinet_name: str,
        confirm_ref: str | None,
    ) -> _Card | None:
        """Уже созданный кабинет; `None`: его точно нет и ничего не ждёт выбора."""
        entry = entries.get(cabinet_name)
        if entry is not None and "id" in entry:
            card = self._by_id(cards, entry["id"])
            if card is None:
                # Кабинет создавали, но в списке его нет: решает человек, второй не заводим.
                raise FlowError("cabinet_missing")
            return card
        card = self._by_name(cards, cabinet_name)
        if card is not None:
            return card
        # Возраст записи не важен: кабинет мог появиться и через сутки после обрыва.
        fresh = self._new_cards(cards, entries, cabinet_name) if entry is not None else []
        if confirm_ref is not None:
            for candidate in fresh:
                if candidate.external_ref.lstrip("#") == confirm_ref.lstrip("#"):
                    return candidate
        if fresh or confirm_ref is not None:
            raise self._confirm(fresh)
        return None

    def _reject(
        self,
        cards: list[_Card],
        entries: dict[str, dict[str, Any]],
        cabinet_name: str,
        reject_refs: Sequence[str],
    ) -> bool:
        """Запомнить чужие кабинеты: для этого клиента они как будто были и раньше."""
        entry = entries.get(cabinet_name)
        if entry is None or "id" in entry:
            return False
        refs = {ref.lstrip("#") for ref in reject_refs}
        foreign = [
            card.kotbot_id
            for card in self._new_cards(cards, entries, cabinet_name)
            if card.external_ref.lstrip("#") in refs
        ]
        entry["before"].extend(foreign)
        return bool(foreign)

    @staticmethod
    def _confirm(cards: list[_Card]) -> Exception:
        """Вопрос оператору; без номера выбрать нельзя, поэтому сначала ждём номера."""
        if any(not card.external_ref for card in cards):
            return FlowError("cabinet_updating")
        return ConfirmCabinet(tuple(Advertiser(card.external_ref, card.title) for card in cards))

    @staticmethod
    def _new_cards(
        cards: list[_Card], entries: dict[str, dict[str, Any]], cabinet_name: str
    ) -> list[_Card]:
        """Все кабинеты, которых не было до нашего запроса, под любым названием.

        Кабинет с именем другого нашего клиента уже опознан и сюда не входит.
        """
        known = set(entries[cabinet_name]["before"])
        known.update(entry["id"] for entry in entries.values() if "id" in entry)
        return [card for card in cards if card.kotbot_id not in known and card.title not in entries]

    def _refuse_if_pending(
        self, cards: list[_Card], entries: dict[str, dict[str, Any]], cabinet_name: str
    ) -> None:
        """Не создавать, пока неясна судьба прошлого запроса, своего или чужого.

        При двух незавершённых созданиях новый кабинет достался бы не тому клиенту,
        а это реклама за чужой счёт.
        """
        for other, entry in entries.items():
            if not self._is_pending(entry):
                continue
            if other == cabinet_name:
                raise FlowError("cabinet_pending")
            if self._by_name(cards, other) is None:
                raise FlowError("other_cabinet_pending")

    # --- шаги создания ----------------------------------------------------------------

    async def _taxpayer(
        self, client: httpx.AsyncClient, journal: dict[str, Any], form: dict[str, str], tax_id: str
    ) -> str:
        """Номер рекламодателя: из журнала, из списка kotbot или новый."""
        known: dict[str, str] = journal.setdefault("taxpayers", {})
        if tax_id in known:
            return known[tax_id]
        page = await self._page(client, "find_taxpayer", KOTBOT_NEW_CABINET_PATH)
        taxpayer = find_taxpayer(page, tax_id)
        if taxpayer is None:
            step = "create_taxpayer"
            response = await self._call(client, step, "POST", KOTBOT_CREATE_TAXPAYER_PATH, form)
            created = self._json(response, step).get("taxpayer")
            if not isinstance(created, dict) or not created.get("id"):
                raise FlowError(step)
            taxpayer = str(created["id"])
        known[tax_id] = taxpayer
        self._journal.save(journal)
        return taxpayer

    async def _submit(
        self,
        client: httpx.AsyncClient,
        journal: dict[str, Any],
        cards: list[_Card],
        cabinet_name: str,
        taxpayer: str,
    ) -> bool:
        """Отправить создание; `True`, если kotbot создал кабинет сразу, без очереди.

        Запись в журнале снимаем только при явном отказе.
        """
        step = "create_cabinet"
        entries = journal["cabinets"]
        entries[cabinet_name] = {
            "sent_at": self._clock(),
            "before": [card.kotbot_id for card in cards],
        }
        self._journal.save(journal)
        rejected = False
        try:
            response = await self._call(
                client,
                step,
                "POST",
                KOTBOT_NEW_CABINET_PATH,
                {
                    "create_cabinet": "1",
                    "taxpayer": taxpayer,
                    "accountid": self._settings.head_account_id,
                },
            )
            payload = self._json(response, step)
            if payload.get("status") is not True:
                # `turn` похоже на очередь: исход неясен, считаем, что кабинет может появиться.
                rejected = not payload.get("turn") and (
                    payload.get("status") is False or "error" in payload
                )
                raise FlowError(step)
            return payload.get("queue") is False and not payload.get("turn")
        except (_NotSent, ReauthRequired):
            rejected = True
            raise
        finally:
            if rejected:
                del entries[cabinet_name]
                self._journal.save(journal)

    async def _wait_new(
        self,
        client: httpx.AsyncClient,
        entries: dict[str, dict[str, Any]],
        cabinet_name: str,
        *,
        adopt: bool,
    ) -> _Card:
        """Дождаться нового кабинета; без `adopt` его всегда подтверждает оператор."""
        for _ in range(_WAIT_ATTEMPTS):
            await self._sleep(_WAIT_SECONDS)
            fresh = self._new_cards(await self._cards(client), entries, cabinet_name)
            if not fresh:
                continue
            if adopt and len(fresh) == 1 and KOTBOT_AUTO_NAME_MARKER in fresh[0].title:
                # Единственным мог оказаться кабинет, заведённый руками, а наш опаздывает.
                await self._sleep(_WAIT_SECONDS)
                again = self._new_cards(await self._cards(client), entries, cabinet_name)
                if [card.kotbot_id for card in again] == [fresh[0].kotbot_id]:
                    return again[0]
                fresh = again or fresh
            raise self._confirm(fresh)
        raise FlowError("cabinet_pending")

    async def _finish(
        self, client: httpx.AsyncClient, journal: dict[str, Any], card: _Card, cabinet_name: str
    ) -> Advertiser:
        """Запомнить номер, дать кабинету наше имя и вернуть результат."""
        entry = journal["cabinets"].get(cabinet_name, {})
        if entry.get("id") != card.kotbot_id:
            entry = {"id": card.kotbot_id, "renamed": card.title == cabinet_name}
            journal["cabinets"][cabinet_name] = entry
            self._journal.save(journal)
        title = card.title
        if not entry["renamed"]:
            step = "rename_cabinet"
            response = await self._call(
                client,
                step,
                "POST",
                KOTBOT_RENAME_PATH,
                {"name": cabinet_name, "id": card.kotbot_id},
            )
            if response.text.strip().strip('"') != "ok":
                raise FlowError(step)
            entry["renamed"] = True
            self._journal.save(journal)
            title = cabinet_name
        if not card.external_ref:
            raise FlowError("cabinet_updating")
        return Advertiser(card.external_ref, title)

    # --- HTTP -------------------------------------------------------------------------

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self._settings.site_url,
            cookies=client_cookies(self._load_session()),
            timeout=HTTP_TIMEOUT,
            transport=self._transport,
        )

    def _load_session(self) -> Cookie:
        """Кука входа kotbot.ru из сохранённых сессий; нет живой: нужен вход оператора."""
        host = httpx.URL(self._settings.site_url).host
        for strategy in STRATEGIES:
            state = self._states.load_raw(strategy)
            cookie = session_cookie(state, host, self._clock()) if state is not None else None
            if state is not None and cookie is not None:
                self._session = (strategy, state, cookie)
                return cookie
        raise ReauthRequired("reauth_required")

    def _keep_rotated(self, client: httpx.AsyncClient) -> None:
        """kotbot сменил куку: сохранить новую, если за это время никто не вошёл заново."""
        if self._session is None:
            return
        strategy, state, cookie = self._session
        renewed = rotated_state(state, cookie, client)
        if renewed is None or self._states.load_raw(strategy) != state:
            return
        self._states.save_raw(strategy, renewed[0])
        self._session = (strategy, *renewed)

    async def _call(
        self,
        client: httpx.AsyncClient,
        step: str,
        method: str,
        path: str,
        data: dict[str, str] | None = None,
    ) -> httpx.Response:
        try:
            response = await client.request(method, path, data=data)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise _NotSent(step) from exc
        except httpx.HTTPError as exc:
            raise FlowError(step) from exc
        if is_anonymous(response) or response.status_code in (401, 403):
            logger.warning("kotbot: сессия не принята на шаге %s", step)
            raise ReauthRequired("reauth_required")
        if response.status_code != 200:
            logger.warning("kotbot: шаг %s, ответ %s", step, response.status_code)
            raise FlowError(step)
        self._keep_rotated(client)
        return response

    async def _page(self, client: httpx.AsyncClient, step: str, path: str) -> str:
        """HTML страницы вошедшего пользователя."""
        html = (await self._call(client, step, "GET", path)).text
        if KOTBOT_LOGOUT_MARKER not in html:
            raise FlowError(step)
        return html

    async def _cards(self, client: httpx.AsyncClient) -> list[_Card]:
        return parse_cards(await self._page(client, "list_cabinets", KOTBOT_CABINETS_PATH))

    @staticmethod
    def _json(response: httpx.Response, step: str) -> dict[str, Any]:
        try:
            payload = response.json()
        except ValueError as exc:
            raise FlowError(step) from exc
        if not isinstance(payload, dict):
            raise FlowError(step)
        return payload
