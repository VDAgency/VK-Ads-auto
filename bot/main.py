"""Точка входа Telegram-бота (aiogram 3, long-polling).

Бот — тонкий клиент: команды только от операторов, вся логика — в сервисах ядра.
Запуск: `python -m bot.main` (сервис `bot` в docker-compose).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from aiogram import Bot, Dispatcher, Router
from aiogram.fsm.storage.base import BaseStorage, DefaultKeyBuilder
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.fsm.storage.redis import RedisStorage
from config.settings import get_settings
from redis.exceptions import RedisError

from bot import api_client, key_requests_poll, kotbot_watch, screen, userbot_watch
from bot.dialog import ArrivalIsolation, CallbackGuard, MessageGuard
from bot.handlers import (
    ad_accounts,
    admin,
    analytics,
    brief_card,
    campaigns,
    clients,
    connection,
    creative,
    fallback,
    guest,
    key_requests,
    link_kotbot,
    link_userbot,
    menu,
    notify_go,
    pending,
    send_brief,
    senler,
    set_password,
    settings,
    start,
    surfaces,
    userbot_status,
)
from bot.handlers import help as help_handler
from bot.menu import setup_bot_commands

logger = logging.getLogger(__name__)

# Незаконченный диалог и запись о рабочем сообщении живут неделю: в них контакты
# клиентов, вечно хранить их незачем.
_DIALOG_TTL = timedelta(days=7)
_REDIS_ATTEMPTS = 5


def routers() -> list[Router]:
    """Роутеры в порядке разбора апдейта. Порядок значим — см. комментарии.

    Отдельно от `build_dispatcher`, потому что роутеры — синглтоны модулей:
    привязать их к диспетчеру можно один раз за процесс, а проверять порядок
    в тестах нужно без побочных эффектов.
    """
    return [
        start.router,
        menu.router,
        help_handler.router,
        clients.router,
        connection.router,
        send_brief.router,
        pending.router,
        brief_card.router,
        creative.router,
        campaigns.router,
        analytics.router,
        admin.router,
        set_password.router,
        settings.router,
        link_userbot.router,
        link_kotbot.router,
        ad_accounts.router,
        senler.router,
        surfaces.router,
        userbot_status.router,
        key_requests.router,
        # `go:<действие>:<id>` с уведомлений; разделы `go:<раздел>` разобраны выше.
        notify_go.router,
        # Непонятный текст и неизвестные кнопки — после всех операторских роутеров.
        fallback.router,
        # Меню клиентов и незнакомцев — последним: ловит только не-операторские апдейты.
        guest.router,
    ]


async def build_storage(
    redis_url: str, *, retry_delay: float = 1.0, prefix: str = "fsm"
) -> BaseStorage:
    """Хранилище диалогов: Redis, а если при запуске он недоступен — память процесса.

    `prefix` у каждого мессенджера свой: у оператора в них один и тот же номер.
    """
    storage = RedisStorage.from_url(
        redis_url,
        connection_kwargs={"socket_connect_timeout": 3, "socket_timeout": 5},
        key_builder=DefaultKeyBuilder(prefix=prefix, with_destiny=True),
        state_ttl=_DIALOG_TTL,
        data_ttl=_DIALOG_TTL,
    )
    # При общем старте контейнеров Redis может подняться на пару секунд позже бота.
    for attempt in range(_REDIS_ATTEMPTS):
        if attempt:
            await asyncio.sleep(retry_delay)
        try:
            await storage.redis.ping()
        except (RedisError, OSError):
            continue
        return storage
    await storage.close()
    logger.warning("Redis is unreachable: dialogs are kept in memory and will not survive restart")
    return MemoryStorage()


def build_dispatcher(storage: BaseStorage | None = None) -> Dispatcher:
    """Собрать диспетчер со всеми роутерами.

    Изоляция событий: нажатия одного оператора выполняются по очереди, поэтому два
    быстрых нажатия не работают с одним и тем же состоянием.
    """
    storage = storage or MemoryStorage()
    screen.configure(storage)
    dispatcher = Dispatcher(storage=storage, events_isolation=ArrivalIsolation())
    dispatcher.message.outer_middleware(MessageGuard())
    dispatcher.callback_query.outer_middleware(CallbackGuard())
    for router in routers():
        dispatcher.include_router(router)
    return dispatcher


def start_pollers(bot: Bot) -> list[asyncio.Task[None]]:
    """Фоновые проверки связи (без адреса сервиса не запускаются).

    userbot — баннер в /send_brief при неавторизованной сессии; kotbot — уведомление
    операторам на переходе healthy→unhealthy.
    """
    pollers: list[asyncio.Task[None]] = []
    if api_client.userbot_configured():
        pollers.append(asyncio.create_task(userbot_watch.poll_forever(bot)))
    if api_client.kotbot_configured():
        pollers.append(asyncio.create_task(kotbot_watch.poll_forever(bot)))
    return pollers


async def run() -> None:
    """Запустить long-polling. Требует заданного `BOT_TOKEN`."""
    token = get_settings().bot_token.get_secret_value()
    if not token:
        raise RuntimeError("BOT_TOKEN не задан — бот не запускается")
    bot = Bot(token=token)
    await setup_bot_commands(bot)
    dispatcher = build_dispatcher(await build_storage(get_settings().redis_url))
    pollers = start_pollers(bot)
    if get_settings().kotbot_auto_enabled:
        pollers.append(asyncio.create_task(key_requests_poll.poll_forever()))
    try:
        await dispatcher.start_polling(bot)
    finally:
        for poller in pollers:
            poller.cancel()


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
