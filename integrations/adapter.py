"""Контракт исходящего интеграционного слоя.

Ядро никогда не обращается к рекламным площадкам напрямую — только через
`PlatformAdapter`. Конкретные реализации (`VkApiAdapter`, `KotbotAdapter`)
добавляются в следующих фазах; здесь — только интерфейс (шов расширения).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from typing import TYPE_CHECKING, Protocol

from services.mapping import CampaignSpec

if TYPE_CHECKING:
    # Только для типов: `integrations.vk_api` уже импортирует этот модуль
    # (`VkApiAdapter(PlatformAdapter)`), обратный импорт на уровне рантайма
    # замкнул бы модули друг на друга. Под `TYPE_CHECKING` цикла нет — mypy
    # разрешает такие форвард-ссылки штатно.
    from integrations.vk_api import VkAgencyClient


class CampaignNotStoppedError(RuntimeError):
    """Кампания на площадке создана, но погасить её сразу не удалось.

    Несёт внешний id: без него кампания, которая тратит деньги, потерялась бы.
    """

    def __init__(self, campaign_id: str) -> None:
        super().__init__(f"campaign {campaign_id} was created but could not be stopped")
        self.campaign_id = campaign_id


class CampaignCreationUncertainError(RuntimeError):
    """Запрос на создание ушёл, но появилась ли кампания на площадке, неизвестно.

    `reference` — уникальная пометка в названии, по ней кампанию можно найти
    (`PlatformAdapter.find_campaign`).
    """

    def __init__(self, reference: str) -> None:
        super().__init__(f"campaign creation is uncertain, reference {reference}")
        self.reference = reference


class CampaignPartlyStartedError(RuntimeError):
    """Включение оборвалось на полпути: часть кампании могла остаться включённой."""


class PlatformAdapter(ABC):
    """Абстрактный адаптер рекламной площадки.

    Все методы асинхронны (сетевой I/O). Реализация выбирается через
    per-account `IntegrationConfig` (канал по умолчанию + ручной переключатель)
    с health-check и фолбэком.
    """

    @abstractmethod
    async def create_cabinet(self, account_id: int, client_ref: str) -> str:
        """Создать рекламный кабинет; вернуть его внешний идентификатор."""
        raise NotImplementedError

    @abstractmethod
    async def create_campaign(self, cabinet_id: str, goal: str) -> str:
        """Создать кампанию под выбранную цель; вернуть её идентификатор."""
        raise NotImplementedError

    @abstractmethod
    async def upload_creative(self, campaign_id: str, creative_ref: str) -> str:
        """Загрузить креатив в кампанию; вернуть идентификатор креатива."""
        raise NotImplementedError

    @abstractmethod
    async def launch(self, campaign_id: str) -> None:
        """Запустить кампанию (перевести в активное состояние)."""
        raise NotImplementedError

    @abstractmethod
    async def get_stats(self, campaign_id: str) -> dict[str, float]:
        """Вернуть срез метрик кампании (показы, расход, результат, CPL/CPC, CTR)."""
        raise NotImplementedError

    @abstractmethod
    async def health_check(self) -> bool:
        """Проверить доступность канала. Используется роутером для выбора и фолбэка."""
        raise NotImplementedError

    # Ниже — необязательные операции: базовая реализация нужна, чтобы заглушка и
    # скелет kotbot оставались рабочими, а боевой адаптер их переопределял.

    async def get_status(self, campaign_id: str) -> str:
        """Статус кампании на площадке. По умолчанию площадка его не сообщает."""
        return "unknown"

    async def stop(self, campaign_id: str) -> None:
        """Остановить кампанию. По умолчанию не поддерживается каналом."""
        raise NotImplementedError("stop is not supported by this adapter")

    async def find_campaign(self, reference: str) -> str | None:
        """Id кампании по пометке в названии (`CampaignCreationUncertainError`).

        `None` — площадка ответила, что такой кампании нет.
        """
        raise NotImplementedError("find_campaign is not supported by this adapter")

    async def delete_campaign(self, campaign_id: str) -> None:
        """Удалить кампанию на площадке. По умолчанию не поддерживается каналом.

        Разовая операция обслуживания (`services.campaign_cleanup`), а не часть
        обычного жизненного цикла запуска — поэтому нет дефолтной реализации через
        `stop()`: остановленная кампания не то же самое, что удалённая, и площадки
        могут не поддерживать удаление вовсе.
        """
        raise NotImplementedError("delete_campaign is not supported by this adapter")

    async def create_campaign_from_spec(
        self,
        cabinet_id: str,
        spec: CampaignSpec,
        *,
        creative_ref: str | None = None,
        title: str | None = None,
        body: str | None = None,
        budget_limit_day: float | None = None,
        activate: bool = False,
    ) -> str:
        """Создать кампанию целиком по спеке; вернуть её идентификатор.

        Единственная операция запуска, которую знает ядро: как площадка разложит
        спеку по своим уровням (у VK — ad_plan → campaigns → banners одним
        запросом) — её дело (CLAUDE.md §1.3). Дефолт повторяет прежнее поведение:
        одна кампания по цели из спеки плюс, при наличии, загрузка креатива.
        """
        campaign_id = await self.create_campaign(cabinet_id, spec.objective)
        if creative_ref:
            await self.upload_creative(campaign_id, creative_ref)
        return campaign_id


class AgencyCabinetAdapter(Protocol):
    """Узкий протокол агентских операций поверх VK Ads API (задачи B2/B3, план
    2026-08-25-agency-cabinets.md).

    Сознательно НЕ метод `PlatformAdapter`: общий контракт кампаний не должен
    знать про агентских клиентов — иначе пришлось бы заглушать эти операции в
    `StubAdapter`/`KotbotAdapter` без всякой пользы, а смена типа возврата у
    существующего `PlatformAdapter.create_cabinet` (он отдаёт голый `str`, а
    заведению клиента агентства нужна вся структура `VkAgencyClient` — id,
    username, баланс, статус) сломала бы подстановку типов и строгий mypy.

    Структурный протокол (`Protocol`), а не абстрактный базовый класс:
    `VkApiAdapter.create_agency_client` (integrations/vk_api.py) удовлетворяет
    ему просто по форме метода, без наследования и без правок самого адаптера.
    `services.agency_cabinets` зависит от этой формы, а не от конкретного
    класса — сегодня её реализует только VK-адаптер, но место для другой
    площадки (kotbot) остаётся.
    """

    async def create_agency_client(
        self,
        *,
        client_name: str,
        client_info: str | None = None,
        additional_emails: Sequence[str] | None = None,
        user_id: str | None = None,
        username: str | None = None,
    ) -> VkAgencyClient:
        """Завести нового клиента агентства (см. `VkApiAdapter.create_agency_client`
        для полного контракта параметров и исключений)."""
        ...
