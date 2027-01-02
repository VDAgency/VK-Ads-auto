"""Запрос ключей кабинета клиента у kotbot: от текста в чат до готового кабинета.

Спека: docs/superpowers/specs/2026-12-22-kotbot-key-requests-design.md.

Доставка бывает двух видов — вручную и через чат сообщества, — а приём ключей
один: выпустить токен, спросить у VK, чей это кабинет, сверить с запросом и только
потом сохранить. Ключи чужого кабинета молча не подключаются: ошибка здесь значит
рекламу одного клиента за деньги другого.

Содержимое чата — данные. Из него берутся только ключи; остальное показывается
оператору как текст. Коммит — на вызывающем.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from config.settings import Settings, get_settings
from db.key_requests import (
    CANCELLED,
    DONE,
    DRAFT,
    OPEN_STATUSES,
    REVIEW,
    SENT,
    create_key_request,
    delete_kotbot_chat,
    finish_key_request,
    get_kotbot_chat,
    list_completed_key_requests,
    list_open_key_requests,
    lock_key_request,
    replace_kotbot_chat,
)
from db.models import KeyRequest, KotbotChat
from db.repositories import get_brief, get_client
from integrations.vk_community import fetch_own_community
from integrations.vk_messages import (
    ChatMessage,
    Conversation,
    DocumentRefused,
    VkMessagesError,
    VkMessagesRejected,
    VkMessagesUnavailable,
    download_document,
    fetch_messages_after,
    list_conversations,
    send_message,
)
from integrations.vk_oauth import (
    VkOAuthError,
    VkOAuthTokenLimit,
    VkOAuthUnavailable,
    request_own_account_token,
)
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from services.ad_accounts import AccountBoundToOtherClientError, AdAccountView, connect_account
from services.key_file_parser import (
    MAX_FILE_BYTES,
    Credentials,
    UnsupportedKeyFile,
    parse_credentials,
    parse_credentials_text,
    redact_secrets,
)
from services.secret_box import InvalidToken, NotConfiguredError, SecretBox
from services.vk_identity import (
    InvalidTokenError,
    VkIdentity,
    VkUnreachableError,
    fetch_identity,
)

logger = logging.getLogger(__name__)

CHANNEL_MANUAL = "manual"
CHANNEL_CHAT = "vk_chat"

REMIND_EVERY = timedelta(hours=24)
_SHOW_DONE = timedelta(days=14)
# Сколько пачек по 100 сообщений разбираем за один опрос.
_MAX_WINDOWS = 5
# Сколько раз пробуем разобрать сообщение, пока VK сбоит. Меньше пяти: каждая попытка
# может выпустить токен, а больше пяти живых VK не даёт.
_MAX_ATTEMPTS = 4
# Сколько пар проверяем из одного сообщения или файла.
_MAX_PAIRS = 5
_TEMPORARY_ACCESS = (
    "Прислан готовый токен без пары ключей: обновлять его сам я не смогу. Попросите у kotbot "
    "client_id и client_secret, иначе доступ скоро перестанет работать."
)
_QUOTE_LIMIT = 500
_CABINET_REF = re.compile(r"[\w@.\-]{3,128}")

REJECTED_BAD_KEYS = "bad_keys"
REJECTED_TOKEN_LIMIT = "token_limit"
REJECTED_OTHER_CLIENT = "other_client"

_REJECTED_TEXT = {
    REJECTED_BAD_KEYS: "VK не принял присланные ключи",
    REJECTED_TOKEN_LIMIT: (
        "ключи верные, но у этого кабинета уже пять действующих токенов — VK выдаст новый, "
        "когда истечёт один из них (до суток)"
    ),
    REJECTED_OTHER_CLIENT: "этот кабинет уже закреплён за другим клиентом",
}


class KeyRequestError(Exception):
    """Базовая ошибка запроса ключей."""


class KeyRequestNotFound(KeyRequestError):
    """Такого запроса (или брифа под него) у тенанта нет."""


class InvalidCabinetRef(KeyRequestError):
    """Номер кабинета не похож на номер из kotbot."""


class DuplicateKeyRequest(KeyRequestError):
    """По этому кабинету запрос уже открыт."""


class WrongStatus(KeyRequestError):
    """Действие не подходит к текущему состоянию запроса."""


class ChatNotConnected(KeyRequestError):
    """Чат с kotbot не подключён или не выбран."""


class KeysNotFound(KeyRequestError):
    """В файле или тексте нет ключей."""


class KeysRejected(KeyRequestError):
    """Ключи найдены, но не подходят. `reason` — одна из констант `REJECTED_*`."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class KeyRequestView:
    """Запрос для показа. Секретов здесь нет."""

    id: int
    brief_id: int | None
    client_id: int
    client_name: str | None
    cabinet_ref: str | None
    status: str
    channel: str
    message_text: str
    sent_at: datetime | None
    found_external_id: str | None
    found_title: str | None
    ad_account_id: int | None
    last_error: str | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class ChatView:
    """Состояние подключения чата. Ключа сообщества здесь нет."""

    community_name: str
    peer_id: int | None
    peer_title: str | None
    last_error: str | None


