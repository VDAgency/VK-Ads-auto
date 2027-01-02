"""Автомат kotbot: кабинет клиента, просьба о ключах с личной страницы, разбор ответа.

Спека: docs/superpowers/specs/2027-01-02-unified-contour-design.md, §6.3, У4, У5, У8, У21.

Запрос идёт `creating` → `sent` → `done`. Вызовы сервиса kotbot длятся минутами, поэтому
на это время ни строк, ни транзакции не держим: каждый шаг сохраняем до и после вызова, а
от второго такого же дела защищает `exclusive`. Запрос могли снять, пока шёл вызов, поэтому
после вызова состояние всегда перечитываем и снятый запрос не оживляем.

Функции коммитят сами и сами шлют уведомления, всегда после коммита.
"""

from __future__ import annotations

import hashlib
import itertools
import logging
import re
import secrets
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from config.settings import Settings, get_settings
from db.clients import lock_client
from db.key_requests import (
    CREATE_FAILED,
    CREATING,
    DONE,
    DRAFT,
    OPEN_STATUSES,
    PERSONAL_CHAT,
    REVIEW,
    SENT,
    cancel_client_requests,
    create_key_request,
    ensure_personal_chat,
    exclusive,
    list_cabinet_claims,
    list_creating_requests,
    list_open_key_requests,
    list_unfinished_client_requests,
    lock_key_request,
    lock_open_key_requests,
)
from db.models import Client, KeyRequest
from db.repositories import list_ad_accounts
from integrations.kotbot_http import (
    KotbotAdapter,
    KotbotAdvertiser,
    KotbotChatMessage,
    KotbotConfirmCabinet,
    KotbotDocumentUnavailable,
    KotbotError,
    KotbotFlowFailed,
    KotbotNotStarted,
    KotbotRateLimited,
    KotbotReauthRequired,
)
from integrations.vk_messages import ChatDocument, ChatMessage, DocumentRefused
from integrations.vk_oauth import VkOAuthUnavailable
from sqlalchemy.ext.asyncio import AsyncSession

from services.account_settings import KOTBOT, get_default_method
from services.client_errors import ClientError
from services.clients import normalize_tax_id
from services.connection_done import on_connected
from services.connections import CONNECTED, get_connection
from services.key_requests import (
    CHANNEL_MANUAL,
    CHANNEL_PERSONAL,
    ChatSource,
    KeyRequestView,
    PollReport,
    aware,
    cabinet_key,
    client_name_of,
    compose_message,
    has_auto_deadlines,
    is_auto,
    matches_cabinet,
    secret_box,
    take_message,
)
from services.notifier import NotifyButton, notify_operator
from services.secret_box import NotConfiguredError
from services.vk_identity import VkIdentity, VkUnreachableError

logger = logging.getLogger(__name__)

WARN_AFTER = timedelta(minutes=30)
REPEAT_AFTER = timedelta(hours=2)
# Сервис kotbot узнаёт свой же текст три часа. Позже повтор создал бы второе сообщение.
_SAFE_RESEND = timedelta(hours=2, minutes=45)
# Новый запрос виден опросу раньше, чем нажатие успело его занять.
_FRESH = timedelta(minutes=1)
# Каждое создание на минуты занимает соединение с базой (`exclusive`), а в пуле их 15.
MAX_CHAINS = 3

# Итоги действия для экрана.
OUTCOME_SENT = "sent"
OUTCOME_QUEUED = "queued"
OUTCOME_CONFIRM = "confirm_cabinet"
OUTCOME_COPY_TEXT = "copy_text"
OUTCOME_FAILED = "failed"
OUTCOME_CANCELLED = "cancelled"
OUTCOME_IN_PROGRESS = "in_progress"
OUTCOME_UNCHANGED = "unchanged"

_RESUMABLE = (CREATING, CREATE_FAILED, DRAFT)

