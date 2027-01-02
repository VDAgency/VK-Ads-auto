"""Версионированный внутренний API ядра (`/api/v1`).

Единый контракт для всех тонких клиентов (бот, веб, mini-app). Конкретные ресурсы
добавляются по мере развития; сейчас — только служебный `ping` как шов контракта.
"""

from __future__ import annotations

from fastapi import APIRouter

from core.api.v1 import (
    ad_accounts,
    admin,
    admin_ad_accounts,
    admin_campaigns,
    admin_channels,
    admin_data,
    admin_operations,
    briefs,
    cabinet,
    cabinet_progress,
    cabinets,
    campaigns,
    clients,
    invites,
    key_requests,
    materials,
    senler,
    site,
    stats,
)

router = APIRouter(prefix="/api/v1", tags=["v1"])
router.include_router(ad_accounts.router)
router.include_router(admin.router)
router.include_router(admin_ad_accounts.router)
router.include_router(admin_campaigns.router)
router.include_router(admin_channels.router)
router.include_router(admin_data.router)
router.include_router(admin_operations.router)
router.include_router(briefs.router)
router.include_router(cabinet.router)
router.include_router(cabinet_progress.cabinet_router)
router.include_router(cabinet_progress.admin_router)
router.include_router(cabinet_progress.internal_router)
router.include_router(cabinets.router)
router.include_router(campaigns.router)
router.include_router(clients.admin_router)
router.include_router(clients.internal_router)
router.include_router(invites.router)
router.include_router(key_requests.router)
router.include_router(materials.public_router)
router.include_router(materials.cabinet_router)
router.include_router(materials.admin_router)
router.include_router(materials.internal_router)
router.include_router(senler.router)
router.include_router(site.router)
router.include_router(stats.router)


@router.get("/ping")
def ping() -> dict[str, bool]:
    """Служебная проверка доступности внутреннего API."""
    return {"pong": True}