@dataclass(slots=True)
class PollReport:
    """Итог опроса. `notices` — тексты оператору, отправлять после коммита."""

    messages: int = 0
    connected: int = 0
    review: int = 0
    reminded: int = 0
    error: str | None = None
    notices: list[str] = field(default_factory=list)


def normalize_cabinet_ref(raw: str) -> str:
    """Привести номер кабинета к виду для хранения: без «#» и пробелов.

    kotbot показывает `#<логин>@agency_client` либо `#vkads_<номер>@vk@<id>`.
    """
    ref = raw.strip().lstrip("#№").strip()
    if not _CABINET_REF.fullmatch(ref) or not any(char.isdigit() for char in ref):
        raise InvalidCabinetRef(raw[:64])
    return ref


def matches_cabinet(cabinet_ref: str | None, identity: VkIdentity) -> bool:
    """Тот ли это кабинет: сверяем номер VK или логин с указанным в запросе.

    В `vkads_<номер>@vk@<id>` номер кабинета — только первый: второй принадлежит
    владельцу, и его ключи не должны сойти за ключи кабинета.
    """
    if not cabinet_ref:
        return False
    ref = cabinet_ref.lower()
    number = ref.partition("@")[0].removeprefix("vkads_")
    username = (identity.username or "").lower()
    return identity.external_id == number or bool(
        username and (username == ref or username.partition("@")[0] == ref)
    )


def compose_message(cabinet_ref: str) -> str:
    """Текст запроса. Из данных клиента — только номер кабинета (152-ФЗ)."""
    return (
        f"Здравствуйте! Создан рекламный кабинет {cabinet_ref}. "
        "Пожалуйста, выдайте для него пару ключей доступа к API VK Рекламы: "
        "client_id и client_secret. Можно файлом в ответ на это сообщение. Спасибо!"
    )


def _box(settings: Settings) -> SecretBox:
    box = SecretBox(settings.vk_ads_secret_key.get_secret_value())
    if not box.configured:
        raise NotConfiguredError("VK_ADS_SECRET_KEY is empty")
    return box


async def _client_name(session: AsyncSession, account_id: int, client_id: int) -> str | None:
    client = await get_client(session, account_id, client_id)
    return client.full_name if client is not None else None


async def _view(session: AsyncSession, account_id: int, row: KeyRequest) -> KeyRequestView:
    return KeyRequestView(
        id=row.id,
        brief_id=row.brief_id,
        client_id=row.client_id,
        client_name=await _client_name(session, account_id, row.client_id),
        cabinet_ref=row.cabinet_ref,
        status=row.status,
        channel=row.channel,
        message_text=row.message_text,
        sent_at=row.sent_at,
        found_external_id=row.found_external_id,
        found_title=row.found_title,
        ad_account_id=row.ad_account_id,
        last_error=row.last_error,
        created_at=row.created_at,
    )


