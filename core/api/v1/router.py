"""Версионированный внутренний API ядра (`/api/v1`).

Единый контракт для всех тонких клиентов (бот, веб, mini-app). Конкретные ресурсы
добавляются по мере развития; сейчас — только служебный `ping` как шов контракта.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from core.api.v1 import (
    ad_accounts,
    admin,
    admin_ad_accounts,
    admin_campaigns,
    admin_channels,
    admin_data,
    admin_operations,
    analytics,
    briefs,
    cabinet,
    cabinet_analytics,
    cabinet_connection,
    cabinet_progress,
    cabinet_telegram,
    cabinets,
    campaigns,
    client_keys,
    clients,
    connections,
    invites,
    key_requests,
    materials,
    miniapp,
    senler,
    site,
    stats,
    vk_callback,
)
from core.api.v1.client_notifications import deliver_client_notifications

# Доставка уведомлений клиенту подключена ко всем маршрутам сразу: действие, которое их
# записало, может быть в любом, а без отметки в сессии зависимость ничего не делает.
router = APIRouter(
    prefix="/api/v1", tags=["v1"], dependencies=[Depends(deliver_client_notifications)]
)
router.include_router(ad_accounts.router)
router.include_router(admin.router)
router.include_router(admin.internal_router)
router.include_router(admin_ad_accounts.router)
router.include_router(admin_campaigns.router)
router.include_router(admin_channels.router)
router.include_router(admin_data.router)
router.include_router(admin_operations.router)
router.include_router(analytics.admin_router)
router.include_router(analytics.internal_router)
router.include_router(briefs.router)
router.include_router(cabinet.router)
router.include_router(cabinet_connection.router)
router.include_router(cabinet_telegram.router)
router.include_router(cabinet_telegram.internal_router)
router.include_router(cabinet_analytics.router)
router.include_router(cabinet_progress.cabinet_router)
router.include_router(cabinet_progress.admin_router)
router.include_router(cabinet_progress.internal_router)
router.include_router(cabinets.router)
router.include_router(campaigns.router)
router.include_router(client_keys.admin_router)
router.include_router(client_keys.internal_router)
router.include_router(clients.admin_router)
router.include_router(clients.internal_router)
router.include_router(connections.admin_router)
router.include_router(connections.internal_router)
router.include_router(invites.router)
router.include_router(key_requests.router)
router.include_router(miniapp.router)
router.include_router(materials.public_router)
router.include_router(materials.cabinet_router)
router.include_router(materials.admin_router)
router.include_router(materials.internal_router)
router.include_router(senler.router)
router.include_router(site.router)
router.include_router(stats.router)
router.include_router(vk_callback.router)


@router.get("/ping")
def ping() -> dict[str, bool]:
    """Служебная проверка доступности внутреннего API."""
    return {"pong": True}
