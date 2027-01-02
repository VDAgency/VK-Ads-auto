"""Точка входа бота в MAX (spec 2027-01-02-max-bot): те же экраны, что у Telegram-бота.

Запуск: `python -m bot.max_main` (сервис `bot-max`). События MAX присылает сам на
`{PUBLIC_BASE_URL}/max/webhook`: опрос он разрешает только для разработки.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
from typing import Any, Final

from aiogram import Bot, Dispatcher
from aiohttp import web
from config.settings import get_settings
from integrations.max_api import MaxApi, MaxApiError

from bot import channel
from bot.main import build_dispatcher, build_storage, start_pollers
from bot.max_session import MaxSession
from bot.menu import setup_bot_commands

logger = logging.getLogger(__name__)

WEBHOOK_PATH: Final = "/max/webhook"
_PORT: Final = 8003
_EVENTS: Final = ("message_created", "message_callback", "bot_started")
# После восьми часов без ответа MAX сам отписывает бота: подтверждаем подписку каждый час.
_RESUBSCRIBE_INTERVAL: Final = 3600.0


def webhook_secret(token: str) -> str:
    """Секрет подписки. Из токена, чтобы не заводить ещё одну переменную."""
    return hmac.new(token.encode(), b"max-webhook", hashlib.sha256).hexdigest()


def build_app(
    bot: Bot, session: MaxSession, dispatcher: Dispatcher, secret: str
) -> web.Application:
    """Приёмник событий. Отвечает сразу, обрабатывает после: запуск рекламы дольше 30 секунд,
    а без ответа за это время MAX прислал бы то же нажатие ещё раз."""
    running: set[asyncio.Task[Any]] = set()

    async def receive(request: web.Request) -> web.Response:
        given = request.headers.get("X-Max-Bot-Api-Secret", "")
        if not hmac.compare_digest(given.encode(), secret.encode()):
            return web.Response(status=403)
        try:
            updates = await session.updates(bot, await request.json())
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            # Повтор не поможет: формат другой. Только тип, в событии личные данные.
            logger.error("max: event was not understood: %s", type(exc).__name__)
            return web.Response()
        for update in updates:
            task = asyncio.create_task(dispatcher.feed_update(bot, update))
            running.add(task)
            task.add_done_callback(running.discard)
        return web.Response()

    app = web.Application()
    app.router.add_post(WEBHOOK_PATH, receive)
    return app


async def _subscribe(api: MaxApi, secret: str) -> None:
    url = get_settings().public_base_url.rstrip("/") + WEBHOOK_PATH
    await api.call(
        "POST",
        "/subscriptions",
        json={"url": url, "update_types": list(_EVENTS), "secret": secret},
    )


async def run() -> None:
    """Принимать события MAX. Требует заданного `MAX_BOT_TOKEN`."""
    settings = get_settings()
    token = settings.max_bot_token.get_secret_value()
    if not token:
        raise RuntimeError("MAX_BOT_TOKEN не задан — бот MAX не запускается")
    unknown = set(settings.operator_max_ids.values()) - settings.operator_telegram_ids
    if unknown or not settings.operator_max_ids:
        logger.warning("max: OPERATOR_MAX_IDS is empty or names unknown operators")
    channel.use_max()
    storage = await build_storage(settings.redis_url, prefix="max")
    api = MaxApi(token)
    session = MaxSession(api, settings.operator_max_ids, storage)
    me = await api.call("GET", "/me")
    # Токен aiogram не нужен, из строки он берёт только номер бота.
    bot = Bot(f"{me['user_id']}:max", session=session)
    secret = webhook_secret(token)
    runner = web.AppRunner(
        build_app(bot, session, build_dispatcher(storage), secret), access_log=None
    )
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", _PORT).start()
    await setup_bot_commands(bot)
    await _subscribe(api, secret)
    pollers = start_pollers(bot)
    try:
        while True:
            await asyncio.sleep(_RESUBSCRIBE_INTERVAL)
            try:
                await _subscribe(api, secret)
            except MaxApiError as exc:
                logger.warning("max: subscription was not confirmed: HTTP %s", exc.status)
    finally:
        for poller in pollers:
            poller.cancel()
        await runner.cleanup()
        await bot.session.close()


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    # httpx пишет в журнал адреса запросов, а в них номера людей и ссылки на файлы.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.run(run())


if __name__ == "__main__":
    main()