async def _locked(
    session: AsyncSession, account_id: int, request_id: int, *statuses: str
) -> KeyRequest:
    row = await lock_key_request(session, account_id, request_id)
    if row is None:
        raise KeyRequestNotFound(str(request_id))
    if row.status not in statuses:
        raise WrongStatus(row.status)
    return row


# --- создание и отправка ------------------------------------------------------


async def create_request(
    session: AsyncSession, account_id: int, brief_id: int, cabinet_ref: str
) -> KeyRequestView:
    """Подготовить запрос по брифу. Никуда не отправляет: отправку жмёт оператор."""
    ref = normalize_cabinet_ref(cabinet_ref)
    brief = await get_brief(session, account_id, brief_id)
    if brief is None or brief.client_id is None:
        raise KeyRequestNotFound(str(brief_id))
    for other in await list_open_key_requests(session, account_id):
        if (other.cabinet_ref or "").lower() == ref.lower():
            raise DuplicateKeyRequest(str(other.id))
    chat = await get_kotbot_chat(session, account_id)
    row = await create_key_request(
        session,
        account_id,
        client_id=brief.client_id,
        brief_id=brief.id,
        cabinet_ref=ref,
        channel=CHANNEL_CHAT if chat is not None and chat.peer_id else CHANNEL_MANUAL,
        message_text=compose_message(ref),
        random_id=secrets.randbelow(2**31 - 1) + 1,
    )
    return await _view(session, account_id, row)


async def list_requests(session: AsyncSession, account_id: int) -> list[KeyRequestView]:
    """Незавершённые запросы и кабинеты, подключённые за последние две недели.

    Подключённые нужны, чтобы дойти до брифа: `/pending` показывает брифы только за
    неделю, а kotbot может отвечать дольше.
    """
    rows = [
        *await list_open_key_requests(session, account_id),
        *await list_completed_key_requests(session, account_id, datetime.now(UTC) - _SHOW_DONE),
    ]
    return [await _view(session, account_id, row) for row in rows]


async def send_request(
    session: AsyncSession, account_id: int, request_id: int, *, settings: Settings | None = None
) -> KeyRequestView:
    """Отправить запрос в чат. Уже отправленный повторно не шлём."""
    box = _box(settings or get_settings())
    # Чат блокируем раньше запроса — тем же порядком, что опрос, иначе взаимная блокировка.
    chat = await get_kotbot_chat(session, account_id, lock=True)
    row = await _locked(session, account_id, request_id, DRAFT, SENT)
    if row.status == SENT:
        return await _view(session, account_id, row)
    if chat is None or not chat.peer_id or not chat.token_encrypted:
        raise ChatNotConnected("kotbot chat is not connected")
    cmid = await send_message(
        box.decrypt(chat.token_encrypted), chat.peer_id, row.message_text, row.random_id
    )
    row.channel = CHANNEL_CHAT
    row.sent_cmid = cmid or None
    _mark_sent(row)
    await session.flush()
    logger.info("key request sent to the chat: id=%s", row.id)
    return await _view(session, account_id, row)


def _mark_sent(row: KeyRequest) -> None:
    row.status = SENT
    row.sent_at = datetime.now(UTC)


async def mark_sent(session: AsyncSession, account_id: int, request_id: int) -> KeyRequestView:
    """Оператор отправил текст сам — начинаем ждать ответа."""
    row = await _locked(session, account_id, request_id, DRAFT, SENT)
    if row.status == DRAFT:
        row.channel = CHANNEL_MANUAL
        _mark_sent(row)
        await session.flush()
    return await _view(session, account_id, row)