_CONFIRM_TEXT = (
    "В kotbot появился новый рекламный кабинет, но неясно, чей он. Выберите кабинет этого "
    "клиента или ответьте «Не наш»."
)
_PENDING_TEXT = (
    "kotbot ещё не показал новый рекламный кабинет. Подождите и нажмите «Повторить»: в течение "
    "суток второй не создаётся. Если за сутки он не появится, «Повторить» создаст новый."
)
_LOGIN_TEXT = (
    "kotbot просит войти заново. В боте выполните /link_kotbot, затем нажмите «Повторить»."
)
_GENERIC_TEXT = (
    "kotbot не ответил или ответил ошибкой. Проверьте, что он работает, и нажмите «Повторить»: "
    "начатое продолжится с того же места."
)
_SEND_FAILED_TEXT = (
    "Рекламный кабинет создан, но сообщение в чат kotbot не ушло. Нажмите «Повторить»: "
    "отправим сообщение, новый кабинет не создаётся."
)
_TAKEN_TEXT = (
    "Этот рекламный кабинет уже числится за другим клиентом или запросом. Проверьте номер в kotbot "
    "и смените способ подключения."
)
_TAX_ID_TEXT = (
    "ИНН клиента исправили после начала создания, в kotbot мог остаться кабинет со старым ИНН. "
    "Проверьте kotbot. Верните прежний ИНН и нажмите «Повторить» либо отмените запрос и "
    "создайте кабинет заново."
)
_INTERRUPTED_TEXT = (
    "Создание рекламного кабинета прервалось. Нажмите «Повторить»: начатое продолжится с того "
    "же места."
)
_MANUAL_TEXT = (
    "Вход ВКонтакте на сервере слетел. Скопируйте текст и отправьте его kotbot сами, ответ "
    "пришлите в бот файлом."
)
_STEP_TEXTS = {
    "cabinet_pending": _PENDING_TEXT,
    "other_cabinet_pending": (
        "kotbot ещё создаёт рекламный кабинет другого клиента. Дождитесь его и нажмите «Повторить»."
    ),
    "cabinet_updating": (
        "Рекламный кабинет создан, но kotbot ещё не присвоил ему номер. Нажмите «Повторить» через "
        "несколько минут."
    ),
    "cabinet_missing": (
        "Рекламный кабинет создавали, но в списке kotbot его нет. Проверьте kotbot, второй кабинет "
        "сам я не создаю."
    ),
    "ambiguous_cabinet": (
        "В kotbot несколько рекламных кабинетов с этим именем. Оставьте имя одному и нажмите "
        "«Повторить»."
    ),
    "advertiser_name": "Для этого ИНН нужны фамилия и имя клиента. Исправьте карточку клиента.",
}


class KotbotActionError(Exception):
    """Действие сейчас невозможно. `code`: `auto_disabled`, `kotbot_not_configured`,
    `wrong_method`, `already_connected`, `no_request`, `wrong_status`, `too_early`,
    `already_repeated`.
    """

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class KotbotStep:
    """Чем кончилось действие. `candidates` заполнены только у `confirm_cabinet`."""

    outcome: str
    candidates: tuple[KotbotAdvertiser, ...] = ()


@dataclass(frozen=True, slots=True)
class _Kotbot:
    """Настроенный автомат: сервис kotbot и единственный чат, в который можно писать."""

    adapter: KotbotAdapter
    peer_id: int
    settings: Settings


def _now() -> datetime:
    return datetime.now(UTC)


def _adapter(settings: Settings) -> KotbotAdapter:
    return KotbotAdapter(settings.kotbot_base_url)


def _ready() -> _Kotbot:
    settings = get_settings()
    if not settings.kotbot_auto_enabled:
        raise KotbotActionError("auto_disabled")
    if not settings.kotbot_base_url or settings.kotbot_vk_peer_id is None:
        raise KotbotActionError("kotbot_not_configured")
    return _Kotbot(_adapter(settings), settings.kotbot_vk_peer_id, settings)


def reminder_text(cabinet_ref: str) -> str:
    """Повторная просьба. Слово «Напоминаем» отличает её от первой для сервиса kotbot."""
    return (
        f"Напоминаем: просим выдать для рекламного кабинета {cabinet_ref} пару ключей доступа "
        "к API VK Рекламы, client_id и client_secret. Спасибо!"
    )


def _valid_inn(value: str) -> bool:
    """10 или 12 цифр с верными контрольными: кабинет с чужим ИНН потом не исправить."""
    weights = (3, 7, 2, 4, 10, 3, 5, 9, 4, 6, 8)
    if len(value) not in (10, 12):
        return False
    digits = [int(char) for char in value]
    return all(
        sum(w * d for w, d in zip(weights[-size:], digits[:size], strict=True)) % 11 % 10
        == digits[size]
        for size in ((9,) if len(value) == 10 else (10, 11))
    )


def _advertiser_data(client: Client) -> tuple[str, str]:
    """Название и ИНН рекламодателя. Бросает `ClientError`."""
    name = " ".join((client.full_name or "").split())
    if not name:
        raise ClientError("name_required")
    tax_id = normalize_tax_id(client.tax_id)
    if tax_id is None:
        raise ClientError("tax_id_required")
    if not _valid_inn(tax_id):
        raise ClientError("invalid_tax_id")
    person = re.sub(r"^(ИП|индивидуальный предприниматель)\s+", "", name, flags=re.IGNORECASE)
    if len(tax_id) == 12 and " " not in person:
        raise ClientError("full_name_required")
    return name, tax_id


def _cabinet_name(account_id: int, client_id: int, tax_id: str) -> str:
    """Имя кабинета в kotbot: буквы и цифры, одно и то же при каждом повторе.

    Хеш с ИНН нужен, потому что номера клиентов после пересоздания базы повторяются:
    без него новый клиент получил бы чужой кабинет.
    """
    digest = hashlib.sha256(f"{account_id}:{client_id}:{tax_id}".encode()).hexdigest()[:10]
    return f"Client{client_id}x{digest}"


