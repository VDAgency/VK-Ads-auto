"""Уведомления клиенту: Telegram, а если он не подключён или не сработал, почта (spec §9, У15).

Два шага. `record*` пишет намерение в транзакции самого действия: действие откатилось,
значит и уведомлять не о чем. `deliver` отправляет после коммита своими короткими
транзакциями, ни одна не открыта во время обращения к сети. Зовут его зависимость API
`deliver_client_notifications` (сразу после ответа) и ежечасная синхронизация: она
повторяет неудачные и подбирает те, до которых дело не дошло из-за перезапуска.

Каждое событие уходит один раз: уникальный ключ `(account_id, client_id, kind, entity_id)`.
Поэтому о повторном включении или остановке той же кампании клиент не узнаёт.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final

from config.settings import get_settings
from db.client_notifications import (
    add_client_notification,
    claim_client_notification,
    drop_client_notification,
    finish_client_notification,
    list_due_client_notifications,
    was_notified_since,
)
from db.clients import claim_login_link, list_own_ad_accounts
from db.models import Campaign, Client, ClientNotification
from db.repositories import get_brief, get_campaign, get_client
from sqlalchemy.ext.asyncio import AsyncSession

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
# Какой статус кампании должен быть в момент отправки. Строками: `campaign_status`
# импортирует этот модуль.
_CAMPAIGN_STATUS: Final = {CAMPAIGN_STARTED: "launched", CAMPAIGN_STOPPED: "stopped"}
_BTN_CABINET: Final = "Открыть личный кабинет"


# --- намерение (в транзакции действия) -----------------------------------------


async def record(session: AsyncSession, client: Client, kind: str, entity_id: int) -> bool:
    """Записать, что клиента надо уведомить. Коммит на вызывающем, в сеть не ходит.

    `False` — клиент в архиве или об этом событии уже уведомляли.
    """
    if client.archived_at is not None:
        return False
    channel = TELEGRAM if client.telegram_user_id else EMAIL
    added = await add_client_notification(
        session, client.account_id, client.id, kind, entity_id, channel
    )
    if added:
        session.info[_RECORDED] = True
    return added


async def record_campaign(session: AsyncSession, campaign: Campaign, kind: str) -> bool:
    """То же о кампании. Кампании, которой точно нет в VK, не касается."""
    if not _exists_in_vk(campaign):
        return False
    client_id = campaign.client_id
    if client_id is None:
        brief = await get_brief(session, campaign.account_id, campaign.brief_id)
        client_id = brief.client_id if brief is not None else None
    client = (
        await get_client(session, campaign.account_id, client_id) if client_id is not None else None
    )
    return client is not None and await record(session, client, kind, campaign.id)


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
    try:
        async with _own(session) as own:
            due = await list_due_client_notifications(
                own, account_id, max_attempts=MAX_ATTEMPTS if retry else 1, limit=_BATCH
            )
    except Exception:  # noqa: BLE001
        logger.exception("client notifications could not be listed")
        return
    for notification_id, attempts in due:
        try:
            await _deliver_one(session, account_id, notification_id, attempts)
        except Exception:  # noqa: BLE001 — одно уведомление не должно мешать остальным
            logger.exception("client notification %s was not processed", notification_id)


def _own(session: AsyncSession) -> AsyncSession:
    return AsyncSession(session.bind, expire_on_commit=False)


async def _deliver_one(
    session: AsyncSession, account_id: int, notification_id: int, attempts: int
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
        # Закрыть транзакцию чтения: дальше сеть.
        await own.commit()
        channel, error = await _send(own, client, row)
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
        return (
            client is not None
            and client.connection_attempt == row.entity_id
            and not await _has_working_cabinet(session, client)
        )
    return True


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
    session: AsyncSession, client: Client, row: ClientNotification
) -> tuple[str, str | None]:
    """Отправить. Ответ — каким каналом и код ошибки (`None`: доставлено)."""
    settings = get_settings()
    message = _MESSAGES[row.kind]
    cabinet_url = f"{settings.public_base_url}/cabinet.html"
    if client.telegram_user_id is not None:
        keyboard = {"inline_keyboard": [[{"text": _BTN_CABINET, "url": cabinet_url}]]}
        token = settings.bot_token.get_secret_value()
        if await send_telegram_message(
            token, client.telegram_user_id, f"{message.subject}.\n\n{message.text}", keyboard
        ):
            return TELEGRAM, None
        if not client.email:
            return TELEGRAM, "telegram_failed"
    if not client.email:
        return EMAIL, "no_contact"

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
    return EMAIL, "email_failed"