async def cancel_request(session: AsyncSession, account_id: int, request_id: int) -> KeyRequestView:
    """Снять запрос и стереть ключи, если они ждали решения."""
    row = await _locked(session, account_id, request_id, *OPEN_STATUSES)
    finish_key_request(row, CANCELLED)
    await session.flush()
    return await _view(session, account_id, row)


# --- приём ключей -------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Access:
    """Живой токен по присланным ключам и кабинет, которому он принадлежит."""

    credentials: Credentials
    access_token: SecretStr
    refresh_token: SecretStr | None
    expires_at: datetime | None
    identity: VkIdentity


async def _open_access(credentials: Credentials) -> _Access:
    """Проверить ключи живым запросом к VK.

    `KeysRejected` — ключи не годятся; `VkOAuthUnavailable`/`VkUnreachableError` —
    VK не ответил, о ключах ничего не известно.
    """
    if credentials.has_pair:
        try:
            issued = await request_own_account_token(
                credentials.client_id, credentials.client_secret
            )
        except VkOAuthUnavailable:
            raise
        except VkOAuthTokenLimit as exc:
            raise KeysRejected(REJECTED_TOKEN_LIMIT) from exc
        except VkOAuthError as exc:
            raise KeysRejected(REJECTED_BAD_KEYS) from exc
        identity = await _identify(issued.access_token)
        return _Access(
            credentials, issued.access_token, issued.refresh_token, issued.expires_at, identity
        )
    access = SecretStr(credentials.access_token)
    refresh_only = SecretStr(credentials.refresh_token) if credentials.refresh_token else None
    return _Access(credentials, access, refresh_only, None, await _identify(access))


async def _identify(token: SecretStr) -> VkIdentity:
    try:
        return await fetch_identity(token.get_secret_value())
    except InvalidTokenError as exc:
        raise KeysRejected(REJECTED_BAD_KEYS) from exc


async def _connect(
    session: AsyncSession,
    account_id: int,
    row: KeyRequest,
    access: _Access,
    settings: Settings,
) -> AdAccountView:
    """Сохранить доступ и закрыть запрос."""
    pair = access.credentials.has_pair
    try:
        view = await connect_account(
            session,
            account_id,
            identity=access.identity,
            access_token=access.access_token,
            refresh_token=access.refresh_token,
            expires_at=access.expires_at,
            client_id=row.client_id,
            oauth_client_id=SecretStr(access.credentials.client_id) if pair else None,
            oauth_client_secret=SecretStr(access.credentials.client_secret) if pair else None,
            settings=settings,
        )
    except AccountBoundToOtherClientError as exc:
        raise KeysRejected(REJECTED_OTHER_CLIENT) from exc
    row.ad_account_id = view.id
    row.found_external_id = access.identity.external_id
    row.found_title = access.identity.title[:255]
    finish_key_request(row, DONE)
    if not pair:
        row.last_error = _TEMPORARY_ACCESS
    await session.flush()
    logger.info("key request completed: id=%s ad_account_id=%s", row.id, view.id)
    return view


async def _hold_for_review(
    session: AsyncSession, row: KeyRequest, access: _Access, settings: Settings
) -> None:
    """Номер не совпал: ключи храним зашифрованными до решения оператора."""
    keys = access.credentials
    row.credentials_encrypted = _box(settings).encrypt(
        json.dumps(
            {
                "client_id": keys.client_id,
                "client_secret": keys.client_secret,
                "access_token": keys.access_token,
                "refresh_token": keys.refresh_token,
            }
        )
    )
    row.status = REVIEW
    row.found_external_id = access.identity.external_id
    row.found_title = access.identity.title[:255]
    row.last_reminded_at = datetime.now(UTC)
    await session.flush()
    logger.info("key request needs a review: id=%s", row.id)