def _has_tax_id(cabinet_name: str, account_id: int, tax_id: str) -> bool:
    """С этим ли ИНН начали создавать кабинет.

    Номер клиента берём из имени: после объединения карточек он другой, а кабинет прежний.
    """
    started = re.match(r"Client(\d+)x", cabinet_name)
    return started is not None and cabinet_name == _cabinet_name(
        account_id, int(started[1]), tax_id
    )


# --- создание кабинета и просьба ------------------------------------------------

_chains = 0


@contextmanager
def _chain_slot() -> Iterator[bool]:
    """Место для одного создания; `False`: в этом процессе их уже `MAX_CHAINS`."""
    global _chains
    if _chains >= MAX_CHAINS:
        yield False
        return
    _chains += 1
    try:
        yield True
    finally:
        _chains -= 1


async def create_cabinet(
    session: AsyncSession,
    account_id: int,
    client_id: int,
    *,
    confirm_ref: str | None = None,
    reject_refs: Sequence[str] = (),
) -> KotbotStep:
    """Создать кабинет в kotbot и попросить ключи; повторный вызов продолжает начатое.

    `confirm_ref` и `reject_refs`: ответ оператора на `confirm_cabinet`. Бросает
    `KotbotActionError` и `ClientError`. `in_progress`: этот клиент или слишком много
    других уже в работе, вызов ничего не изменил.
    """
    kotbot = _ready()
    with _chain_slot() as free:
        if not free:
            return KotbotStep(OUTCOME_IN_PROGRESS)
        return await _start(session, kotbot, account_id, client_id, confirm_ref, reject_refs)


async def _start(
    session: AsyncSession,
    kotbot: _Kotbot,
    account_id: int,
    client_id: int,
    confirm_ref: str | None,
    reject_refs: Sequence[str],
) -> KotbotStep:
    client = await _locked_client(session, account_id, client_id)
    if client.archived_at is not None:
        raise ClientError("client_archived")
    method = client.connection_method or await get_default_method(session, account_id)
    if method != KOTBOT:
        raise KotbotActionError("wrong_method")
    if (await get_connection(session, account_id, client)).state == CONNECTED:
        raise KotbotActionError("already_connected")

    rows = await list_unfinished_client_requests(session, account_id, [client_id], lock=True)
    row = next((item for item in rows if is_auto(item) and item.status in _RESUMABLE), None)
    if any(item.status in (SENT, REVIEW) for item in rows) or (rows and row is None):
        # Ключи уже просили, сами или автоматом: второй просьбы не будет.
        await session.commit()
        return KotbotStep(OUTCOME_UNCHANGED)
    advertiser: tuple[str, str] | None = None
    if row is None:
        advertiser = _advertiser_data(client)
        row = await create_key_request(
            session,
            account_id,
            client_id=client_id,
            brief_id=None,
            cabinet_ref=None,
            cabinet_title=_cabinet_name(account_id, client_id, advertiser[1]),
            channel=CHANNEL_PERSONAL,
            message_text="",
            random_id=secrets.randbelow(2**31 - 1) + 1,
            status=CREATING,
        )
    elif row.cabinet_ref is None:
        advertiser = _advertiser_data(client)
    await session.commit()
    return await _advance(
        session, kotbot, account_id, row.id, advertiser, confirm_ref, tuple(reject_refs)
    )


async def _locked_client(session: AsyncSession, account_id: int, client_id: int) -> Client:
    client = await lock_client(session, account_id, client_id)
    if client is None:
        raise ClientError("client_not_found")
    return client


def _chain_name(request_id: int) -> str:
    return f"kotbot_request:{request_id}"


async def _advance(
    session: AsyncSession,
    kotbot: _Kotbot,
    account_id: int,
    request_id: int,
    advertiser: tuple[str, str] | None,
    confirm_ref: str | None = None,
    reject_refs: Sequence[str] = (),
) -> KotbotStep:
    """Довести запрос до `sent`. Одновременно это делает только один вызов."""
    async with exclusive(session, _chain_name(request_id)) as free:
        if not free:
            return KotbotStep(OUTCOME_IN_PROGRESS)
        row = await lock_key_request(session, account_id, request_id)
        if row is None or row.status not in _RESUMABLE:
            await session.commit()
            return KotbotStep(OUTCOME_UNCHANGED)
        row.status = CREATING
        row.channel = CHANNEL_PERSONAL
        row.last_error = None
        cabinet_ref, cabinet_name = row.cabinet_ref, row.cabinet_title or ""
        await session.commit()
        if cabinet_ref is None and advertiser is not None:
            if not _has_tax_id(cabinet_name, account_id, advertiser[1]):
                return await _fail(session, account_id, request_id, _TAX_ID_TEXT)
            stopped = await _create(
                session,
                kotbot,
                account_id,
                request_id,
                advertiser,
                cabinet_name,
                confirm_ref,
                reject_refs,
            )
            if stopped is not None:
                return stopped
        return await _send(session, kotbot, account_id, request_id)


