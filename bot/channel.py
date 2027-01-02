"""В каком мессенджере работает этот процесс бота: Telegram или MAX.

Экраны и хендлеры общие. Отличия, которые нельзя спрятать в `bot/max_session.py`:
в MAX нет кнопок под строкой ввода и боту нельзя удалять сообщения человека.
"""

from __future__ import annotations

_max = False


def use_max(enabled: bool = True) -> None:
    """Зовёт `bot/max_main.py` при запуске (и тесты)."""
    global _max
    _max = enabled


def is_max() -> bool:
    return _max