async def submit_credentials(
    session: AsyncSession,
    account_id: int,
    request_id: int,
    *,
    text: str = "",
    data: bytes | None = None,
    filename: str = "",
    settings: Settings | None = None,
) -> KeyRequestView:
    """Принять ключи, которые оператор прислал сам: файлом или текстом.

    Из нескольких пар берём ту, чей кабинет указан в запросе. Итог — `done` или
    `review`. Бросает `UnsupportedKeyFile`, `KeysNotFound`, `KeysRejected`,
    `VkOAuthUnavailable`/`VkUnreachableError` (VK не ответил — попробовать позже).
    """
    cfg = settings or get_settings()
    _box(cfg)
    found = parse_credentials(data, filename) if data is not None else parse_credentials_text(text)
    if not found:
        raise KeysNotFound("no credentials")
    row = await _locked(session, account_id, request_id, *OPEN_STATUSES)

    rejected: KeysRejected | None = None
    other: _Access | None = None
    for credentials in list(dict.fromkeys(found))[:_MAX_PAIRS]:
        try:
            access = await _open_access(credentials)
        except KeysRejected as exc:
            rejected = exc
            continue
        if matches_cabinet(row.cabinet_ref, access.identity):
            await _connect(session, account_id, row, access, cfg)
            return await _view(session, account_id, row)
        other = other or access
    if other is None:
        raise rejected or KeysNotFound("no credentials")
    await _hold_for_review(session, row, other, cfg)
    return await _view(session, account_id, row)


async def confirm_review(
    session: AsyncSession,
    account_id: int,
    request_id: int,
    external_id: str,
    *,
    settings: Settings | None = None,
) -> KeyRequestView:
    """Оператор подтвердил, что это кабинет нужного клиента, — подключаем.

    `external_id` — кабинет, который оператор видел на экране. Если с тех пор пришли
    другие ключи, согласие на них не распространяется (`WrongStatus`).
    """
    cfg = settings or get_settings()
    row = await _locked(session, account_id, request_id, REVIEW)
    if row.found_external_id != external_id:
        raise WrongStatus("another cabinet is under review")
    keys = json.loads(_box(cfg).decrypt(row.credentials_encrypted or ""))
    access = await _open_access(Credentials(**keys))
    if access.identity.external_id != row.found_external_id:
        # Подтверждали один кабинет, а ключи открыли другой — решение не действует.
        await _hold_for_review(session, row, access, cfg)
        return await _view(session, account_id, row)
    await _connect(session, account_id, row, access, cfg)
    return await _view(session, account_id, row)


async def reject_review(session: AsyncSession, account_id: int, request_id: int) -> KeyRequestView:
    """Ключи не те: стираем и возвращаем запрос в прежнее состояние."""
    row = await _locked(session, account_id, request_id, REVIEW)
    row.credentials_encrypted = None
    row.found_external_id = None
    row.found_title = None
    row.status = SENT if row.sent_at is not None else DRAFT
    await session.flush()
    return await _view(session, account_id, row)


# --- чат сообщества -----------------------------------------------------------


async def save_chat_token(
    session: AsyncSession, account_id: int, token: str, *, settings: Settings | None = None
) -> list[Conversation]:
    """Подключить сообщество и вернуть его чаты для выбора.

    Ключ проверяется до сохранения. Бросает `VkCommunityUnreachable` (ключ не
    подошёл) и `VkMessagesError` (нет права на сообщения).
    """
    box = _box(settings or get_settings())
    token = token.strip()
    community = await fetch_own_community(token)
    conversations = await list_conversations(token)
    await replace_kotbot_chat(
        session,
        account_id,
        token_encrypted=box.encrypt(token),
        community_id=community.id,
        community_name=community.name[:255],
    )
    return conversations