async def _create(
    session: AsyncSession,
    kotbot: _Kotbot,
    account_id: int,
    request_id: int,
    advertiser: tuple[str, str],
    cabinet_name: str,
    confirm_ref: str | None,
    reject_refs: Sequence[str],
) -> KotbotStep | None:
    """Получить кабинет и записать его номер; `None`: можно отправлять просьбу.

    Просили ключи этого кабинета раньше, в снятом запросе: продолжаем ждать ответа на ту
    просьбу, второй такой же не отправляем.
    """
    try:
        created = await kotbot.adapter.create_advertiser(
            *advertiser, cabinet_name, confirm_ref=confirm_ref, reject_refs=reject_refs
        )
    except KotbotConfirmCabinet as exc:
        if not exc.candidates:
            return await _fail(session, account_id, request_id, _PENDING_TEXT)
        step = await _fail(session, account_id, request_id, _CONFIRM_TEXT)
        if step.outcome == OUTCOME_CANCELLED:
            return step
        return KotbotStep(OUTCOME_CONFIRM, exc.candidates)
    except KotbotReauthRequired:
        return await _fail(session, account_id, request_id, _LOGIN_TEXT)
    except KotbotFlowFailed as exc:
        logger.warning("kotbot cabinet: request=%s step=%s", request_id, exc.step)
        text = _STEP_TEXTS.get(exc.step, _GENERIC_TEXT)
        return await _fail(session, account_id, request_id, text)
    except KotbotError as exc:
        logger.warning("kotbot cabinet: request=%s %s", request_id, type(exc).__name__)
        return await _fail(session, account_id, request_id, _GENERIC_TEXT)

    cabinet_ref = created.external_ref.lstrip("#").strip()
    row = await lock_key_request(session, account_id, request_id)
    if row is None:
        await session.commit()
        return KotbotStep(OUTCOME_CANCELLED)
    claims = [
        item
        for item in await list_cabinet_claims(session, account_id)
        if item.id != row.id and cabinet_key(item.cabinet_ref or "") == cabinet_key(cabinet_ref)
    ]
    taken = any(
        item.client_id != row.client_id or item.status in OPEN_STATUSES for item in claims
    ) or any(
        account.client_id not in (None, row.client_id)
        and matches_cabinet(
            cabinet_ref,
            VkIdentity(account.external_id, account.username, account.title, account.status),
        )
        for account in await list_ad_accounts(session, account_id)
    )
    if row.status != CREATING:
        # Запрос сняли, пока кабинет создавался. Номер запоминаем, но никому не пишем.
        if not taken:
            row.cabinet_ref = cabinet_ref
        await session.commit()
        return KotbotStep(OUTCOME_CANCELLED)
    if taken:
        return await _fail(session, account_id, request_id, _TAKEN_TEXT)
    row.cabinet_ref = cabinet_ref
    row.cabinet_title = (created.title or cabinet_name)[:255]
    row.message_text = compose_message(cabinet_ref)
    # На закрытый ключами запрос (`done`) уже ответили: новая просьба после него законна.
    # Запросы идут свежими первыми, поэтому всё старше `done` не смотрим.
    unanswered = itertools.takewhile(lambda item: item.status != DONE, claims)
    asked = next((item for item in unanswered if item.sent_at), None)
    if asked is not None:
        row.status = SENT
        row.channel = asked.channel
        row.sent_at = asked.sent_at
        row.sent_cmid = asked.sent_cmid
        row.warned_at = asked.warned_at
        row.repeated_at = asked.repeated_at
        await session.commit()
        return KotbotStep(OUTCOME_SENT)
    await session.commit()
    logger.info("kotbot cabinet is ready: request=%s", request_id)
    return None


async def _fail(session: AsyncSession, account_id: int, request_id: int, text: str) -> KotbotStep:
    """Остановить создание с понятной причиной; снятый запрос не трогаем."""
    row = await lock_key_request(session, account_id, request_id)
    if row is None or row.status != CREATING:
        await session.commit()
        return KotbotStep(OUTCOME_CANCELLED)
    row.status = CREATE_FAILED
    row.last_error = text
    await session.commit()
    return KotbotStep(OUTCOME_FAILED)


