"""Запрос ключей кабинета клиента у kotbot: от текста в чат до готового кабинета.

Спека: docs/superpowers/specs/2026-12-22-kotbot-key-requests-design.md.

Доставка бывает двух видов — вручную и через чат сообщества, — а приём ключей
один: выпустить токен, спросить у VK, чей это кабинет, сверить с запросом и только
потом сохранить. Ключи чужого кабинета молча не подключаются: ошибка здесь значит
рекламу одного клиента за деньги другого.

Содержимое чата — данные. Из него берутся только ключи; остальное показывается
оператору как текст. Коммит — на вызывающем, кроме опроса: он сохраняет каждое сообщение
отдельно. На время запросов к VK строк и транзакции не держим.
"""

from __future__ import annotations

import json
import logging
import re
import secrets
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from config.settings import Settings, get_settings
from db.key_requests import (
    CANCELLED,
    COMMUNITY_CHAT,
    DONE,
    DRAFT,
    OPEN_STATUSES,
    REVIEW,
    SENT,
    UNFINISHED_STATUSES,
    create_key_request,
    delete_kotbot_chat,
    exclusive,
    finish_key_request,
    get_key_request,
    get_kotbot_chat,
    list_cabinet_claims,
    list_completed_key_requests,
    list_open_key_requests,
    lock_key_request,
    lock_open_key_requests,
    replace_kotbot_chat,
)
from db.models import KeyRequest, KotbotChat
from db.repositories import get_brief, get_client, list_ad_accounts
from integrations.vk_community import fetch_own_community
from integrations.vk_messages import (
    ChatDocument,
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
# Личная страница оператора через сервис kotbot, см. `services/kotbot_cabinets.py`.
CHANNEL_PERSONAL = "vk_personal"

REMIND_EVERY = timedelta(hours=24)
_SHOW_DONE = timedelta(days=14)
# Сколько пачек по 100 сообщений разбираем за один опрос.
_MAX_WINDOWS = 5
# Сколько раз пробуем разобрать сообщение, пока VK сбоит. Меньше пяти: каждая попытка
# может выпустить токен, а больше пяти живых VK не даёт.
MAX_ATTEMPTS = 4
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
    cabinet_title: str | None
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
    # Клиенты автомата kotbot, чей кабинет подключён: после коммита зовём `on_connected`.
    connected_clients: list[int] = field(default_factory=list)

    def add(self, part: PollReport) -> None:
        self.messages += part.messages
        self.connected += part.connected
        self.review += part.review
        self.reminded += part.reminded
        self.notices += part.notices
        self.connected_clients += part.connected_clients


def is_auto(row: KeyRequest | KeyRequestView) -> bool:
    """Запрос завёл автомат kotbot: только он знает название кабинета."""
    return row.cabinet_title is not None


def has_auto_deadlines(row: KeyRequest) -> bool:
    """Ждём ответа в личном чате: просьбу туда отправил автомат или сам оператор (У8)."""
    return is_auto(row) and row.status == SENT and row.channel in (CHANNEL_PERSONAL, CHANNEL_MANUAL)


def normalize_cabinet_ref(raw: str) -> str:
    """Привести номер кабинета к виду для хранения: без «#» и пробелов.

    kotbot показывает `#<логин>@agency_client` либо `#vkads_<номер>@vk@<id>`.
    """
    ref = raw.strip().lstrip("#№").strip()
    if not _CABINET_REF.fullmatch(ref) or not any(char.isdigit() for char in ref):
        raise InvalidCabinetRef(raw[:64])
    return ref


def cabinet_key(cabinet_ref: str) -> str:
    """Номер или логин кабинета без хвоста: по нему сравниваем записи разного вида."""
    return cabinet_ref.lower().partition("@")[0].removeprefix("vkads_")


def matches_cabinet(cabinet_ref: str | None, identity: VkIdentity) -> bool:
    """Тот ли это кабинет: сверяем номер VK или логин с указанным в запросе.

    В `vkads_<номер>@vk@<id>` номер кабинета — только первый: второй принадлежит
    владельцу, и его ключи не должны сойти за ключи кабинета.
    """
    if not cabinet_ref:
        return False
    ref = cabinet_ref.lower()
    number = cabinet_key(ref)
    username = (identity.username or "").lower()
    return identity.external_id == number or bool(
        username and (username == ref or username.partition("@")[0] == ref)
    )


async def other_owner(
    session: AsyncSession, account_id: int, client_id: int | None, identity: VkIdentity
) -> int | None:
    """Другой клиент, чей это кабинет: по его запросам в любом состоянии или по привязке.

    Снятый или неудачный запрос тоже считается: просьба по нему могла уйти, и ответ на
    неё не должен достаться тому, кто ждёт ключей сейчас.
    """
    for claim in await list_cabinet_claims(session, account_id):
        if claim.client_id != client_id and matches_cabinet(claim.cabinet_ref, identity):
            return claim.client_id
    for account in await list_ad_accounts(session, account_id):
        if account.external_id == identity.external_id and account.client_id != client_id:
            return account.client_id
    return None


async def _refuse_foreign(
    session: AsyncSession, account_id: int, row: KeyRequest, identity: VkIdentity
) -> None:
    """Не брать в запрос ключи кабинета, который известен как чужой."""
    if await other_owner(session, account_id, row.client_id, identity) is not None:
        raise KeysRejected(REJECTED_OTHER_CLIENT)


def compose_message(cabinet_ref: str) -> str:
    """Текст запроса. Из данных клиента — только номер кабинета (152-ФЗ)."""
    return (
        f"Здравствуйте! Создан рекламный кабинет {cabinet_ref}. "
        "Пожалуйста, выдайте для него пару ключей доступа к API VK Рекламы: "
        "client_id и client_secret. Можно файлом в ответ на это сообщение. Спасибо!"
    )


def secret_box(settings: Settings) -> SecretBox:
    box = SecretBox(settings.vk_ads_secret_key.get_secret_value())
    if not box.configured:
        raise NotConfiguredError("VK_ADS_SECRET_KEY is empty")
    return box


async def client_name_of(session: AsyncSession, account_id: int, client_id: int) -> str | None:
    client = await get_client(session, account_id, client_id)
    return client.full_name if client is not None else None


async def _view(session: AsyncSession, account_id: int, row: KeyRequest) -> KeyRequestView:
    return KeyRequestView(
        id=row.id,
        brief_id=row.brief_id,
        client_id=row.client_id,
        client_name=await client_name_of(session, account_id, row.client_id),
        cabinet_ref=row.cabinet_ref,
        cabinet_title=row.cabinet_title,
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
    return _checked(await lock_key_request(session, account_id, request_id), request_id, statuses)


async def _peek(
    session: AsyncSession, account_id: int, request_id: int, *statuses: str
) -> KeyRequest:
    """То же без блокировки: проверка до похода в VK, после него нужен `_locked`."""
    return _checked(await get_key_request(session, account_id, request_id), request_id, statuses)


def _checked(row: KeyRequest | None, request_id: int, statuses: Sequence[str]) -> KeyRequest:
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
    for other in await list_cabinet_claims(session, account_id):
        if cabinet_key(other.cabinet_ref or "") != cabinet_key(ref):
            continue
        if other.status in UNFINISHED_STATUSES:
            raise DuplicateKeyRequest(str(other.id))
        if is_auto(other) and other.client_id != brief.client_id:
            # Этот номер выдал kotbot, а не вписал человек: кабинет точно того клиента.
            raise KeysRejected(REJECTED_OTHER_CLIENT)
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
    """Незавершённые запросы (и на шаге создания) и кабинеты, подключённые за две недели.

    Подключённые нужны, чтобы дойти до брифа: `/pending` показывает брифы только за
    неделю, а kotbot может отвечать дольше.
    """
    rows = [
        *await list_open_key_requests(session, account_id, UNFINISHED_STATUSES),
        *await list_completed_key_requests(session, account_id, datetime.now(UTC) - _SHOW_DONE),
    ]
    return [await _view(session, account_id, row) for row in rows]


async def send_request(
    session: AsyncSession, account_id: int, request_id: int, *, settings: Settings | None = None
) -> KeyRequestView:
    """Отправить запрос в чат. Уже отправленный повторно не шлём.

    Два нажатия сразу второго сообщения не создадут: `random_id` у запроса один.
    """
    box = secret_box(settings or get_settings())
    row = await _peek(session, account_id, request_id, DRAFT, SENT)
    if row.status == SENT:
        return await _view(session, account_id, row)
    chat = await get_kotbot_chat(session, account_id)
    if chat is None or not chat.peer_id or not chat.token_encrypted:
        raise ChatNotConnected("kotbot chat is not connected")
    token, peer_id = box.decrypt(chat.token_encrypted), chat.peer_id
    text, random_id = row.message_text, row.random_id
    await session.commit()
    cmid = await send_message(token, peer_id, text, random_id)
    row = await _locked(session, account_id, request_id, DRAFT, SENT)
    if row.status == SENT:
        return await _view(session, account_id, row)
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
        # Там была просьба отправить текст самому, она выполнена.
        row.last_error = None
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
    row.credentials_encrypted = secret_box(settings).encrypt(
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
    secret_box(cfg)
    found = parse_credentials(data, filename) if data is not None else parse_credentials_text(text)
    if not found:
        raise KeysNotFound("no credentials")
    row = await _peek(session, account_id, request_id, *OPEN_STATUSES)
    cabinet_ref = row.cabinet_ref
    await session.commit()

    rejected: KeysRejected | None = None
    chosen: _Access | None = None
    for credentials in list(dict.fromkeys(found))[:_MAX_PAIRS]:
        try:
            access = await _open_access(credentials)
        except KeysRejected as exc:
            rejected = exc
            continue
        if matches_cabinet(cabinet_ref, access.identity):
            chosen = access
            break
        chosen = chosen or access
    if chosen is None:
        raise rejected or KeysNotFound("no credentials")

    row = await _locked(session, account_id, request_id, *OPEN_STATUSES)
    if matches_cabinet(row.cabinet_ref, chosen.identity):
        await _connect(session, account_id, row, chosen, cfg)
    else:
        await _refuse_foreign(session, account_id, row, chosen.identity)
        await _hold_for_review(session, row, chosen, cfg)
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
    другие ключи, согласие на них не распространяется (`WrongStatus`). Кабинет, известный
    как чужой, подтвердить нельзя (`KeysRejected`).
    """
    cfg = settings or get_settings()
    row = await _peek(session, account_id, request_id, REVIEW)
    if row.found_external_id != external_id:
        raise WrongStatus("another cabinet is under review")
    sealed = row.credentials_encrypted or ""
    await session.commit()
    access = await _open_access(Credentials(**json.loads(secret_box(cfg).decrypt(sealed))))
    row = await _locked(session, account_id, request_id, REVIEW)
    if row.credentials_encrypted != sealed:
        raise WrongStatus("another cabinet is under review")
    await _refuse_foreign(session, account_id, row, access.identity)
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
    box = secret_box(settings or get_settings())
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
    box = secret_box(settings or get_settings())
    chat = await get_kotbot_chat(session, account_id)
    if chat is None or not chat.token_encrypted:
        raise ChatNotConnected("community is not connected")
    sealed = chat.token_encrypted
    await session.commit()
    conversations = await list_conversations(box.decrypt(sealed))
    chosen = next((item for item in conversations if item.peer_id == peer_id), None)
    if chosen is None:
        raise ChatNotConnected("chat is not in the list")
    chat = await get_kotbot_chat(session, account_id, lock=True)
    if chat is None or chat.token_encrypted != sealed:
        raise ChatNotConnected("community has been changed")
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
    rows: Sequence[KeyRequest],
    identity: VkIdentity,
    reply_cmid: int | None,
    channels: Sequence[str],
) -> tuple[KeyRequest | None, bool]:
    """Чьи это ключи → (запрос, совпал ли номер кабинета).

    Без совпадения номера запрос только предполагаем — по ответу на наше сообщение
    или потому, что ждём ровно один, — и решение остаётся за оператором. Ответ на любое
    другое сообщение к единственному ожидающему не относим. `channels` —
    запросы, ответ на которые может прийти в этот чат.
    """
    for row in rows:
        if matches_cabinet(row.cabinet_ref, identity):
            return row, True
    waiting = [row for row in rows if row.status == SENT and row.channel in channels]
    for row in waiting:
        if reply_cmid is not None and row.sent_cmid == reply_cmid:
            return row, False
    return (waiting[0], False) if reply_cmid is None and len(waiting) == 1 else (None, False)


async def read_message(
    message: ChatMessage, download: Callable[[ChatDocument], Awaitable[bytes]]
) -> tuple[list[Credentials], list[str]]:
    """Ключи из текста и файлов сообщения + названия файлов, которые не прочитались."""
    found = parse_credentials_text(message.text)
    unread: list[str] = []
    for document in message.documents:
        try:
            data = await download(document)
            keys = parse_credentials(data, document.title)
        except (DocumentRefused, UnsupportedKeyFile) as exc:
            logger.info("chat file skipped: %s", exc)
            keys = []
        if keys:
            found += keys
        else:
            unread.append(document.title)
    return found, unread


async def _download_from_vk(document: ChatDocument) -> bytes:
    return await download_document(document.url, MAX_FILE_BYTES)


def quote_notice(message: ChatMessage, unread: Sequence[str]) -> str | None:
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
    channels: Sequence[str],
    report: PollReport,
    settings: Settings,
) -> KeyRequest | None:
    """Отдать открытый кабинет запросу. Возвращает запрос, который больше не свободен."""
    row, exact = _pick_request(rows, access.identity, reply_cmid, channels)
    label = f"«{access.identity.title}» (№ {access.identity.external_id})"
    if not exact:
        owner = await other_owner(
            session, account_id, row.client_id if row is not None else None, access.identity
        )
        if owner is not None:
            name = await client_name_of(session, account_id, owner) or "без имени"
            report.notices.append(
                f"⚠️ kotbot прислал ключи от кабинета {label}. Это кабинет клиента «{name}», "
                "открытого запроса по нему сейчас нет. Ничего не подключено. Если кабинет нужен, "
                "начните подключение этого клиента заново и пришлите ключи через /keys."
            )
            return None
    if row is None:
        report.notices.append(
            f"⚠️ kotbot прислал ключи от кабинета {label}, но непонятно, к какому запросу "
            "они относятся. Ничего не подключено. Откройте /keys и пришлите файл в нужный."
        )
        return None
    client = await client_name_of(session, account_id, row.client_id) or "без имени"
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
    if is_auto(row):
        # Об этом кабинете оператору сообщает `on_connected`, здесь только предупреждение.
        report.connected_clients.append(row.client_id)
        if row.last_error:
            report.notices.append(f"⚠️ Кабинет {label} клиента «{client}». {row.last_error}")
        return row
    balance = f" Баланс: {view.balance_rub} ₽." if view.balance_rub else ""
    warning = f"\n⚠️ {row.last_error}" if row.last_error else ""
    ready = (
        f"\nМожно запускать: откройте /keys, проверьте бриф №{row.brief_id} и загрузите креатив."
        if row.brief_id is not None
        else ""
    )
    report.notices.append(
        f"🔑 Кабинет {label} клиента «{client}»: ключи получены, кабинет подключён.{balance}"
        f"{ready}{warning}"
    )
    return row


async def open_found(found: Sequence[Credentials], report: PollReport) -> dict[str, _Access]:
    """Проверить ключи из сообщения в VK: `номер кабинета → доступ`. Базу не трогает."""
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
    return opened


async def assign_opened(
    session: AsyncSession,
    account_id: int,
    rows: Sequence[KeyRequest],
    opened: Mapping[str, _Access],
    reply_cmid: int | None,
    channels: Sequence[str],
    report: PollReport,
    settings: Settings,
) -> None:
    """Раздать открытые кабинеты запросам. `rows` — открытые запросы под блокировкой."""
    # Раздаём, когда открыто всё: иначе чужая пара, стоящая в сообщении первой, заняла бы
    # запрос раньше подходящей. Один кабинет обрабатываем один раз.
    for access in sorted(
        opened.values(), key=lambda item: not _pick_request(rows, item.identity, None, channels)[1]
    ):
        used = await _assign_access(
            session, account_id, rows, access, reply_cmid, channels, report, settings
        )
        rows = [row for row in rows if row is not used]


@dataclass(frozen=True, slots=True)
class ChatSource:
    """Чат, который разбирает опрос: чат сообщества или личный чат через сервис kotbot."""

    kind: str
    peer_id: int
    token_encrypted: str | None
    channels: Sequence[str]
    download: Callable[[ChatDocument], Awaitable[bytes]]
    # Сбой, после которого сообщение стоит разобрать ещё раз.
    temporary: tuple[type[Exception], ...]
    # Сбой всего чата: сообщение ни при чём, попытку не считаем.
    fatal: tuple[type[Exception], ...] = ()
    # Запросы, ради которых читаем чат.
    relevant: Callable[[KeyRequest], bool] = lambda row: True

    async def lock_chat(self, session: AsyncSession, account_id: int) -> KotbotChat | None:
        """Строка чата под блокировкой; `None`: чат отключили или выбрали другой."""
        chat = await get_kotbot_chat(session, account_id, lock=True, kind=self.kind)
        same = chat is not None and (chat.peer_id, chat.token_encrypted) == (
            self.peer_id,
            self.token_encrypted,
        )
        return chat if same else None


async def _process_message(
    session: AsyncSession,
    account_id: int,
    message: ChatMessage,
    source: ChatSource,
    settings: Settings,
) -> PollReport | None:
    """Разобрать одно сообщение. Файлы и VK читаем до того, как занять строки."""
    report = PollReport(messages=1)
    waiting = [
        row.status
        for row in await list_open_key_requests(session, account_id)
        if source.relevant(row)
    ]
    await session.commit()
    opened: dict[str, _Access] = {}
    if waiting and not message.outgoing:
        found, unread = await read_message(message, source.download)
        opened = await open_found(found, report)
        if not found and any(status != DRAFT for status in waiting):
            notice = quote_notice(message, unread)
            report.notices += [notice] if notice else []
    chat = await source.lock_chat(session, account_id)
    if chat is None:
        return None
    if opened:
        # Перечитываем: пока шли вызовы, запрос могли снять или закрыть.
        rows = await lock_open_key_requests(session, account_id)
        if any(source.relevant(row) for row in rows):
            await assign_opened(
                session,
                account_id,
                rows,
                opened,
                message.reply_cmid,
                source.channels,
                report,
                settings,
            )
    chat.last_seen_cmid = message.cmid
    chat.stuck_polls = 0
    return report


async def take_message(
    session: AsyncSession,
    account_id: int,
    message: ChatMessage,
    source: ChatSource,
    settings: Settings,
) -> PollReport | None:
    """Разобрать сообщение, сдвинуть курсор и сохранить. `None`: чат уже другой.

    Временный сбой пробрасывается, пока не кончились попытки; курсор при этом на месте.
    """
    try:
        report = await _process_message(session, account_id, message, source, settings)
        await session.commit()
        return report
    except source.fatal:
        await session.rollback()
        raise
    except source.temporary:
        await session.rollback()
        chat = await source.lock_chat(session, account_id)
        if chat is None:
            await session.rollback()
            return None
        if chat.stuck_polls + 1 < MAX_ATTEMPTS:
            chat.stuck_polls += 1
            await session.commit()
            raise
        logger.warning("chat message %s skipped after retries", message.cmid)
        notice = (
            "⚠️ kotbot прислал сообщение, но проверить его несколько раз не получилось. "
            "Откройте чат и, если там ключи, пришлите их через /keys."
        )
    except Exception:  # noqa: BLE001 — одно сообщение не должно остановить опрос навсегда
        await session.rollback()
        logger.exception("cannot process chat message %s", message.cmid)
        notice = (
            "⚠️ Не получилось разобрать сообщение kotbot. Откройте чат и, если там ключи, "
            "пришлите их через /keys."
        )
        chat = await source.lock_chat(session, account_id)
    if chat is not None:
        chat.last_seen_cmid = message.cmid
        chat.stuck_polls = 0
    await session.commit()
    return PollReport(messages=1, notices=[notice])


async def _poll_chat(
    session: AsyncSession, account_id: int, report: PollReport, settings: Settings
) -> None:
    """Разобрать новые сообщения. Курсор двигается только за разобранное.

    Опрашиваем и без открытых запросов: иначе к следующему накопилась бы посторонняя
    переписка, и она сошла бы за ответ.
    """
    async with exclusive(session, f"community_poll:{account_id}") as free:
        if not free:
            report.error = "busy"
            return
        chat = await get_kotbot_chat(session, account_id)
        if chat is None or not chat.peer_id or not chat.token_encrypted:
            return
        token = secret_box(settings).decrypt(chat.token_encrypted)
        cursor = chat.last_seen_cmid
        source = ChatSource(
            kind=COMMUNITY_CHAT,
            peer_id=chat.peer_id,
            token_encrypted=chat.token_encrypted,
            channels=(CHANNEL_MANUAL, CHANNEL_CHAT),
            download=_download_from_vk,
            temporary=(VkMessagesUnavailable, VkOAuthUnavailable, VkUnreachableError),
        )
        await session.commit()
        problem: str | None = None
        try:
            for _ in range(_MAX_WINDOWS):
                batch = await fetch_messages_after(token, source.peer_id, cursor)
                if not batch:
                    break
                for message in batch:
                    part = await take_message(session, account_id, message, source, settings)
                    if part is None:
                        return
                    cursor = message.cmid
                    report.add(part)
        except source.temporary as exc:
            logger.warning("key requests poll postponed: %s", type(exc).__name__)
            report.error = "vk_unavailable"
            return
        except VkMessagesRejected as exc:
            report.error = "chat_rejected"
            problem = str(exc)[:255]
            code = exc.code
        current = await source.lock_chat(session, account_id)
        if current is not None:
            if problem is not None and current.last_error is None:
                report.notices.append(
                    f"⚠️ Чат с kotbot больше не читается (код VK {code}): возможно, ключ "
                    "сообщества отозван или бот удалён из беседы. Подключите чат заново в /keys."
                )
            current.last_error = problem
        await session.commit()


def aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


async def _remind(
    session: AsyncSession, account_id: int, report: PollReport, now: datetime, settings: Settings
) -> None:
    """Напомнить о запросах без ответа дольше суток — в обоих режимах."""
    for row in await lock_open_key_requests(session, account_id):
        since = row.last_reminded_at or row.sent_at
        if row.status == DRAFT or since is None or now - aware(since) < REMIND_EVERY:
            continue
        if settings.kotbot_auto_enabled and has_auto_deadlines(row):
            # У автомата свои сроки: 30 минут и 2 часа (`services/kotbot_cabinets.py`).
            continue
        client = await client_name_of(session, account_id, row.client_id) or "без имени"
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
    """Проверить чат сообщества и сроки. Личный чат разбирает `kotbot_cabinets.poll`.

    Коммитит сам. `notices` отправляет вызывающий.
    """
    cfg = settings or get_settings()
    report = PollReport()
    try:
        await _poll_chat(session, account_id, report, cfg)
    except (NotConfiguredError, InvalidToken):
        # Ключ шифрования не задан или сменился. Напоминания от него не зависят.
        logger.error("key requests poll: cannot decrypt the community token")
        report.error = "encryption_key_missing"
    await _remind(session, account_id, report, now or datetime.now(UTC), cfg)
    await session.commit()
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
