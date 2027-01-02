"""Привязка токена сообщества для проверки подключения Senler (B2, spec 2026-08-24 §7).

Токен — НЕ ключ API Senler (его проект сознательно не подключает, разведка
2026-08-24): это токен доступа к самому сообществу VK, которым проверяется
штатный метод `groups.getCallbackServers` — подключён ли к сообществу чат-бот
Senler. Выпускает администратор сообщества клиента в его настройках, привязан
к одному сообществу.

Оператор вводит только сам токен — id сообщества называет сам VK
(`groups.getById` без `group_id`, `core/api/v1/senler.py`), так что сценарий
из одного шага, без риска перепутать сообщество.

Тонкий хендлер: ввод и рендер здесь, всё остальное — в ядре через
`bot/api_client` (CLAUDE.md §1.3). Сообщение с токеном удаляется из чата сразу
после приёма — тот же приём, что в `/link_userbot` и `/cabinets`
(`bot/handlers/link_userbot.py`, `bot/handlers/ad_accounts.py`).
"""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot import api_client, screen
from bot.access import OperatorOnly
from bot.api_client import CommunityTokenNotFound, CommunityTokenRejected, CoreUnavailable
from bot.states import AddCommunityToken, UnlinkCommunityToken

logger = logging.getLogger(__name__)

router = Router(name="senler")
router.message.filter(OperatorOnly())
router.callback_query.filter(OperatorOnly())

_ASK_TOKEN = (
    "Пришлите токен доступа сообщества сообщением — я сразу удалю его из чата.\n\n"
    "Токен выпускает администратор сообщества в его настройках. Это не ключ API "
    "Senler — он не нужен. По токену я сам определю, к какому сообществу он "
    "относится."
)
_ASK_REFERENCE = (
    "Пришлите короткий адрес сообщества (то, что после vk.ru/) или его "
    "числовой id — привязанный к нему токен я отвяжу."
)
_UNAVAILABLE = "Сервис временно недоступен, попробуйте позже."
_EMPTY_TOKEN = "Пустое сообщение — пришлите токен ещё раз."
_EMPTY_REFERENCE = "Пустое сообщение — пришлите адрес или id ещё раз."
_NOT_FOUND = "Активной привязки для этого сообщества не было."


def _redact(value: str) -> str:
    """Замаскировать секрет для логов: длину видно, содержимое — нет."""
    return f"<redacted:{len(value)}>"


@router.message(Command("senler_token"))
@router.callback_query(F.data == "go:senler_token")
async def start(event: Message | CallbackQuery, state: FSMContext) -> None:
    """`/senler_token` — привязать токен сообщества к проверке подключения Senler."""
    await state.set_state(AddCommunityToken.entering_token)
    await screen.show(event, _ASK_TOKEN, back="nav:settings")


@router.message(StateFilter(AddCommunityToken.entering_token))
async def got_token(message: Message, state: FSMContext) -> None:
    """Принять токен, немедленно стереть сообщение и привязать через ядро."""
    token = (message.text or "").strip()
    await screen.delete_secret(message)
    if not token:
        await screen.show(message, _EMPTY_TOKEN)
        return
    logger.info("community token received: %s", _redact(token))
    await state.clear()

    await screen.busy(message, "⏳ Проверяю токен во ВКонтакте…")
    try:
        result = await api_client.add_community_token(token)
    except CommunityTokenRejected as exc:
        await screen.show(message, f"❌ {exc.reason}")
        return
    except CoreUnavailable:
        await screen.show(message, _UNAVAILABLE)
        return

    if result.connected:
        await screen.show(
            message,
            f"✅ Токен сообщества «{result.community_name}» сохранён. Чат-бот Senler "
            "подключён — можно запускать кампанию с этой целью.",
        )
    else:
        await screen.show(
            message,
            f"⚠️ Токен сообщества «{result.community_name}» сохранён, но подключение "
            f"Senler не подтвердилось: {result.reason}",
        )


@router.message(Command("senler_unlink"))
@router.callback_query(F.data == "go:senler_unlink")
async def start_unlink(event: Message | CallbackQuery, state: FSMContext) -> None:
    """`/senler_unlink` — снять привязку токена сообщества (устаревшую или ошибочную).

    Без этой команды у оператора не было способа исправить дефект «два
    активных токена на один короткий адрес» (ревью 2026-08-24) иначе как
    правкой базы руками.
    """
    await state.set_state(UnlinkCommunityToken.entering_reference)
    await screen.show(event, _ASK_REFERENCE, back="nav:settings")


@router.message(StateFilter(UnlinkCommunityToken.entering_reference), F.text)
async def got_reference(message: Message, state: FSMContext) -> None:
    """Принять адрес/id и отвязать токен через ядро.

    Пустой или неизвестный адрес сценарий не завершает: оператор пробует ещё раз.
    """
    reference = (message.text or "").strip()
    if not reference:
        await screen.show(message, _EMPTY_REFERENCE)
        return

    try:
        await api_client.delete_community_token(reference)
    except CommunityTokenNotFound:
        # Состояние оставляем: опечатку в адресе можно исправить сразу.
        await screen.show(message, f"ℹ️ {_NOT_FOUND}\n\n{_ASK_REFERENCE}")
        return
    except CoreUnavailable:
        await state.clear()
        await screen.show(message, _UNAVAILABLE)
        return

    await state.clear()
    await screen.show(message, f"🗑 Привязка токена для «{reference}» снята.")
