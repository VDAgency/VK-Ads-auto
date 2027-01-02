"""Секреты шага диалога: только память процесса (spec 2027-01-02, У23).

Состояние диалога лежит в Redis, поэтому телефон, код входа, `phone_code_hash` и логин
туда не пишем. После перезапуска бота или через 15 минут их нет: шаг начинается заново.
"""

from __future__ import annotations

import time

LOST = (
    "⌛ Этот шаг устарел: введённые данные не сохраняются ради безопасности. "
    "Начните подключение заново."
)
_TTL_SECONDS = 15 * 60

_values: dict[int, tuple[float, dict[str, str]]] = {}


def put(user_id: int, **values: str) -> None:
    """Запомнить или дополнить секреты шага; срок отсчитывается заново."""
    _values[user_id] = (time.monotonic(), {**get(user_id), **values})


def get(user_id: int) -> dict[str, str]:
    """Секреты шага; пусто — их не было либо они устарели."""
    saved_at, values = _values.get(user_id, (0.0, {}))
    if values and time.monotonic() - saved_at > _TTL_SECONDS:
        drop(user_id)
        return {}
    return dict(values)


def drop(user_id: int) -> None:
    """Забыть секреты: шаг завершён или прерван."""
    _values.pop(user_id, None)
