"""Последний операторский роутер: непонятный текст, неизвестные кнопки, сбои хендлеров."""

from __future__ import annotations

import logging

from aiogram import Router
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, ErrorEvent, Message
from redis.exceptions import RedisError

from bot import screen
from bot.access import OperatorOnly
from bot.handlers.menu import show_main_menu, show_stale
from bot.keyboards import buttons

logger = logging.getLogger(__name__)

router = Router(name="fallback")
router.message.filter(OperatorOnly())
router.callback_query.filter(OperatorOnly())

_FILE_OUTSIDE = (
    "📎 Файл пока не обработан, он остался в чате.\n\n"
    "Фото или видео для рекламы: откройте анкету, нажмите «🚀 Создать рекламу» и пришлите "
    "файл ещё раз. Чтобы сохранить файл про запас, откройте карточку клиента, «🖼 Материалы».\n\n"
    "Файл, где лежат ключи от kotbot: откройте запрос, нажмите «📎 Прислать полученные ключи» "
    "и пришлите файл ещё раз. Этот экземпляр потом удалите сами."
)
_NEED_TEXT = (
    "⚠️ Здесь нужен текст или кнопка. Содержимое последнего сообщения (файл, фото, стикер) "
    "не принято."
)
_TEMPORARY = "⚠️ Временный сбой, попробуйте ещё раз через минуту."
_FAILED = "⚠️ Не получилось выполнить действие. Вернитесь в меню и попробуйте ещё раз."


@router.message()
async def unknown_message(message: Message, state: FSMContext) -> None:
    """Непонятное сообщение (текст удалит `bot/dialog.py`): вне диалога показать меню."""
    if await state.get_state() is not None:
        if message.text is None:
            await screen.redraw(message, remark=_NEED_TEXT)
        return
    if screen.has_file(message):
        await screen.show(
            message,
            _FILE_OUTSIDE,
            buttons(
                ("📥 Анкеты", "go:pending"),
                ("👥 Клиенты", "go:clients"),
                ("🔑 Ключи от kotbot", "go:keys"),
            ),
            back=screen.MENU_CD,
        )
        return
    await show_main_menu(message)


@router.callback_query()
async def unknown_button(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await show_stale(callback)


@router.error()
async def handler_failed(event: ErrorEvent) -> None:
    """Сбой хендлера: без ответа оператор смотрел бы на замерший экран."""
    if isinstance(event.exception, TelegramAPIError) and "query is too old" in str(event.exception):
        return  # экран уже показан, не успели только погасить «часики»
    logger.error("bot: handler failed", exc_info=event.exception)
    target = event.update.callback_query or event.update.message
    if target is None or not await OperatorOnly()(target):
        return
    try:
        if isinstance(target, Message):
            # Сбой мог случиться раньше `bot/dialog.py`, а в сообщении может быть пароль.
            if screen.is_command(target.text):
                await screen.delete_reply(target)
            else:
                await screen.delete_secret(target)
        if not isinstance(event.exception, RedisError):
            await screen.show(target, _FAILED)
        elif isinstance(target, Message):
            await target.answer(_TEMPORARY)  # хранилище лежит, кнопки экрана не сработают
        else:
            await screen.ack(target, _TEMPORARY, show_alert=True)
    except Exception:  # noqa: BLE001 — Telegram или Redis недоступны, показать нечем
        logger.warning("bot: failed to report the error to the operator")
