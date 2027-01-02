"""Подключение рекламного кабинета словами для клиента (spec 2027-01-02 §4, §11.2).

Состояние считает `services.connections`. Здесь оно переводится в то, что можно показать
клиенту: без запросов ключей, внутренних ошибок и названий сторонних сервисов.
"""

from __future__ import annotations

from dataclasses import dataclass

from config.settings import get_settings

from services.account_settings import CLIENT_KEYS, OAUTH
from services.connections import (
    ATTENTION,
    CABINET_CREATING,
    CONNECTED,
    NEEDS_REVIEW,
    ConnectionView,
)

# Кабинет подключает оператор: через kotbot, агентство или другим своим способом.
SPECIALIST = "specialist"

_TITLES = {
    CONNECTED: "Подключён",
    NEEDS_REVIEW: "Проверяем доступ",
    CABINET_CREATING: "Создаём рекламный кабинет",
    ATTENTION: "Доступ перестал работать",
}
_WAITING = {
    CLIENT_KEYS: ("Ждём ключи", "Введите ключи доступа к рекламному кабинету."),
    OAUTH: ("Ждём разрешение", "Нажмите «Разрешить» и подтвердите доступ на странице VK."),
    SPECIALIST: ("Подключаем рекламный кабинет", "Этим занимается специалист."),
}
_HINTS = {
    CONNECTED: "Всё готово, от вас ничего не нужно.",
    NEEDS_REVIEW: "Специалист проверяет, что это ваш рекламный кабинет.",
    CABINET_CREATING: "Этим занимается специалист, от вас ничего не нужно.",
}
_RECONNECT = {
    CLIENT_KEYS: "Введите новые ключи доступа к рекламному кабинету.",
    OAUTH: "Нажмите «Разрешить» ещё раз.",
    SPECIALIST: "Специалист уже знает и восстановит доступ.",
}


@dataclass(frozen=True, slots=True)
class ClientConnection:
    """`method`: `client_keys` | `oauth` | `specialist`. `keys_expected` и
    `consent_expected` — ждём ли сейчас от клиента ключей или нажатия «Разрешить»."""

    state: str
    title: str
    hint: str
    method: str
    keys_expected: bool
    consent_expected: bool
    cabinet_title: str | None
    cabinet_number: str | None


def client_connection(view: ConnectionView) -> ClientConnection:
    method = view.method
    if method != CLIENT_KEYS and not (method == OAUTH and get_settings().vk_oauth_code_enabled):
        method = SPECIALIST
    if view.state == ATTENTION:
        title, hint = _TITLES[ATTENTION], _RECONNECT[method]
    elif view.state in _TITLES:
        title, hint = _TITLES[view.state], _HINTS[view.state]
    else:
        title, hint = _WAITING[method]
    client_turn = view.state not in (CONNECTED, NEEDS_REVIEW, CABINET_CREATING)
    account = view.ad_account
    return ClientConnection(
        state=view.state,
        title=title,
        hint=hint,
        method=method,
        keys_expected=client_turn and method == CLIENT_KEYS,
        consent_expected=client_turn and method == OAUTH,
        cabinet_title=account.title if account else None,
        cabinet_number=account.external_id if account else None,
    )