async def _send(
    session: AsyncSession, kotbot: _Kotbot, account_id: int, request_id: int
) -> KotbotStep:
    """Отправить просьбу о ключах.

    `sent_at` ставим до отправки: это время первой попытки, которая могла удаться. После
    точного отказа возвращаем прежнее значение.
    """
    row = await lock_key_request(session, account_id, request_id)
    if row is None or row.status != CREATING:
        await session.commit()
        return KotbotStep(OUTCOME_CANCELLED)
    now = _now()
    if row.sent_at is not None and now - aware(row.sent_at) > _SAFE_RESEND:
        # Прошлая попытка могла удаться, а сервис её уже не помнит. Считаем отправленным:
        # если чат молчит, просьбу один раз повторит срок в два часа.
        row.status = SENT
        await session.commit()
        return KotbotStep(OUTCOME_SENT)
    earlier = row.sent_at
    row.sent_at = earlier or now
    text = row.message_text
    await session.commit()

    cmid: int | None = None
    try:
        cmid = await kotbot.adapter.send_chat_message(kotbot.peer_id, text)
    except KotbotError as exc:
        logger.warning("kotbot chat: request=%s %s", request_id, exc)
        if not _maybe_sent(exc):
            row = await lock_key_request(session, account_id, request_id)
            if row is not None:
                row.sent_at = earlier
            await session.commit()
            if isinstance(exc, KotbotRateLimited):
                # Запрос остаётся `creating`, отправит ближайший опрос.
                return KotbotStep(OUTCOME_QUEUED)
            if isinstance(exc, KotbotReauthRequired):
                return await _hand_over(session, account_id, request_id)
            return await _fail(session, account_id, request_id, _SEND_FAILED_TEXT)

    row = await lock_key_request(session, account_id, request_id)
    if row is not None:
        # Пригодится и снятому запросу: по номеру узнаем ответ на него.
        row.sent_cmid = cmid
        row.sent_at = _now()
    if row is None or row.status != CREATING:
        await session.commit()
        return KotbotStep(OUTCOME_CANCELLED)
    row.status = SENT
    label = await _label(session, account_id, row)
    await session.commit()
    logger.info("key request sent from the personal page: id=%s", request_id)
    if cmid is None:
        await notify_operator(
            f"⚠️ Сообщение в чат kotbot, возможно, отправлено, подтверждения не видно: {label}. "
            "Проверьте чат. Сразу второй раз не отправляю.",
            [_key_button(request_id)],
        )
    return KotbotStep(OUTCOME_SENT)


def _maybe_sent(exc: KotbotError) -> bool:
    """Сообщение могло уйти: его не увидели в чате либо связь с сервисом оборвалась.

    «Не отправлено» говорим, только когда это точно: иначе ответ на ушедшую просьбу
    достанется чужому запросу.
    """
    if isinstance(exc, KotbotFlowFailed):
        return exc.step == "send_unconfirmed"
    return not isinstance(exc, KotbotNotStarted | KotbotReauthRequired)


async def _hand_over(session: AsyncSession, account_id: int, request_id: int) -> KotbotStep:
    """Вход слетел: запрос остаётся, текст отправляет оператор (кнопка «Я отправил сам»)."""
    row = await lock_key_request(session, account_id, request_id)
    if row is None or row.status != CREATING:
        await session.commit()
        return KotbotStep(OUTCOME_CANCELLED)
    row.status = DRAFT
    row.channel = CHANNEL_MANUAL
    row.last_error = _MANUAL_TEXT
    text = row.message_text
    label = await _label(session, account_id, row)
    await session.commit()
    await notify_operator(
        f"🔐 Вход ВКонтакте слетел, написать kotbot не получилось: {label}.\n"
        "Скопируйте и отправьте в чат kotbot текст из следующего сообщения, затем в /keys нажмите "
        "«Я отправил(а) сам(а)». Ответ пришлите туда же файлом. Вернуть автомат: /link_kotbot",
        [_key_button(request_id)],
    )
    await notify_operator(text)
    return KotbotStep(OUTCOME_COPY_TEXT)


_KEYS_BUTTON = NotifyButton("🔑 Открыть запросы ключей", "keys")


def _key_button(request_id: int) -> NotifyButton:
    return NotifyButton("🔑 Открыть запрос", "key", request_id)


async def _label(session: AsyncSession, account_id: int, row: KeyRequest) -> str:
    name = await client_name_of(session, account_id, row.client_id) or "без имени"
    return f"рекламный кабинет {row.cabinet_ref or 'без номера'}, клиент «{name}»"


# --- кнопки «Ждать», «Повторить», «Отменить» --------------------------------------


async def _auto_request(session: AsyncSession, account_id: int, client_id: int) -> KeyRequest:
    await _locked_client(session, account_id, client_id)
    rows = await list_unfinished_client_requests(session, account_id, [client_id], lock=True)
    row = next((item for item in rows if is_auto(item)), None)
    if row is None:
        raise KotbotActionError("no_request")
    return row


async def wait(session: AsyncSession, account_id: int, client_id: int) -> KotbotStep:
    """«Ждать»: предупреждение о молчании больше не нужно, опрос продолжается."""
    row = await _auto_request(session, account_id, client_id)
    if row.status != SENT:
        raise KotbotActionError("wrong_status")
    row.warned_at = row.warned_at or _now()
    await session.commit()
    return KotbotStep(OUTCOME_UNCHANGED)


