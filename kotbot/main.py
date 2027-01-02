"""FastAPI-приложение kotbot-сервиса (spec §3, §4).

Собирает `KotbotAutomation` (синглтон на процесс) из настроек и отдаёт её
роутерам через dependency. Бэкенд — `PlaywrightBackend` (браузер стартует лениво,
первым флоу; браузеры установлены только в образе kotbot). Порт 8002 наружу не
публикуется (см. docker-compose).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from kotbot.advertisers import AdvertiserService
from kotbot.api import actions, auth, auto, health
from kotbot.browser import PlaywrightBackend
from kotbot.config import KotbotSettings, get_settings
from kotbot.service import KotbotAutomation
from kotbot.store import CredentialStore, JournalStore, StateStore
from kotbot.vkchat import VkChat


def build_automation(settings: KotbotSettings, browser: PlaywrightBackend) -> KotbotAutomation:
    """Собрать `KotbotAutomation` из настроек сервиса."""
    return KotbotAutomation(
        credentials=CredentialStore(settings.secret_key, settings.secrets_dir),
        states=StateStore(settings.secret_key, settings.secrets_dir),
        backend=browser,
    )


def build_auto(
    settings: KotbotSettings, browser: PlaywrightBackend, automation: KotbotAutomation
) -> auto.AutoServices | None:
    """Сервисы кабинетов и чата VK; при выключенном флаге их просто нет."""
    if not settings.auto_enabled:
        return None
    key, directory = settings.secret_key, settings.secrets_dir
    states = StateStore(key, directory)
    return auto.AutoServices(
        advertisers=AdvertiserService(
            settings,
            states,
            JournalStore(key, directory, "advertisers"),
            relogin=automation.relogin_email,
        ),
        chat=VkChat(
            settings,
            browser,
            states,
            JournalStore(key, directory, "vkchat"),
            release_expired=automation.prune_expired,
        ),
    )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Создать автоматизацию на старте, закрыть браузер на остановке.

    Если автоматизация уже задана (тест инъектировал свою) — не перезаписываем.
    """
    if getattr(app.state, "automation", None) is None:
        settings = get_settings()
        # Один браузер на вход и на чат: общий Lock не даёт им мешать друг другу.
        browser = PlaywrightBackend(settings)
        app.state.automation = build_automation(settings, browser)
        app.state.auto = build_auto(settings, browser, app.state.automation)
    yield
    await app.state.automation.shutdown()


def create_app() -> FastAPI:
    """Фабрика приложения (упрощает тестирование с подменённой автоматизацией)."""
    app = FastAPI(title="VK-Ads-auto kotbot", lifespan=lifespan)
    app.include_router(auth.router)
    app.include_router(actions.router)
    app.include_router(health.router)
    app.include_router(auto.router)
    auto.add_error_handlers(app)
    return app


app = create_app()
