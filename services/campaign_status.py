"""Смена статуса кампании: единственное место, где он меняется (spec 2027-01-02 §14а, У15).

Запуск, включение показов, остановка и синхронизация зовут `transition`. Сюда же
подключены действия «при смене статуса» (уведомления клиенту): писать их в каждом
вызывающем значило бы однажды забыть. Коммит на вызывающем, уведомление здесь только
отмечается в строке кампании и уходит после коммита (`services/client_notify.py`).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from db.models import Campaign
from db.repositories import set_campaign_status
from sqlalchemy.ext.asyncio import AsyncSession

from services.client_notify import CAMPAIGN_STARTED, CAMPAIGN_STOPPED, note_campaign

logger = logging.getLogger(__name__)

PREPARED = "prepared"
LAUNCHED = "launched"
MODERATION = "moderation"
STOPPED = "stopped"
FAILED = "failed"
CAMPAIGN_STATUSES = frozenset({PREPARED, LAUNCHED, MODERATION, STOPPED, FAILED})

# Кампания включена на площадке: показы идут либо начнутся после модерации.
RUNNING_STATUSES = frozenset({LAUNCHED, MODERATION})


def in_vk(campaign: Campaign) -> bool:
    """Есть ли кампания в VK. Запись заглушки (`integrations/stub.py`) включить нельзя."""
    return bool(campaign.external_id) and not str(campaign.external_id).startswith("stub-campaign-")


async def transition(
    session: AsyncSession, campaign: Campaign, new_status: str, *, notify_client: bool = True
) -> bool:
    """Перевести кампанию в `new_status`. `False`: статус уже такой, ничего не сделано.

    Дату первого включения (`launched_at`) ставит сама; повторное включение после
    остановки её не сдвигает. Возврат в `prepared` значит, что показов не было:
    предположительная дата стирается.

    `notify_client=False` — статус `launched` поставлен из осторожности (остановить не
    вышло, показы только возможны): клиенту о запуске не сообщаем.
    """
    if new_status not in CAMPAIGN_STATUSES:
        raise ValueError(f"unknown campaign status: {new_status!r}")
    previous = campaign.status
    if previous == new_status:
        return False

    if new_status == PREPARED:
        campaign.launched_at = None
    notice = None
    if notify_client and new_status == LAUNCHED:
        notice = CAMPAIGN_STARTED
    elif notify_client and new_status == STOPPED and previous in RUNNING_STATUSES:
        notice = CAMPAIGN_STOPPED
    note_campaign(session, campaign, notice)
    started = new_status in RUNNING_STATUSES and previous not in RUNNING_STATUSES
    # Всё изменённое в кампании уходит одним UPDATE. Второй в той же транзакции PostgreSQL
    # проверил бы внешние ключи заново и встал за клиентом, которого держит объединение.
    with session.no_autoflush:
        await set_campaign_status(
            session,
            campaign.account_id,
            campaign.id,
            new_status,
            launched_at=datetime.now(UTC) if started and campaign.launched_at is None else None,
        )
    logger.info("campaign %s status: %s -> %s", campaign.id, previous, new_status)
    return True
