"""Настройки оператора: способ подключения рекламных кабинетов по умолчанию.

Здесь же решается, какие способы сейчас доступны: каналы показывают недоступный
способ серым с причиной и сами флаги не читают. Коммит — на вызывающем.
"""

from __future__ import annotations

from dataclasses import dataclass

from config.settings import Settings, get_settings
from db.models import IntegrationConfig
from db.repositories import find_integration_config
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

KOTBOT = "kotbot"
CLIENT_KEYS = "client_keys"
AGENCY = "agency"
OAUTH = "oauth"

METHOD_TITLES = {
    KOTBOT: "Через kotbot",
    CLIENT_KEYS: "Ключи от клиента",
    AGENCY: "Через агентство",
    OAUTH: "Кнопка «Разрешить»",
}


class UnknownMethodError(Exception):
    """Такого способа подключения нет."""


class MethodUnavailableError(Exception):
    """Способ сейчас недоступен. `reason` можно показать человеку."""

    def __init__(self, method: str, reason: str) -> None:
        super().__init__(method)
        self.method = method
        self.reason = reason


@dataclass(frozen=True, slots=True)
class MethodAvailability:
    """Способ подключения и можно ли его выбрать. `reason` заполнена у недоступного."""

    method: str
    title: str
    available: bool
    reason: str | None = None


def _blocked_reason(method: str, settings: Settings) -> str | None:
    if method == KOTBOT and not settings.kotbot_auto_enabled:
        return "Автоматическое создание кабинета через kotbot пока выключено"
    if method == AGENCY:
        if not settings.vk_agency_confirmed:
            return "Статус агентства в VK ещё не подтверждён"
        if not (
            settings.vk_ads_client_id.get_secret_value()
            and settings.vk_ads_client_secret.get_secret_value()
        ):
            return "Не заданы ключи агентства"
    if method == OAUTH and not settings.vk_oauth_code_enabled:
        return "VK ещё не подтвердил этот способ"
    return None


def connection_methods(settings: Settings | None = None) -> list[MethodAvailability]:
    """Все способы по порядку показа."""
    cfg = settings or get_settings()
    return [
        MethodAvailability(method, title, reason is None, reason)
        for method, title in METHOD_TITLES.items()
        for reason in [_blocked_reason(method, cfg)]
    ]


def ensure_method_available(method: str, settings: Settings | None = None) -> None:
    """Бросает `UnknownMethodError` или `MethodUnavailableError`."""
    if method not in METHOD_TITLES:
        raise UnknownMethodError(method)
    reason = _blocked_reason(method, settings or get_settings())
    if reason is not None:
        raise MethodUnavailableError(method, reason)


async def get_config(session: AsyncSession, account_id: int) -> IntegrationConfig:
    """Строка настроек тенанта; при первом обращении создаётся."""
    config = await find_integration_config(session, account_id)
    if config is not None:
        return config
    try:
        async with session.begin_nested():
            config = IntegrationConfig(account_id=account_id)
            session.add(config)
        return config
    except IntegrityError:
        # Параллельный запрос успел создать строку раньше.
        existing = await find_integration_config(session, account_id)
        if existing is None:
            raise
        return existing


async def get_default_method(session: AsyncSession, account_id: int) -> str:
    """Способ по умолчанию. Только читает: нужен на каждом показе клиента."""
    config = await find_integration_config(session, account_id)
    return config.default_connection_method if config is not None else KOTBOT


async def set_default_method(session: AsyncSession, account_id: int, method: str) -> None:
    ensure_method_available(method)
    config = await get_config(session, account_id)
    config.default_connection_method = method
    await session.flush()
