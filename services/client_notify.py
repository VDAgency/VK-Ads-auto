"""Уведомления клиенту: Telegram, а если он не подключён или не сработал, почта (spec §9, У15).

Два шага. `record*` пишет намерение в транзакции самого действия: действие откатилось,
значит и уведомлять не о чем. `deliver` отправляет после коммита своими короткими
транзакциями, ни одна не открыта во время обращения к сети. Зовут его зависимость API
`deliver_client_notifications` (сразу после ответа) и ежечасная синхронизация: она
повторяет неудачные и подбирает те, до которых дело не дошло из-за перезапуска.

Каждое событие уходит один раз: уникальный ключ `(account_id, client_id, kind, entity_id)`.
О статусе кампании сообщаем, когда он стал другим, чем в последнем сообщении о ней.
Сначала событие лежит в самой кампании (`note_campaign`), в таблицу его переносит `deliver`.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final

from config.settings import get_settings
from db.client_notifications import (
    FAILED,
    NO_CONTACT,
    SENT,
    add_campaign_notification,
    add_client_notification,
    claim_client_notification,
    drop_client_notification,
    fail_exhausted_client_notifications,
    finish_client_notification,
    get_campaign_notice,
    has_earlier_notification,
    list_campaigns_with_notice,
    list_client_notifications,
    list_due_client_notifications,
    lock_free_campaign,
    set_campaign_notice,
    was_notified_since,
)
from db.clients import claim_login_link, list_own_ad_accounts, lock_client
from db.models import Campaign, Client, ClientNotification
from db.repositories import get_brief, get_campaign, get_client
from sqlalchemy.ext.asyncio import AsyncSession

from services.account_settings import CLIENT_KEYS, get_default_method
from services.ad_accounts import HEALTH_UNAUTHORIZED
from services.auth_magiclink import generate_email_token
from services.cabinet_email import client_letter, send_letter
from services.client_access import (
    LOGIN_LINK_INTERVAL,
    LOGIN_LINK_TTL_SECONDS,
    _cabinet_url,
    can_log_in,
)
from services.launch import UNCERTAIN_PREFIX
from services.notifier_telegram import send_telegram_message

logger = logging.getLogger(__name__)

BRIEF_RECEIVED: Final = "brief_received"
KEYS_NEEDED: Final = "keys_needed"
CAMPAIGN_STARTED: Final = "campaign_started"
CAMPAIGN_STOPPED: Final = "campaign_stopped"

TELEGRAM: Final = "telegram"
EMAIL: Final = "email"

MAX_ATTEMPTS = 3
# Дольше самой медленной отправки (Telegram 10 с и почта 20 с).
_LEASE = timedelta(minutes=5)
# shortcut: за один проход не больше 20 по очереди; пойдут сотни событий в час — слать пачкой.
_BATCH = 20
# Отметка в `session.info`: в этой сессии записано намерение, после ответа его надо доставить.
_RECORDED = "client_notifications_recorded"
# Код ошибки: в Telegram дошло, а обещанное письмо со ссылкой нет. Повторяем только письмо.
_LETTER_FAILED = "letter_failed"


@dataclass(frozen=True, slots=True)
class _Message:
    subject: str
    text: str


_MESSAGES: Final[dict[str, _Message]] = {
    BRIEF_RECEIVED: _Message(
        "Анкета получена",
        "Мы получили вашу анкету. Специалист проверит её и напишет вам, если появятся вопросы.",
    ),
    KEYS_NEEDED: _Message(
        "Нужны ключи рекламного кабинета",
        "Для рекламы нужны ключи от вашего рекламного кабинета VK. "
        "Откройте личный кабинет: там написано, где их взять и куда вставить.",
    ),
    CAMPAIGN_STARTED: _Message(
        "Реклама запущена",
        "Показы вашей рекламы включены. Статистику можно посмотреть в личном кабинете.",
    ),
    CAMPAIGN_STOPPED: _Message(
        "Реклама остановлена",
        "Показы вашей рекламы остановлены. Статистику можно посмотреть в личном кабинете. "
        "Если есть вопросы, напишите специалисту.",
    ),
}
_STARTED_AGAIN: Final = _Message("Реклама снова запущена", _MESSAGES[CAMPAIGN_STARTED].text)
# Какой статус кампании должен быть в момент отправки. Строками: `campaign_status`
# импортирует этот модуль.
_CAMPAIGN_STATUS: Final = {CAMPAIGN_STARTED: "launched", CAMPAIGN_STOPPED: "stopped"}
_OPPOSITE: Final = {CAMPAIGN_STARTED: CAMPAIGN_STOPPED, CAMPAIGN_STOPPED: CAMPAIGN_STARTED}
_BTN_CABINET: Final = "Открыть личный кабинет"


# --- намерение (в транзакции действия) -----------------------------------------


async def record(
    session: AsyncSession, client: Client, kind: str, entity_id: int, *, letter: bool = False
) -> bool:
    """Записать, что клиента надо уведомить. Коммит на вызывающем, в сеть не ходит.

    `letter` — письмо со ссылкой обещано на странице анкеты: шлём его и тем, у кого есть
    Telegram. `False` — клиент в архиве или об этом событии уже уведомляли.
    """
    if client.archived_at is not None:
        return False
    channel = EMAIL if letter else _channel(client)
    added = await add_client_notification(
        session, client.account_id, client.id, kind, entity_id, channel
    )
    if added:
        session.info[_RECORDED] = True
    return added


def _channel(client: Client) -> str:
    return TELEGRAM if client.telegram_user_id else EMAIL


def note_campaign(session: AsyncSession, campaign: Campaign, kind: str | None) -> None:
    """Отметить в заблокированной кампании, о чём сообщить клиенту; `None` — ни о чём.

    Запросов не делает: сбой уведомления не может откатить статус. Кампании, которой
    точно нет в VK, не касается.
    """
    if kind is not None and _exists_in_vk(campaign):
        set_campaign_notice(campaign, kind)
        session.info[_RECORDED] = True
    elif get_campaign_notice(campaign) is not None:
        set_campaign_notice(campaign, None)


async def record_keys_needed(session: AsyncSession, client: Client) -> bool:
    """Оператор выбрал «ключи от клиента». С рабочим рекламным кабинетом просить нечего."""
    if await _has_working_cabinet(session, client):
        return False
    return await record(session, client, KEYS_NEEDED, client.connection_attempt)


def _exists_in_vk(campaign: Campaign) -> bool:
    external_id = campaign.external_id or ""
    return bool(external_id) and not external_id.startswith(("stub-", UNCERTAIN_PREFIX))


async def _has_working_cabinet(session: AsyncSession, client: Client) -> bool:
    accounts = await list_own_ad_accounts(session, client.account_id, [client.id])
    return any(row.health != HEALTH_UNAUTHORIZED for row in accounts)


# --- доставка (после коммита) ---------------------------------------------------


def has_recorded(session: AsyncSession) -> bool:
    """Записано ли в этой сессии намерение, которое ещё не доставляли. Сбрасывает отметку."""
    return bool(session.info.pop(_RECORDED, False))


def pass_recorded(source: AsyncSession, target: AsyncSession) -> None:
    """Перенести отметку из вложенной сессии в сессию запроса."""
    if has_recorded(source):
        target.info[_RECORDED] = True


async def deliver(session: AsyncSession, account_id: int, *, retry: bool = False) -> None:
    """Отправить записанное. Наружу не бросает: действие уже выполнено.

    Без `retry` только то, что ещё ни разу не пробовали; с ним и неудачные, до
    `MAX_ATTEMPTS` попыток. `session` нужна ради подключения к базе, её транзакция
    не используется.
    """
    await _record_campaigns(session, account_id)
    try:
        async with _own(session) as own:
            if retry:
                await fail_exhausted_client_notifications(
                    own, account_id, max_attempts=MAX_ATTEMPTS, now=datetime.now(UTC)
                )
                await own.commit()
            due = await list_due_client_notifications(
                own, account_id, max_attempts=MAX_ATTEMPTS if retry else 1, limit=_BATCH
            )
    except Exception:  # noqa: BLE001
        logger.exception("client notifications could not be listed")
        return
    for notification_id, attempts, last_error in due:
        try:
            await _deliver_one(
                session,
                account_id,
                notification_id,
                attempts,
                letter_only=last_error == _LETTER_FAILED,
            )
        except Exception:  # noqa: BLE001 — одно уведомление не должно мешать остальным
            logger.exception("client notification %s was not processed", notification_id)


def _own(session: AsyncSession) -> AsyncSession:
    return AsyncSession(session.bind, expire_on_commit=False)


async def _record_campaigns(session: AsyncSession, account_id: int) -> None:
    """Перенести события из кампаний в таблицу. Не вышло — останутся до следующего раза."""
    try:
        async with _own(session) as own:
            campaign_ids = await list_campaigns_with_notice(own, account_id)
    except Exception:  # noqa: BLE001
        logger.exception("campaign notices could not be listed")
        return
    for campaign_id in campaign_ids:
        try:
            await _record_campaign(session, account_id, campaign_id)
        except Exception:  # noqa: BLE001 — одна кампания не должна мешать остальным
            logger.exception("campaign %s notice was not recorded", campaign_id)


async def _record_campaign(session: AsyncSession, account_id: int, campaign_id: int) -> None:
    """Своя короткая транзакция в общем порядке: сначала клиент, потом кампания."""
    async with _own(session) as own:
        campaign = await get_campaign(own, account_id, campaign_id)
        client_id = await _campaign_client_id(own, campaign) if campaign is not None else None
        client = await lock_client(own, account_id, client_id) if client_id is not None else None
        campaign = await lock_free_campaign(own, account_id, campaign_id)
        if campaign is None:
            return
        # Пока ждали клиента, его могли объединить. Блокировки снимет выход из сессии.
        moved = await _campaign_client_id(own, campaign) != client_id
        if not moved:
            kind = get_campaign_notice(campaign)
            set_campaign_notice(campaign, None)
            if (
                kind is not None
                and client is not None
                and client.archived_at is None
                and campaign.status == _CAMPAIGN_STATUS[kind]
            ):
                await add_campaign_notification(
                    own,
                    account_id,
                    client.id,
                    kind,
                    _OPPOSITE[kind],
                    campaign.id,
                    _channel(client),
                )
            await own.commit()
    if moved:
        await _record_campaign(session, account_id, campaign_id)


async def _campaign_client_id(session: AsyncSession, campaign: Campaign) -> int | None:
    """У старых кампаний клиент записан только в анкете."""
    if campaign.client_id is not None:
        return campaign.client_id
    brief = await get_brief(session, campaign.account_id, campaign.brief_id)
    return brief.client_id if brief is not None else None


async def _deliver_one(
    session: AsyncSession,
    account_id: int,
    notification_id: int,
    attempts: int,
    *,
    letter_only: bool,
) -> None:
    now = datetime.now(UTC)
    async with _own(session) as own:
        row = await claim_client_notification(
            own, account_id, notification_id, attempts, now, now + _LEASE
        )
        await own.commit()
        if row is None:
            return
        client = await get_client(own, account_id, row.client_id)
        if client is None or client.archived_at is not None or not await _is_actual(own, row):
            await drop_client_notification(own, row)
            await own.commit()
            return
        channel, error = await _send(own, client, row, letter_only=letter_only)
        await finish_client_notification(own, row, channel=channel, error=error)
        await own.commit()
    if error:
        logger.warning("client notification %s is not delivered: %s", notification_id, error)


async def _is_actual(session: AsyncSession, row: ClientNotification) -> bool:
    """Не устарело ли событие, пока ждало отправки."""
    status = _CAMPAIGN_STATUS.get(row.kind)
    if status is not None:
        campaign = await get_campaign(session, row.account_id, row.entity_id)
        return campaign is not None and campaign.status == status and _exists_in_vk(campaign)
    if row.kind == KEYS_NEEDED:
        client = await get_client(session, row.account_id, row.client_id)
        if client is None:
            return False
        method = client.connection_method or await get_default_method(session, row.account_id)
        return (
            method == CLIENT_KEYS
            and client.connection_attempt == row.entity_id
            and not await _has_working_cabinet(session, client)
        )
    return True


async def last_notification(session: AsyncSession, client: Client) -> ClientNotification | None:
    """Что показать в карточке: недоставленное, пока оно важно, иначе самое свежее."""
    rows = await list_client_notifications(session, client.account_id, client.id)
    brief_reported = False
    for row in rows:
        # После более позднего письма об анкете прежняя неудача уже не важна.
        covered = row.kind == BRIEF_RECEIVED and brief_reported
        if row.status == FAILED and not covered and await _is_actual(session, row):
            return row
        brief_reported |= row.kind == BRIEF_RECEIVED and row.status == SENT
    return rows[0] if rows else None


async def _claim_letter_link(session: AsyncSession, client: Client) -> str | None:
    """Ссылка для письма, она подтверждает почту. Лимит общий с письмом «Вход».

    `None` — ссылку отправляли меньше 10 минут назад. Коммитит сама.
    """
    now = datetime.now(UTC)
    if not can_log_in(client) or not await claim_login_link(
        session, client.account_id, client.id, now, now - LOGIN_LINK_INTERVAL
    ):
        return None
    await session.commit()
    await session.refresh(client)
    secret = get_settings().secret_key.get_secret_value()
    return _cabinet_url(generate_email_token(client.id, secret, ttl_seconds=LOGIN_LINK_TTL_SECONDS))


async def _send(
    session: AsyncSession, client: Client, row: ClientNotification, *, letter_only: bool
) -> tuple[str, str | None]:
    """Отправить. Ответ — каким каналом и код ошибки (`None`: доставлено).

    `letter_only` — в Telegram это уже дошло, не хватает письма.
    """
    settings = get_settings()
    message = _MESSAGES[row.kind]
    if row.kind == CAMPAIGN_STARTED and await has_earlier_notification(
        session, row, CAMPAIGN_STOPPED
    ):
        message = _STARTED_AGAIN
    # Чтение выше и `get_client` открыли транзакцию, а дальше сеть.
    await session.commit()
    cabinet_url = f"{settings.public_base_url}/cabinet.html"
    if client.telegram_user_id is not None and not letter_only:
        keyboard = {"inline_keyboard": [[{"text": _BTN_CABINET, "url": cabinet_url}]]}
        token = settings.bot_token.get_secret_value()
        if await send_telegram_message(
            token, client.telegram_user_id, f"{message.subject}.\n\n{message.text}", keyboard
        ):
            # Канал «почта» у такого клиента значит, что письмо со ссылкой обещано.
            if row.kind != BRIEF_RECEIVED or row.channel != EMAIL or not client.email:
                return TELEGRAM, None
            letter_only = True
        elif not client.email:
            return TELEGRAM, "telegram_failed"
    if not client.email:
        return (TELEGRAM, None) if letter_only else (EMAIL, NO_CONTACT)

    # Письмо об анкете заодно впускает в личный кабинет и подтверждает почту (A012).
    from_form = row.kind == BRIEF_RECEIVED
    link = await _claim_letter_link(session, client) if from_form else None
    if from_form and link is None:
        # Анкету отправили дважды подряд: такое же письмо со ссылкой уже ушло, второе лишнее.
        # Заодно чужими анкетами нельзя засыпать письмами владельца почты.
        since = datetime.now(UTC) - LOGIN_LINK_INTERVAL
        if await was_notified_since(session, row, EMAIL, since):
            return EMAIL, None
    # Чтения выше открыли транзакцию, а дальше сеть.
    await session.commit()
    body = client_letter(message.text, cabinet_url, login_link=link, from_form=from_form)
    if await send_letter(client.email, message.subject, body):
        return EMAIL, None
    if link is not None:
        # Не ушло: следующую ссылку можно отправить сразу, не выжидая десять минут.
        client.login_link_sent_at = None
        await session.commit()
    return EMAIL, _LETTER_FAILED if letter_only else "email_failed"