async def choose_chat(
    session: AsyncSession, account_id: int, peer_id: int, *, settings: Settings | None = None
) -> ChatView:
    """Выбрать чат с kotbot. Прежняя переписка в нём не разбирается."""
    box = _box(settings or get_settings())
    chat = await get_kotbot_chat(session, account_id, lock=True)
    if chat is None or not chat.token_encrypted:
        raise ChatNotConnected("community is not connected")
    conversations = await list_conversations(box.decrypt(chat.token_encrypted))
    chosen = next((item for item in conversations if item.peer_id == peer_id), None)
    if chosen is None:
        raise ChatNotConnected("chat is not in the list")
    chat.peer_id = chosen.peer_id
    chat.peer_title = chosen.title[:255]
    chat.last_seen_cmid = chosen.last_cmid
    chat.last_error = None
    await session.flush()
    return _chat_view(chat)


def _chat_view(chat: KotbotChat) -> ChatView:
    return ChatView(chat.community_name, chat.peer_id, chat.peer_title, chat.last_error)


async def get_chat(session: AsyncSession, account_id: int) -> ChatView | None:
    chat = await get_kotbot_chat(session, account_id)
    return _chat_view(chat) if chat is not None else None


async def disconnect_chat(session: AsyncSession, account_id: int) -> None:
    """Забыть чат и ключ сообщества. Открытые запросы продолжаются вручную."""
    await delete_kotbot_chat(session, account_id)


# --- опрос --------------------------------------------------------------------


def _pick_request(
    rows: Sequence[KeyRequest], identity: VkIdentity, reply_cmid: int | None
) -> tuple[KeyRequest | None, bool]:
    """Чьи это ключи → (запрос, совпал ли номер кабинета).

    Без совпадения номера запрос только предполагаем — по ответу на наше сообщение
    или потому, что ждём ровно один, — и решение остаётся за оператором.
    """
    for row in rows:
        if matches_cabinet(row.cabinet_ref, identity):
            return row, True
    waiting = [row for row in rows if row.status == SENT]
    for row in waiting:
        if reply_cmid is not None and row.sent_cmid == reply_cmid:
            return row, False
    return (waiting[0], False) if len(waiting) == 1 else (None, False)


async def _read_message(message: ChatMessage) -> tuple[list[Credentials], list[str]]:
    """Ключи из текста и файлов сообщения + названия файлов, которые не прочитались."""
    found = parse_credentials_text(message.text)
    unread: list[str] = []
    for document in message.documents:
        try:
            data = await download_document(document.url, MAX_FILE_BYTES)
            keys = parse_credentials(data, document.title)
        except (DocumentRefused, UnsupportedKeyFile) as exc:
            logger.info("chat file skipped: %s", exc)
            keys = []
        if keys:
            found += keys
        else:
            unread.append(document.title)
    return found, unread


def _quote_notice(message: ChatMessage, unread: Sequence[str]) -> str | None:
    """Ответ без ключей — показать оператору: возможно, kotbot что-то уточняет."""
    text = redact_secrets(message.text).strip()[:_QUOTE_LIMIT]
    if not text and not unread:
        return None
    lines = ["💬 kotbot ответил в чате, ключей в сообщении нет."]
    if text:
        lines.append(f"«{text}»")
    if unread:
        names = ", ".join(redact_secrets(name)[:80] for name in unread)
        lines.append(
            f"Ключи в файле не нашлись: {names}. Если они там есть, пришлите их через /keys."
        )
    return "\n".join(lines)