async def repeat(
    session: AsyncSession,
    account_id: int,
    client_id: int,
    *,
    confirm_ref: str | None = None,
    reject_refs: Sequence[str] = (),
) -> KotbotStep:
    """«Повторить»: продолжить создание либо напомнить в чате, не дожидаясь двух часов.

    Напоминание одно на запрос, раньше 30 минут после просьбы не отправляется.
    """
    kotbot = _ready()
    row = await _auto_request(session, account_id, client_id)
    if row.status in _RESUMABLE:
        await session.commit()
        return await create_cabinet(
            session, account_id, client_id, confirm_ref=confirm_ref, reject_refs=reject_refs
        )
    if row.status != SENT or row.channel != CHANNEL_PERSONAL or row.sent_at is None:
        raise KotbotActionError("wrong_status")
    if row.repeated_at is not None:
        raise KotbotActionError("already_repeated")
    if _now() - aware(row.sent_at) < WARN_AFTER:
        raise KotbotActionError("too_early")
    await session.commit()
    return await _remind(session, kotbot, account_id, row.id)


async def cancel(session: AsyncSession, account_id: int, client_id: int) -> KotbotStep:
    """Снять запросы клиента. Работает и при выключенном автомате."""
    await _locked_client(session, account_id, client_id)
    await cancel_client_requests(session, account_id, client_id)
    await session.commit()
    return KotbotStep(OUTCOME_CANCELLED)


async def _remind(
    session: AsyncSession,
    kotbot: _Kotbot,
    account_id: int,
    request_id: int,
    *,
    by_hand: bool = False,
) -> KotbotStep:
    """Одно напоминание на запрос. `by_hand`: вход слетел, текст отправит оператор.

    Если и первую просьбу отправлял оператор, сами в чат не пишем никогда.

    Отметку ставим до отправки: после сбоя лучше промолчать, чем написать дважды.
    """
    row = await lock_key_request(session, account_id, request_id)
    if (
        row is None
        or not has_auto_deadlines(row)
        or row.repeated_at is not None
        or row.cabinet_ref is None
    ):
        await session.commit()
        return KotbotStep(OUTCOME_UNCHANGED)
    warned_at = row.warned_at
    row.repeated_at = _now()
    row.warned_at = warned_at or row.repeated_at
    text = reminder_text(row.cabinet_ref)
    asked_by_hand = row.channel == CHANNEL_MANUAL
    label = await _label(session, account_id, row)
    await session.commit()

    try:
        if by_hand or asked_by_hand:
            raise KotbotReauthRequired
        await kotbot.adapter.send_chat_message(kotbot.peer_id, text)
    except KotbotRateLimited:
        row = await lock_key_request(session, account_id, request_id)
        if row is not None:
            row.repeated_at = None
            row.warned_at = warned_at
        await session.commit()
        return KotbotStep(OUTCOME_QUEUED)
    except KotbotError as exc:
        logger.warning("kotbot reminder: request=%s %s", request_id, exc)
        if not _maybe_sent(exc):
            reason = (
                "Просьбу отправляли вы, поэтому сам в чат не пишу."
                if asked_by_hand
                else "Напомнить в чате сам не смог."
            )
            await notify_operator(
                f"⏰ kotbot долго не присылает ключи: {label}. {reason} "
                "Скопируйте и отправьте текст из следующего сообщения либо смените способ "
                "подключения в карточке клиента. Полученный файл пришлите через /keys.",
                [_key_button(request_id)],
            )
            await notify_operator(text)
            return KotbotStep(OUTCOME_COPY_TEXT)
        await notify_operator(
            f"⏰ kotbot долго не присылает ключи: {label}. Напоминание, возможно, отправлено, "
            "проверьте чат. Второй раз сам не напомню. Можно ждать дальше или сменить способ "
            "подключения в карточке клиента.",
            [_key_button(request_id)],
        )
        return KotbotStep(OUTCOME_SENT)
    await notify_operator(
        f"⏰ kotbot долго не присылает ключи: {label}. Напомнил в чате один раз, больше писать не "
        "буду. Можно ждать дальше или сменить способ подключения в карточке клиента.",
        [_key_button(request_id)],
    )
    return KotbotStep(OUTCOME_SENT)


# --- опрос ------------------------------------------------------------------------


async def poll(session: AsyncSession, account_id: int) -> PollReport:
    """Продолжить прерванное, прочитать личный чат, проверить сроки.

    Второй опрос одновременно не начнётся (`error="busy"`). Автомат выключен: пустой
    отчёт. Без запросов в работе сервис kotbot не трогаем.
    """
    report = PollReport()
    try:
        kotbot = _ready()
    except KotbotActionError as exc:
        if exc.code != "auto_disabled":
            report.error = exc.code
        return report
    async with exclusive(session, f"kotbot_poll:{account_id}") as free:
        if not free:
            report.error = "busy"
            return report
        await _resume_interrupted(session, kotbot, account_id)
        report.error = await _read_chat(session, kotbot, account_id, report)
        await _check_deadlines(session, kotbot, account_id, report)
    return report


