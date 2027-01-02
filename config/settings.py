"""Конфигурация приложения. Источник значений — переменные окружения / `.env`.

Секреты никогда не хранятся в коде — только в окружении (см. `.env.example`).
"""

from __future__ import annotations

import logging
import re
from functools import lru_cache
from typing import Annotated, Self

from pydantic import SecretStr, ValidationInfo, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

logger = logging.getLogger(__name__)

# Короче — подбираемо; дефолт ниже (22 символа) под этот порог тоже не проходит.
_MIN_SECRET_KEY_LENGTH = 32


class Settings(BaseSettings):
    """Настройки ядра, читаемые из окружения.

    Поля без значений по умолчанию (например, секреты) задаются только через env
    и в репозиторий не попадают.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        # Ошибка валидации печатает входные значения, а среди них токены и пароли.
        hide_input_in_errors=True,
    )

    # Окружение приложения: local / staging / production.
    app_env: str = "local"

    # Публичный базовый URL (для ссылок на брифы из бота).
    public_base_url: str = "https://vk-ads-auto.ru"

    # Секрет для подписи входа в кабинет клиента и админку оператора. Дефолт — только
    # для локального запуска: на проде без своего ключа приложение не стартует.
    secret_key: SecretStr = SecretStr("dev-insecure-change-me")

    # Строки подключения к инфраструктуре (значения — только из env).
    database_url: str = "postgresql+asyncpg://localhost/vk_ads_auto"
    redis_url: str = "redis://localhost:6379/0"

    # Telegram-бот. На время разработки — тестовый токен; перед сдачей заменить.
    # Пустое значение = бот не сконфигурирован.
    bot_token: SecretStr = SecretStr("")
    # Имя бота без @: из него собирается ссылка «Подключить Telegram» в личном кабинете.
    # Пусто = кнопка отвечает, что подключение не настроено.
    bot_username: str = ""
    # Кому в Telegram пишет клиент по кнопке «Написать специалисту», без @.
    operator_contact_username: str = "zhuknastya"
    # Telegram ID операторов (бот принимает команды только от них). В env —
    # список через запятую: OPERATOR_TELEGRAM_IDS=5389520473,5481870843.
    operator_telegram_ids: Annotated[frozenset[int], NoDecode] = frozenset()

    # Бот в мессенджере MAX. Пустой токен = бота нет.
    max_bot_token: SecretStr = SecretStr("")
    # Операторы в MAX: их ID в MAX и тот же человек в Telegram, через запятую:
    # OPERATOR_MAX_IDS=1234567:7654321. В ядре оператор один, под Telegram ID.
    operator_max_ids: Annotated[dict[int, int], NoDecode] = {}

    # VK Реклама (VK Ads): OAuth2-токен (Bearer) + refresh. Конфиг per-account
    # (см. PROJECT.md §6) — здесь дефолтные значения для единственного тенанта.
    vk_ads_access_token: SecretStr = SecretStr("")
    vk_ads_refresh_token: SecretStr = SecretStr("")
    vk_ads_token_type: str = "Bearer"
    # Агентский OAuth-клиент VK Ads (integrations/vk_oauth.py): выпуск токенов на
    # кабинеты клиентов агентства без подтверждения с их стороны
    # (`grant_type=agency_client_credentials`). Пусто = агентский доступ не
    # настроен — операции отвечают понятной `VkOAuthNotConfigured`, а не стучатся
    # в VK с пустыми учётными данными.
    vk_ads_client_id: SecretStr = SecretStr("")
    vk_ads_client_secret: SecretStr = SecretStr("")
    # Ключ шифрования токенов рекламных кабинетов в БД (Fernet, base64 32 байта).
    # Пусто = «не сконфигурировано»: приложение поднимается, но операции с
    # кабинетами отвечают понятной ошибкой (spec 2026-07-27 §6).
    vk_ads_secret_key: SecretStr = SecretStr("")
    # Сколько минут доверяем прошлому health-check кабинета, прежде чем перепроверить.
    # VK ограничивает 3 rps — фонового опроса нет, проверяем по требованию (§7).
    ad_account_health_ttl_minutes: int = 15
    # Боевое создание КАБИНЕТОВ VK разрешено только после подтверждения агентского
    # статуса ИП (CLAUDE.md §1.4). Флаг не ослабляется предохранителями ниже.
    vk_agency_confirmed: bool = False
    # Боевое создание КАМПАНИИ через VK Ads API. False (по умолчанию) — запуск идёт
    # заглушкой, боевых мутаций нет. Кабинет при этом берётся готовый (из брифа).
    vk_live_campaigns: bool = False
    # Автозапуск кампании после создания. False — кампания создаётся, но НЕ
    # запускается (статус `prepared`): оператор сначала смотрит её глазами,
    # деньги не тратятся. Второй предохранитель поверх `vk_live_campaigns`.
    vk_campaign_autostart: bool = False
    # Способ подключения «Разрешить» (согласие клиента на странице VK). Включать только
    # после подтверждения схемы со стороны VK и живой проверки.
    vk_oauth_code_enabled: bool = False

    # Каталог хранения загруженных креативов (persistent volume РФ-сервера).
    creatives_dir: str = "/data/creatives"

    # Ролики-отзывы сайта и `reviews.json` (том только для чтения, infra/SITE_MEDIA.md).
    site_media_dir: str = "/data/site-media"
    # Опубликованы ли на сайте документы и данные исполнителя. Тот же флаг читает
    # сборка фронта (web/lib/legal.ts): расходиться они не должны.
    site_legal_published: bool = False

    # Userbot (Telethon-сервис доставки в Telegram) — см. spec 2026-07-13 §6.
    # Пустой BASE_URL = сервис не сконфигурирован; адаптер вернёт userbot_unreachable.
    # Остальные USERBOT_-переменные читает сам сервис (userbot/config.py), не ядро.
    userbot_base_url: str = ""

    # Kotbot (браузерная автоматизация kotbot.ru) — см. spec 2026-07-17 §3.
    # Пустой BASE_URL = сервис не сконфигурирован; бот работает в мок-режиме.
    # Остальные KOTBOT_-переменные читает сам сервис (kotbot/config.py), не ядро.
    kotbot_base_url: str = ""
    # Полный автомат kotbot: создание кабинета и запрос ключей с личной страницы.
    # Выключен — способ kotbot работает полуавтоматом, как раньше.
    kotbot_auto_enabled: bool = False
    # Чат ВКонтакте с kotbot, единственный, в который автомат пишет и который читает.
    kotbot_vk_peer_id: int | None = None

    # Ручной переключатель канала интеграции (`vk_api` | `kotbot`). Пусто — канал
    # выбирается по умолчанию с health-check и фолбэком (см. `ChannelRouter`).
    integration_forced_channel: str = ""

    # Внутренний API ядра для тонких клиентов (бот ходит сюда, не в БД, §1.3 CLAUDE.md).
    # Дефолт — имя сервиса ядра в docker-compose; локально задаётся через env.
    core_base_url: str = "http://api:8000"

    # Мок-гейт статистики (§7 spec 2026-07-15 + задача 2, дефект 2). Демо-данные
    # показываются ТОЛЬКО если явно включены (`mock_stats_enabled`) И одновременно
    # нет реальных метрик, не истёк срок и клиентов меньше порога. Без явного флага
    # гейт закрыт всегда — демо не должны всплывать сами по себе (например, на
    # приёмке у заказчика). По умолчанию флаг выключен.
    mock_stats_enabled: bool = False  # env: MOCK_STATS_ENABLED
    mock_until: str = "2026-12-31"  # дата отключения демо (ISO, env: MOCK_UNTIL)
    mock_max_clients: int = 5  # порог реальных клиентов (env: MOCK_MAX_CLIENTS)

    # SMTP (доставка писем). Хост/порт общие (Beget), отправителей два:
    # info@ — информационные письма (ссылка на бриф клиенту),
    # support@ — технические (вход в кабинет/сброс пароля, задел под кабинет).
    smtp_host: str = ""
    smtp_port: int = 465
    smtp_info_user: str = ""
    smtp_info_password: SecretStr = SecretStr("")
    smtp_info_from_name: str = "VK Ads Auto"
    smtp_support_user: str = ""
    smtp_support_password: SecretStr = SecretStr("")
    smtp_support_from_name: str = "VK Ads Auto"

    @field_validator(
        "site_legal_published",
        "site_media_dir",
        "operator_contact_username",
        "kotbot_vk_peer_id",
        mode="before",
    )
    @classmethod
    def _blank_means_default(cls, value: object, info: ValidationInfo) -> object:
        """Пустая строка в `.env` — то же, что не заданная переменная, а не падение ядра."""
        if isinstance(value, str):
            return value.strip() or cls.model_fields[str(info.field_name)].default
        return value

    @field_validator("bot_username", "operator_contact_username")
    @classmethod
    def _strip_at(cls, value: str) -> str:
        return value.strip().removeprefix("@")

    @field_validator("operator_telegram_ids", mode="before")
    @classmethod
    def _parse_operator_ids(cls, value: object) -> object:
        """Разобрать список ID из строки `a,b,c` (формат env) в набор int."""
        if isinstance(value, str):
            return [int(part) for part in value.split(",") if part.strip()]
        return value

    @field_validator("operator_max_ids", mode="before")
    @classmethod
    def _parse_operator_max_ids(cls, value: object) -> object:
        """Разобрать пары `<MAX>:<Telegram>` через запятую.

        Ошибочную пару пропускаем: настройки общие, из-за неё не запустилось бы и ядро.
        """
        if not isinstance(value, str):
            return value
        parts = [part for part in value.replace(" ", "").split(",") if part]
        pairs = [part.split(":") for part in parts if re.fullmatch(r"\d+:\d+", part)]
        if len(pairs) != len(parts):
            logger.warning("OPERATOR_MAX_IDS: some pairs are not <MAX ID>:<Telegram ID>, skipped")
        return dict(pairs)

    @model_validator(mode="after")
    def _require_secret_key_in_production(self) -> Self:
        """Не дать проду подняться с ключом подписи, известным из репозитория."""
        too_short = len(self.secret_key.get_secret_value()) < _MIN_SECRET_KEY_LENGTH
        if self.app_env == "production" and too_short:
            raise ValueError(
                f"SECRET_KEY обязателен при APP_ENV=production: не короче "
                f"{_MIN_SECRET_KEY_LENGTH} символов"
            )
        return self

    def is_operator(self, telegram_id: int) -> bool:
        """True, если данный Telegram ID входит в список операторов."""
        return telegram_id in self.operator_telegram_ids


@lru_cache
def get_settings() -> Settings:
    """Вернуть закешированный экземпляр настроек (читается один раз за процесс)."""
    return Settings()