async def _assign_access(
    session: AsyncSession,
    account_id: int,
    rows: Sequence[KeyRequest],
    access: _Access,
    reply_cmid: int | None,
    report: PollReport,
    settings: Settings,
) -> KeyRequest | None:
    """Отдать открытый кабинет запросу. Возвращает запрос, который больше не свободен."""
    row, exact = _pick_request(rows, access.identity, reply_cmid)
    label = f"«{access.identity.title}» (№ {access.identity.external_id})"
    if row is None:
        report.notices.append(
            f"⚠️ kotbot прислал ключи от кабинета {label}, но непонятно, к какому запросу "
            "они относятся. Ничего не подключено. Откройте /keys и пришлите файл в нужный."
        )
        return None
    client = await _client_name(session, account_id, row.client_id) or "без имени"
    if not exact:
        await _hold_for_review(session, row, access, settings)
        report.review += 1
        report.notices.append(
            f"❓ kotbot прислал ключи от кабинета {label}. В запросе для клиента «{client}» "
            f"указан другой номер: {row.cabinet_ref}. Подтвердите или отклоните в /keys."
        )
        return row
    try:
        view = await _connect(session, account_id, row, access, settings)
    except KeysRejected as exc:
        row.last_error = _REJECTED_TEXT[exc.reason]
        report.notices.append(
            f"⚠️ Ключи от кабинета {label} для клиента «{client}» получены, но не подключены: "
            f"{_REJECTED_TEXT[exc.reason]}."
        )
        return None
    report.connected += 1
    balance = f" Баланс: {view.balance_rub} ₽." if view.balance_rub else ""
    warning = f"\n⚠️ {row.last_error}" if row.last_error else ""
    report.notices.append(
        f"🔑 Кабинет {label} клиента «{client}»: ключи получены, кабинет подключён.{balance}\n"
        f"Можно запускать: откройте /keys, проверьте бриф №{row.brief_id} и загрузите креатив."
        f"{warning}"
    )
    return row


async def _process_message(
    session: AsyncSession,
    account_id: int,
    message: ChatMessage,
    settings: Settings,
) -> PollReport:
    """Разобрать одно сообщение чата."""
    report = PollReport(messages=1)
    rows = await list_open_key_requests(session, account_id, lock=True)
    if message.outgoing or not rows:
        return report
    found, unread = await _read_message(message)
    if not found:
        waiting = any(row.status != DRAFT for row in rows)
        notice = _quote_notice(message, unread) if waiting else None
        report.notices = [notice] if notice else []
        return report

    # Сначала открываем всё, потом раздаём: иначе чужая пара, стоящая в сообщении
    # первой, заняла бы запрос раньше подходящей. Один кабинет обрабатываем один раз.
    opened: dict[str, _Access] = {}
    for credentials in list(dict.fromkeys(found))[:_MAX_PAIRS]:
        try:
            access = await _open_access(credentials)
        except KeysRejected as exc:
            report.notices.append(
                f"⚠️ kotbot прислал ключи, но подключить кабинет не вышло: "
                f"{_REJECTED_TEXT[exc.reason]}."
            )
            continue
        opened.setdefault(access.identity.external_id, access)
    for access in sorted(
        opened.values(), key=lambda item: not _pick_request(rows, item.identity, None)[1]
    ):
        used = await _assign_access(
            session, account_id, rows, access, message.reply_cmid, report, settings
        )
        rows = [row for row in rows if row is not used]
    return report


