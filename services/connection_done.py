"""Что происходит после успешного подключения рекламного кабинета клиента."""

from __future__ import annotations

from db.repositories import get_client, get_latest_campaign_for_brief, list_client_briefs
from sqlalchemy.ext.asyncio import AsyncSession

from services.clients import display_name
from services.notifier import NotifyButton, notify_operator


async def on_connected(session: AsyncSession, account_id: int, client_id: int) -> None:
    """Сообщить оператору о подключении. Звать один раз и ПОСЛЕ коммита.

    Общий шаг всех способов подключения. Запросы ключей к этому моменту уже закрыты
    самим подключением. В VK ничего не создаём: кампанию проверяет и запускает
    оператор (D022). Готовой к проверке называем только анкету без кампании, иначе
    замена ключей у идущей рекламы звала бы запускать её второй раз.
    """
    client = await get_client(session, account_id, client_id)
    if client is None:
        return
    briefs = await list_client_briefs(session, account_id, client_id)
    ready = bool(briefs) and (
        await get_latest_campaign_for_brief(session, account_id, briefs[0].id) is None
    )
    text = f"✅ Клиент «{display_name(client)}»: рекламный кабинет подключён"
    button = NotifyButton("👤 Открыть клиента", "client", client_id)
    await notify_operator(f"{text}, кампания готова к проверке." if ready else f"{text}.", [button])
