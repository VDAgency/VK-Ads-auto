"""Фоновый опрос ответов kotbot (spec 2027-01-02, У21): раз в 2 минуты зовёт ядро.

Есть ли что проверять, решает ядро: без открытых запросов оно отвечает сразу. Уведомления
оператору тоже шлёт ядро. Запускается только при `KOTBOT_AUTO_ENABLED`.
"""

from __future__ import annotations

import asyncio
import logging

from bot import key_requests_client
from bot.api_client import CoreUnavailable

logger = logging.getLogger(__name__)

INTERVAL = 120.0


async def check_once() -> None:
    """Один опрос; сбой не останавливает цикл."""
    try:
        error = await key_requests_client.poll()
    except (CoreUnavailable, key_requests_client.KeyRequestRefused) as exc:
        logger.warning("key requests poll failed: %s", type(exc).__name__)
        return
    except Exception:  # noqa: BLE001 — упавшая задача молча остановила бы опрос до перезапуска
        logger.exception("key requests poll failed")
        return
    if error:
        logger.info("key requests poll: %s", error)


async def poll_forever(interval: float = INTERVAL) -> None:
    """Бесконечный цикл опроса (фоновая задача в bot/main.py)."""
    while True:
        await check_once()
        await asyncio.sleep(interval)