async def _resume_interrupted(session: AsyncSession, kotbot: _Kotbot, account_id: int) -> None:
    """Запросы `creating`, которыми никто не занят: сбой между шагами или пауза чата."""
    now = _now()
    pending = [
        (row.id, row.cabinet_ref)
        for row in await list_creating_requests(session, account_id)
        if row.cabinet_ref is not None or now - aware(row.created_at) > _FRESH
    ]
    await session.commit()
    for request_id, cabinet_ref in pending:
        if cabinet_ref is not None:
            step = await _advance(session, kotbot, account_id, request_id, None)
        else:
            # Создание кабинета сами не повторяем: на вопросы kotbot отвечает оператор.
            async with exclusive(session, _chain_name(request_id)) as free:
                if not free:
                    continue
                row = await lock_key_request(session, account_id, request_id)
                lost = row is not None and row.cabinet_ref is None
                await session.commit()
                if not lost:
                    continue
                step = await _fail(session, account_id, request_id, _INTERRUPTED_TEXT)
        if step.outcome == OUTCOME_FAILED:
            row = await lock_key_request(session, account_id, request_id)
            text = ""
            if row is not None:
                text = f"{await _label(session, account_id, row)}. {row.last_error or ''}"
            await session.commit()
            await notify_operator(
                f"⚠️ Подключение через kotbot остановилось: {text}", [_key_button(request_id)]
            )


def _same_text(left: str, right: str) -> bool:
    return " ".join(left.split()) == " ".join(right.split())


def _floor(
    waiting: Sequence[KeyRequest], messages: Sequence[KotbotChatMessage], cursor: int
) -> int:
    """До какого сообщения чат не разбираем: всё раньше нашей просьбы ответом не бывает."""
    known = [row.sent_cmid for row in waiting if row.sent_cmid is not None]
    if len(known) == len(waiting):
        return max(cursor, min(known, default=0))
    if cursor:
        return cursor
    # Чат читаем впервые и нашей просьбы в нём не нашли: старую переписку не разбираем.
    return min(known) if known else max((item.cmid for item in messages), default=0)


def _source(kotbot: _Kotbot) -> ChatSource:
    async def download(document: ChatDocument) -> bytes:
        try:
            return await kotbot.adapter.download_chat_document(document.url)
        except KotbotDocumentUnavailable as exc:
            raise DocumentRefused("chat document is unavailable") from exc

    return ChatSource(
        kind=PERSONAL_CHAT,
        peer_id=kotbot.peer_id,
        token_encrypted=None,
        channels=(CHANNEL_MANUAL, CHANNEL_PERSONAL),
        download=download,
        temporary=(KotbotError, VkOAuthUnavailable, VkUnreachableError),
        fatal=(KotbotReauthRequired,),
        relevant=is_auto,
    )


async def _read_chat(
    session: AsyncSession, kotbot: _Kotbot, account_id: int, report: PollReport
) -> str | None:
    """Разобрать новые сообщения личного чата. Возвращает код ошибки или `None`."""
    waiting = [
        row for row in await list_open_key_requests(session, account_id) if has_auto_deadlines(row)
    ]
    if not waiting:
        await session.commit()
        return None
    try:
        secret_box(kotbot.settings)
    except NotConfiguredError:
        await session.commit()
        logger.error("kotbot chat poll: VK_ADS_SECRET_KEY is empty")
        return "encryption_key_missing"
    cursor = (await ensure_personal_chat(session, account_id, kotbot.peer_id)).last_seen_cmid
    after = _floor(waiting, (), cursor)
    await session.commit()

    gap = False
    try:
        try:
            messages = await kotbot.adapter.read_chat_messages(kotbot.peer_id, after)
        except KotbotFlowFailed as exc:
            if exc.step != "history_gap":
                raise
            gap = True
            messages = await kotbot.adapter.read_chat_messages(kotbot.peer_id, 0)
    except KotbotError as exc:
        return await _chat_unreadable(session, kotbot, account_id, exc)

    chat = await ensure_personal_chat(session, account_id, kotbot.peer_id)
    chat.last_error = None
    waiting = [
        row for row in await lock_open_key_requests(session, account_id) if has_auto_deadlines(row)
    ]
    for row in waiting:
        if row.sent_cmid is None:
            # Отправку не подтвердили или текст отправил оператор: ищем его в чате.
            row.sent_cmid = next(
                (
                    item.cmid
                    for item in reversed(messages)
                    if item.outgoing and _same_text(item.text, row.message_text)
                ),
                None,
            )
    floor = _floor(waiting, messages, cursor)
    await session.commit()
    if gap:
        await notify_operator(
            "⚠️ В чате с kotbot накопилось слишком много сообщений, часть могла остаться "
            "непрочитанной. Посмотрите чат: если там есть ключи, пришлите их через /keys.",
            [_KEYS_BUTTON],
        )

    source = _source(kotbot)
    for item in messages:
        if item.cmid <= cursor:
            continue
        message = ChatMessage(
            cmid=item.cmid,
            text=item.text,
            # Переписку до нашей просьбы пропускаем так же, как свои сообщения.
            outgoing=item.outgoing or item.cmid <= floor,
            reply_cmid=item.reply_cmid,
            # Вместо адреса здесь номер файла: скачивает его сервис kotbot.
            documents=tuple(ChatDocument(doc.title, doc.id, 0) for doc in item.documents),
        )
        try:
            part = await take_message(session, account_id, message, source, kotbot.settings)
        except KotbotReauthRequired as exc:
            return await _chat_unreadable(session, kotbot, account_id, exc)
        except source.temporary as exc:
            logger.warning("kotbot chat poll postponed: %s", type(exc).__name__)
            return "vk_unavailable"
        if part is None:
            return None
        report.add(part)
        for notice in part.notices:
            await notify_operator(notice, [_KEYS_BUTTON])
        await announce_connected(session, account_id, part.connected_clients)
    return None


