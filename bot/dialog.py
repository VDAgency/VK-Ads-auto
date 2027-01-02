"""Прерывание ввода и уборка чата: одно место на все сценарии (spec 2027-01-02 §8.1).

Команда, кнопка меню или «Назад» во время ввода сбрасывают состояние ДО выбора
хендлера, поэтому шаг ввода их не увидит и не сохранит как пароль, ключ или контакт.
Новому сценарию делать для этого ничего не нужно.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any

from aiogram import BaseMiddleware
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import SimpleEventIsolation
from aiogram.types import CallbackQuery, Message, ReplyKeyboardRemove, TelegramObject

from bot import screen, step_secrets
from bot.access import OperatorOnly
from bot.handlers.menu import show_main_menu, show_stale
from bot.keyboards import LEGACY_BUTTONS

Handler = Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]]


_RESTARTED = "⚠️ Бот перезапускался, результат прошлого действия неизвестен. Проверьте кампании."

# Что было на экране, когда событие пришло: номер экрана и «⏳».
_arrival: ContextVar[tuple[int, bool]] = ContextVar("arrival")


class ArrivalIsolation(SimpleEventIsolation):
    """События одного оператора идут по очереди, и каждое помнит, на какой экран ответило.

    Отметку ставим до ожидания очереди: нажатие, сделанное во время долгого запроса,
    выполняется уже после показа его результата и стёрло бы этот результат.
    """

    @asynccontextmanager
    async def lock(self, key: StorageKey) -> AsyncGenerator[None, None]:
        _arrival.set((screen.version(key.chat_id), screen.is_busy(key.chat_id)))
        async with super().lock(key):
            try:
                yield
            finally:
                screen.release(key.chat_id)


async def _interrupt(user_id: int, data: dict[str, Any]) -> None:
    await data["state"].clear()
    data["raw_state"] = None  # фильтры состояний читают его, а не хранилище
    step_secrets.drop(user_id)


async def _remove_reply_keyboard(message: Message) -> None:
    """Убрать нижнюю клавиатуру прошлых версий: Telegram снимает её только сообщением."""
    sent = await message.answer("Обновляю меню…", reply_markup=ReplyKeyboardRemove())
    await screen.delete_reply(sent)


class MessageGuard(BaseMiddleware):
    """Сообщения оператора: команда прерывает ввод, само сообщение потом удаляется."""

    async def __call__(self, handler: Handler, event: TelegramObject, data: dict[str, Any]) -> Any:
        if (
            not isinstance(event, Message)
            or event.from_user is None
            or not await OperatorOnly()(event)
        ):
            return await handler(event, data)
        screen.drop_note(event)
        # Файл вне шага и документ на чужом шаге остаются в чате: он может быть нужен.
        # Документ с ключами удаляет сам хендлер, когда прочитает.
        stays = screen.has_file(event) and (
            event.document is not None or data.get("raw_state") is None
        )
        if _arrival.get()[1]:
            # Написано, пока бот был занят: результат на экране важнее.
            if not stays:
                await screen.delete_reply(event)
            return None
        if screen.is_stranded(await screen.current(event)):
            await _interrupt(event.from_user.id, data)
            screen.note(event, _RESTARTED)
            await show_main_menu(event)
            if not screen.has_file(event):
                await screen.delete_reply(event)
            return None
        text = event.text or event.caption or ""
        legacy = text in LEGACY_BUTTONS
        try:
            if legacy or screen.is_command(text):
                await _interrupt(event.from_user.id, data)
            if legacy or text.startswith("/start"):
                await _remove_reply_keyboard(event)
            return await handler(event, data)
        finally:
            if not stays:
                await screen.delete_reply(event)


class CallbackGuard(BaseMiddleware):
    """Нажатия оператора: уход с экрана прерывает ввод, запоздалое нажатие не выполняется."""

    async def __call__(self, handler: Handler, event: TelegramObject, data: dict[str, Any]) -> Any:
        if not isinstance(event, CallbackQuery) or not await OperatorOnly()(event):
            return await handler(event, data)
        screen.drop_note(event)
        pressed = event.data or ""
        drawn, was_busy = _arrival.get()
        chat_id = event.message.chat.id if event.message else event.from_user.id
        # Цифры кода набирают быстрее, чем перерисовывается экран: их не отбрасываем.
        if was_busy or (drawn != screen.version(chat_id) and not pressed.startswith("code:")):
            # Нажато до показа текущего экрана, он уже свежий: ничего не рисуем.
            await screen.ack(event, screen.STALE)
            return None
        if not isinstance(event.message, Message):
            # Telegram больше не отдаёт это сообщение: хендлерам с ним нечего делать.
            await _interrupt(event.from_user.id, data)
            await show_stale(event)
            return None
        record = await screen.current(event)
        stranded = screen.is_stranded(record)
        if stranded:
            screen.note(event, _RESTARTED)
        if event.message.message_id != record.get("message_id"):
            # Уведомление или старое сообщение: это уход с текущего шага.
            await _interrupt(event.from_user.id, data)
            if pressed.startswith(screen.OPENING_PREFIXES):
                return await handler(event, data)
            await show_stale(event)  # действие с неактуального экрана не выполняем
            return None
        if stranded:
            await _interrupt(event.from_user.id, data)
            await show_main_menu(event)
            return None
        if pressed not in record["buttons"]:
            # Второе нажатие подряд: экран уже сменился. Повторять действие нельзя,
            # а меню поверх результата запуска стёрло бы его.
            if await screen.redraw(event):
                await screen.ack(event, screen.STALE)
            else:
                await _interrupt(event.from_user.id, data)
                await show_stale(event)
            return None
        if pressed.startswith(("nav:", "go:")) or pressed == record.get("back"):
            await _interrupt(event.from_user.id, data)
        return await handler(event, data)
