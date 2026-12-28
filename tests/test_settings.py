import os
from collections.abc import Iterator

import pytest
from config.settings import Settings, get_settings
from pydantic import SecretStr, ValidationError


@pytest.fixture(autouse=True)
def _clear_settings_cache() -> Iterator[None]:
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_default_app_env_is_local() -> None:
    settings = Settings(_env_file=None)
    assert settings.app_env == "local"


def test_app_env_read_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("SECRET_KEY", "k" * 32)
    settings = Settings(_env_file=None)
    assert settings.app_env == "production"


@pytest.mark.parametrize("secret_key", [None, "", "dev-insecure-change-me", "k" * 31])
def test_production_refuses_weak_secret_key(
    monkeypatch: pytest.MonkeyPatch, secret_key: str | None
) -> None:
    # Значение по умолчанию лежит в публичном репозитории: с ним любой подпишет себе
    # вход оператора. Поэтому прод без своего ключа не должен запускаться вовсе.
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("BOT_TOKEN", "must-not-leak")
    if secret_key is None:
        monkeypatch.delenv("SECRET_KEY", raising=False)
    else:
        monkeypatch.setenv("SECRET_KEY", secret_key)
    with pytest.raises(ValidationError, match="SECRET_KEY") as error:
        Settings(_env_file=None)
    # Ошибка старта попадает в логи контейнера — остальных секретов в ней быть не должно.
    assert "must-not-leak" not in str(error.value)


def test_local_starts_without_secret_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SECRET_KEY", raising=False)
    assert Settings(_env_file=None).app_env == "local"


def test_get_settings_is_cached() -> None:
    assert get_settings() is get_settings()


def test_no_secret_baked_into_defaults() -> None:
    # Дефолты не должны содержать секретов (пароли/токены приходят только из env).
    assert "BOT_TOKEN" not in os.environ.get("DATABASE_URL", "")
    settings = Settings(_env_file=None)
    assert "password" not in settings.database_url.lower()


def test_token_fields_default_empty() -> None:
    settings = Settings(_env_file=None)
    assert settings.bot_token.get_secret_value() == ""
    assert settings.vk_ads_access_token.get_secret_value() == ""
    assert settings.vk_ads_refresh_token.get_secret_value() == ""
    assert settings.vk_ads_token_type == "Bearer"
    assert settings.operator_telegram_ids == frozenset()


def test_tokens_read_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_TOKEN", "test-bot-token")
    monkeypatch.setenv("VK_ADS_ACCESS_TOKEN", "vk-access")
    settings = Settings(_env_file=None)
    assert settings.bot_token.get_secret_value() == "test-bot-token"
    assert settings.vk_ads_access_token.get_secret_value() == "vk-access"


def test_vk_agency_oauth_client_defaults_empty() -> None:
    # Пусто = агентский доступ не настроен (integrations/vk_oauth.py).
    settings = Settings(_env_file=None)
    assert settings.vk_ads_client_id.get_secret_value() == ""
    assert settings.vk_ads_client_secret.get_secret_value() == ""


def test_vk_agency_oauth_client_read_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VK_ADS_CLIENT_ID", "agency-client-id")
    monkeypatch.setenv("VK_ADS_CLIENT_SECRET", "agency-client-secret")
    settings = Settings(_env_file=None)
    assert settings.vk_ads_client_id.get_secret_value() == "agency-client-id"
    assert settings.vk_ads_client_secret.get_secret_value() == "agency-client-secret"


def test_operator_ids_parsed_from_csv(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPERATOR_TELEGRAM_IDS", "5389520473, 5481870843")
    settings = Settings(_env_file=None)
    assert settings.operator_telegram_ids == frozenset({5389520473, 5481870843})


def test_is_operator() -> None:
    settings = Settings(_env_file=None, operator_telegram_ids=frozenset({111, 222}))
    assert settings.is_operator(111) is True
    assert settings.is_operator(999) is False


def test_live_mode_flags_are_off_by_default() -> None:
    # Предохранители: без явного включения ни кампании, ни кабинеты не создаются боево.
    settings = Settings(_env_file=None)
    assert settings.vk_live_campaigns is False
    assert settings.vk_campaign_autostart is False
    assert settings.vk_agency_confirmed is False
    assert settings.integration_forced_channel == ""


def test_live_mode_flags_read_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VK_LIVE_CAMPAIGNS", "true")
    monkeypatch.setenv("VK_CAMPAIGN_AUTOSTART", "true")
    monkeypatch.setenv("INTEGRATION_FORCED_CHANNEL", "vk_api")
    settings = Settings(_env_file=None)
    assert settings.vk_live_campaigns is True
    assert settings.vk_campaign_autostart is True
    assert settings.integration_forced_channel == "vk_api"
    # Создание кабинетов остаётся отдельным запретом и не ослабляется этими флагами.
    assert settings.vk_agency_confirmed is False


def test_secret_not_in_repr() -> None:
    # SecretStr не должен раскрывать значение в repr/str (защита от утечки в логи).
    settings = Settings(_env_file=None, bot_token=SecretStr("super-secret"))
    assert "super-secret" not in repr(settings)
    assert "super-secret" not in str(settings.bot_token)