async def _chat_unreadable(
    session: AsyncSession, kotbot: _Kotbot, account_id: int, exc: KotbotError
) -> str:
    """Чат не открылся. О потерянном входе говорим один раз, о прочем скажут сроки."""
    logger.warning("kotbot chat is not readable: %s", exc)
    if not isinstance(exc, KotbotReauthRequired):
        return "chat_unavailable"
    chat = await ensure_personal_chat(session, account_id, kotbot.peer_id)
    first = chat.last_error is None
    chat.last_error = "reauth_required"
    await session.commit()
    if first:
        await notify_operator(
            "🔐 Вход ВКонтакте слетел, ответы kotbot я не вижу. Запросы ключей остаются. Если "
            "kotbot уже ответил, перешлите его файл через /keys. Вернуть автомат: /link_kotbot",
            [_KEYS_BUTTON],
        )
    return "reauth_required"


async def _check_deadlines(
    session: AsyncSession, kotbot: _Kotbot, account_id: int, report: PollReport
) -> None:
    """30 минут без ключей: предупредить. Два часа: один раз напомнить в чате."""
    readable = report.error is None
    waiting = [
        row.id
        for row in await list_open_key_requests(session, account_id)
        if has_auto_deadlines(row)
    ]
    await session.commit()
    for request_id in waiting:
        row = await lock_key_request(session, account_id, request_id)
        if row is None or not has_auto_deadlines(row) or row.sent_at is None:
            await session.commit()
            continue
        asked_by_hand = row.channel == CHANNEL_MANUAL
        age = _now() - aware(row.sent_at)
        # Чат не прочитан из-за временного сбоя: ответ может уже ждать, не напоминаем.
        if (
            age >= REPEAT_AFTER
            and row.repeated_at is None
            and (readable or report.error == "reauth_required")
        ):
            await session.commit()
            step = await _remind(session, kotbot, account_id, request_id, by_hand=not readable)
            report.reminded += step.outcome in (OUTCOME_SENT, OUTCOME_COPY_TEXT)
            continue
        if age < WARN_AFTER or row.warned_at is not None:
            await session.commit()
            continue
        row.warned_at = _now()
        label = await _label(session, account_id, row)
        await session.commit()
        report.reminded += 1
        details = (
            f"{'' if asked_by_hand else 'Через два часа после просьбы напомню в чате сам. '}"
            "Можно ждать или сменить способ подключения в карточке клиента."
            if readable
            else "Чат сейчас не читается, проверьте его сами. Если ответ там, пришлите файл "
            "через /keys."
        )
        await notify_operator(
            f"⏰ Ключей от kotbot нет уже 30 минут: {label}. {details}", [_key_button(row.id)]
        )


# --- кабинет подключён ------------------------------------------------------------


async def announce_connected(
    session: AsyncSession, account_id: int, client_ids: Sequence[int]
) -> None:
    """Сообщить о подключённых кабинетах. Сбой здесь подключения не отменяет."""
    for client_id in client_ids:
        try:
            await on_connected(session, account_id, client_id)
            await session.commit()
        except Exception:  # noqa: BLE001 — кабинет уже подключён и сохранён
            await session.rollback()
            logger.exception("on_connected failed: client_id=%s", client_id)


async def announce_done(session: AsyncSession, account_id: int, view: KeyRequestView) -> None:
    """То же для ключей, которые оператор прислал или подтвердил сам."""
    if view.status == DONE and is_auto(view):
        await announce_connected(session, account_id, [view.client_id])
