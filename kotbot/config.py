"""Конфигурация сервиса kotbot. Значения — только из окружения (spec §4).

Отдельно от `config.settings` ядра: kotbot — самостоятельный контейнер и не
должен тянуть зависимости ядра. Секрет (`KOTBOT_SECRET_KEY`) — только в env.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class KotbotSettings(BaseSettings):
    """Настройки kotbot-сервиса, читаемые из окружения."""

    model_config = SettingsConfigDict(
        env_prefix="KOTBOT_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        # Compose передаёт незаданную переменную пустой строкой: это «не задано».
        env_ignore_empty=True,
    )

    # Ключ Fernet (base64, 32 байта) для шифрования кредов и storage_state.
    # Пустой ключ = сервис не сконфигурирован: поднимается, но auth/actions
    # отвечают 400 `not_configured` (spec §4).
    secret_key: str = ""

    # Каталог зашифрованных файлов: credentials.enc, state.{strategy}.json.enc
    # (persistent volume, файлы 0600).
    secrets_dir: str = "/secrets/kotbot"

    # Базовый URL kotbot.ru (переопределяется в тестовой среде).
    site_url: str = "https://kotbot.ru"

    # Параметры браузера (используются Playwright-бэкендом, K-PR3).
    headless: bool = True
    browser_channel: str = ""  # локально можно "chrome" (VPN/TLS, spec §14)
    nav_timeout_ms: int = 30000

    # Создание кабинетов и просьбы в личном чате VK (spec 2027-01-02 §6.3). Выключено:
    # новые маршруты отвечают 503 `auto_disabled`, наружу ничего не уходит.
    auto_enabled: bool = False
    # Единственный чат VK, в который разрешено писать. Не задан: писать некуда.
    vk_peer_id: int | None = None
    # Головной аккаунт VK Рекламы, внутри которого kotbot заводит кабинеты клиентов.
    head_account_id: str = ""


@lru_cache
def get_settings() -> KotbotSettings:
    """Вернуть закешированный экземпляр настроек kotbot."""
    return KotbotSettings()