async def _poll_chat(
    session: AsyncSession, account_id: int, report: PollReport, settings: Settings
) -> None:
    """Разобрать новые сообщения. Курсор двигается только за разобранное.

    Опрашиваем и без открытых запросов: иначе к следующему накопилась бы посторонняя
    переписка, и она сошла бы за ответ.
    """
    chat = await get_kotbot_chat(session, account_id, lock=True)
    if chat is None or not chat.peer_id or not chat.token_encrypted:
        return
    token = _box(settings).decrypt(chat.token_encrypted)
    peer_id, cursor = chat.peer_id, chat.last_seen_cmid
    try:
        for _ in range(_MAX_WINDOWS):
            batch = await fetch_messages_after(token, peer_id, cursor)
            if not batch:
                break
            for message in batch:
                try:
                    async with session.begin_nested():
                        part = await _process_message(session, account_id, message, settings)
                except (VkMessagesUnavailable, VkOAuthUnavailable, VkUnreachableError):
                    chat.stuck_polls += 1
                    if chat.stuck_polls < _MAX_ATTEMPTS:
                        raise
                    logger.warning("chat message %s skipped after retries", message.cmid)
                    part = PollReport(
                        messages=1,
                        notices=[
                            "⚠️ kotbot прислал сообщение, но VK несколько раз не дал его проверить. "
                            "Откройте чат и, если там ключи, пришлите их через /keys."
                        ],
                    )
                except Exception:  # noqa: BLE001 — одно сообщение не должно остановить опрос навсегда
                    logger.exception("cannot process chat message %s", message.cmid)
                    part = PollReport(
                        messages=1,
                        notices=[
                            "⚠️ Не получилось разобрать сообщение kotbot. Откройте чат и, если там "
                            "ключи, пришлите их через /keys."
                        ],
                    )
                cursor = message.cmid
                chat.last_seen_cmid = cursor
                chat.stuck_polls = 0
                report.messages += part.messages
                report.connected += part.connected
                report.review += part.review
                report.notices += part.notices
        chat.last_error = None
    except (VkMessagesUnavailable, VkOAuthUnavailable, VkUnreachableError) as exc:
        logger.warning("key requests poll postponed: %s", type(exc).__name__)
        report.error = "vk_unavailable"
    except VkMessagesRejected as exc:
        report.error = "chat_rejected"
        if chat.last_error is None:
            report.notices.append(
                f"⚠️ Чат с kotbot больше не читается (код VK {exc.code}): возможно, ключ сообщества "
                "отозван или бот удалён из беседы. Подключите чат заново в /keys."
            )
        chat.last_error = str(exc)[:255]
    await session.flush()


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


async def _remind(
    session: AsyncSession, account_id: int, report: PollReport, now: datetime
) -> None:
    """Напомнить о запросах без ответа дольше суток — в обоих режимах."""
    for row in await list_open_key_requests(session, account_id, lock=True):
        since = row.last_reminded_at or row.sent_at
        if row.status == DRAFT or since is None or now - _aware(since) < REMIND_EVERY:
            continue
        client = await _client_name(session, account_id, row.client_id) or "без имени"
        if row.status == REVIEW:
            text = f"❓ Ключи для клиента «{client}» ждут вашего решения в /keys."
        else:
            text = (
                f"⏰ kotbot больше суток не присылает ключи: кабинет {row.cabinet_ref}, "
                f"клиент «{client}». Напомните в чате или пришлите полученный файл через /keys."
            )
        report.notices.append(text)
        report.reminded += 1
        row.last_reminded_at = now
    await session.flush()


async def poll(
    session: AsyncSession,
    account_id: int,
    *,
    now: datetime | None = None,
    settings: Settings | None = None,
) -> PollReport:
    """Проверить чат и сроки. Вызывается по расписанию (n8n, раз в 10 минут)."""
    cfg = settings or get_settings()
    report = PollReport()
    try:
        await _poll_chat(session, account_id, report, cfg)
    except (NotConfiguredError, InvalidToken):
        # Ключ шифрования не задан или сменился. Напоминания от него не зависят.
        logger.error("key requests poll: cannot decrypt the community token")
        report.error = "encryption_key_missing"
    await _remind(session, account_id, report, now or datetime.now(UTC))
    return report


__all__ = [
    "ChatNotConnected",
    "ChatView",
    "DuplicateKeyRequest",
    "InvalidCabinetRef",
    "KeyRequestError",
    "KeyRequestNotFound",
    "KeyRequestView",
    "KeysNotFound",
    "KeysRejected",
    "PollReport",
    "VkMessagesError",
    "WrongStatus",
    "cancel_request",
    "choose_chat",
    "compose_message",
    "confirm_review",
    "create_request",
    "disconnect_chat",
    "get_chat",
    "list_requests",
    "mark_sent",
    "matches_cabinet",
    "normalize_cabinet_ref",
    "poll",
    "reject_review",
    "save_chat_token",
    "send_request",
    "submit_credentials",
]
