"""Сшивка «бриф + креатив → запуск рекламной кампании» (spec 2026-07-17 §8).

Триггер — загрузка креатива. Разбираем бриф (`parse_brief`), строим `CampaignSpec`
(`build_campaign_spec`), выбираем канал через `ChannelRouter` (health-check +
фолбэк), переиспользуем или заводим `Cabinet`, создаём кампанию через
`PlatformAdapter.create_campaign_from_spec` и персистим `Creative`/`Campaign`.

Предохранители (CLAUDE.md §1.4):
- `vk_live_campaigns` — боевое создание кампании через VK API; снят → `StubAdapter`;
- `vk_campaign_autostart` — автозапуск созданной кампании; снят → статус `prepared`;
- `vk_agency_confirmed` — боевое создание КАБИНЕТОВ VK. Сейчас кампании идут только
  в уже заведённый кабинет оператора, поэтому кабинеты на площадке не создаются вовсе.
Кампания на заглушке сохраняется со статусом `prepared` — боевых мутаций нет.

Отказ боевого канала посреди запуска (сервис kotbot ещё без живых флоу — 501,
`reauth_required`, сеть) не имитируем успехом: кампания переигрывается на заглушке,
оператор получает «подготовлена, но не запущена» + уведомление.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import Literal
from urllib.parse import urlsplit

import httpx
from config.settings import Settings, get_settings
from db.community_tokens import find_decrypted_token
from db.models import AdAccount, Brief, Campaign, Creative
from db.repositories import (
    create_cabinet_row,
    find_active_ad_account_by_external_id,
    find_cabinet,
    get_ad_account,
    get_brief,
    get_cabinet,
    get_campaign,
    list_campaigns_for_brief,
    lock_ad_account,
    lock_brief_for_launch,
    save_brief_object_resolution,
)
from integrations.adapter import CampaignPartlyStartedError, PlatformAdapter
from integrations.channels import Channel, ChannelConfig, ChannelRouter, NoHealthyChannelError
from integrations.kotbot_http import KotbotAdapter
from integrations.stub import StubAdapter
from integrations.vk_api import VkApiAdapter
from integrations.vk_community import VkCommunityUnreachable, fetch_callback_servers
from integrations.vk_object import ResolvedVkObject, resolve_vk_object
from integrations.vk_surfaces import surface_for
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from services import campaign_status
from services.ad_accounts import (
    HEALTH_HEALTHY,
    HEALTH_UNAUTHORIZED,
    AccountNotFoundError,
    AdAccountView,
    AmbiguousAdAccountError,
    TokenUnavailableError,
    check_health,
    get_account,
    list_accounts_for_client,
    mark_unauthorized,
    resolve_default_account,
    resolve_token,
)
from services.brief_parser import (
    BriefVariant,
    Goal,
    ParsedBrief,
    TargetType,
    parse_brief,
    parse_budget,
    parse_term,
)
from services.brief_view import field_value, get_brief_card, tax_id
from services.goals import launch_goal_title
from services.launch import (
    UNCERTAIN_PREFIX,
    LaunchResult,
    balance_below_daily_budget,
    daily_budget_rub,
    daily_budget_rub_from_amount,
    run_campaign,
)
from services.mapping import (
    CampaignSpec,
    UnsupportedBriefGoalError,
    build_campaign_spec,
    campaign_dates,
)
from services.notifier import NotifyButton, notify_operator
from services.secret_box import NotConfiguredError
from services.senler import detect_senler
from services.stats import fetch_campaign_stats, store_snapshot

logger = logging.getLogger(__name__)

# Канал заглушки в `Cabinet.channel` (набор: kotbot | vk_api | stub).
STUB_CHANNEL = "stub"

# Сколько ждать, прежде чем верить VK, что неподтверждённой кампании у него нет.
_UNCERTAIN_SETTLES_IN = timedelta(minutes=10)

# Ключ в `Campaign.spec_json`: просили ли сразу включить показы.
_AUTOSTART_KEY = "autostart"

# Статусы площадки, которые считаем модерацией (VK отдаёт `moderation`/`pending`).
# Публичная константа: тем же признаком пользуется синк статистики (`services/stats_sync`).
MODERATION_MARKERS = ("moder", "pending")

# Статусы кампании, при которых повторный запуск по тому же брифу считается
# опасным дублем (spec 2026-09-19-block1-remaining-gaps §F): кампания ещё не
# завершена, деньги клиента либо уже тратятся, либо вот-вот начнут. `stopped` и
# `failed` сюда не попадают намеренно — остановленную или неудавшуюся кампанию
# запускать заново нужно без лишних подтверждений.
ACTIVE_CAMPAIGN_STATUSES = ("prepared", "launched", "moderation")


# Цели рекламы, принимаемые этим валидатором запуска. «Сообщения» прошли боевой
# зонд 2026-08-23 (integrations.vk_surfaces.VK_MESSAGES.verified=True) и в боте/вебе
# выбираются как обычная цель. «Заявка через Senler» технически работает тем же
# пакетом VK, что и «Сообщения» (integrations.vk_surfaces.VK_SENLER), и собственный
# боевой прогон под именем Senler тоже проведён 2026-08-24 (Surface.verified=True) —
# в каталоге площадок подписки она теперь показывается как доступная
# (services.goals.subscription_targets().available), и оператор явно выбирает её
# при запуске (bot.handlers.creative.GOALS) так же, как остальные цели.
SUBSCRIBERS_GOAL = "subscribers"
LEAD_FORM_GOAL = "lead_form"
MESSAGES_GOAL = "messages"
SENLER_GOAL = "senler"
SUPPORTED_GOALS = (SUBSCRIBERS_GOAL, LEAD_FORM_GOAL, MESSAGES_GOAL, SENLER_GOAL)

# Числовой адрес сообщества внутри ссылки (`club228817082`, `public228817082`,
# реже `event…`/`id…`) — используется ТОЛЬКО проверкой подключения Senler
# (`_community_reference`), не связан с `integrations.vk_api._COMMUNITY_RE`.
_COMMUNITY_SLUG_RE = re.compile(r"^(?:club|public|event|id)(\d+)$")

# Резолвер числового id объекта — инжектируемый параметр `launch_from_creative`
# (spec §D): тесты подменяют его без сети, а по умолчанию используется
# `integrations.vk_object.resolve_vk_object`.
ObjectResolver = Callable[[str], Awaitable[ResolvedVkObject | None]]

# Площадки, для которых числовой адрес однозначно решает «сообщество или личная
# страница» (та же пара, что `integrations.vk_api._URL_DECIDABLE`) — только для
# них имеет смысл звать резолвер. Остальные площадки (рассылка, каналы, ОК) из
# адреса не выводятся вовсе, поэтому там решает исключительно бриф.
_OBJECT_RESOLVABLE_TARGET_TYPES = frozenset({TargetType.COMMUNITY, TargetType.PERSONAL_PAGE})


class BriefNotFoundError(Exception):
    """Брифа нет у тенанта — нельзя запустить кампанию."""


class UnsupportedGoalError(Exception):
    """Цель ещё не реализована — кампанию с ней не запускаем."""


class SenlerNotConnectedError(Exception):
    """К сообществу привязан токен, но чат-бот Senler к нему не подключён.

    Кампания в этом случае НЕ создаётся: заявки уходили бы в пустоту, а
    оператор увидел бы «запущено» и узнал правду только от клиента.
    """

    def __init__(self, community_id: str) -> None:
        super().__init__(community_id)
        self.community_id = community_id


class AdAccountClientMismatchError(Exception):
    """Кабинет закреплён за другим клиентом — этому брифу он недоступен.

    Жёсткий отказ (spec 2026-08-25-cabinet-client-binding-design §1.2): деньги
    списались бы с чужого бюджета, а реклама ушла бы от чужого имени. Общий
    кабинет (`ad_account.client_id is None`) сюда не попадает — он подходит
    любому брифу (обратная совместимость).
    """

    def __init__(
        self, ad_account_id: int, ad_account_client_id: int, brief_client_id: int | None
    ) -> None:
        super().__init__(
            f"ad account {ad_account_id} is bound to client {ad_account_client_id}, "
            f"brief belongs to client {brief_client_id!r}"
        )
        self.ad_account_id = ad_account_id
        self.ad_account_client_id = ad_account_client_id
        self.brief_client_id = brief_client_id


class AdvertiserMismatchError(Exception):
    """ИНН конечного рекламодателя кабинета и брифа различаются.

    Жёсткий отказ (spec §1.3): именно это просил не допускать заказчик —
    «конечный рекламодатель должен соответствовать брифу». Срабатывает только
    когда ИНН известен с обеих сторон; отсутствие ИНН — не признак ошибки.
    """

    def __init__(self, ad_account_id: int, ad_account_inn: str, brief_tax_id: str) -> None:
        super().__init__(
            f"ad account {ad_account_id} advertiser INN {ad_account_inn!r} "
            f"!= brief tax_id {brief_tax_id!r}"
        )
        self.ad_account_id = ad_account_id
        self.ad_account_inn = ad_account_inn
        self.brief_tax_id = brief_tax_id


class CampaignAlreadyExistsError(Exception):
    """По этому брифу уже есть кампания в незавершённом статусе на боевом канале
    (spec 2026-09-19-block1-remaining-gaps §F).

    Защита от двойной траты бюджета клиента: без неё второй запуск по тому же
    брифу (из другой вкладки, из бота параллельно с вебом или прямым вызовом API)
    молча создавал бы вторую кампанию — раньше это перехватывал только веб-мастер
    (commit 2969d33), а бот и прямой API оставались беззащитны. Кампании
    заглушки-фолбэка (`_is_stub_campaign`) не считаются: иначе после честного
    отказа боевого канала повторить запуск было бы вообще нельзя. Снимается
    явным `allow_relaunch=True` — оператор мог решить запустить вторую кампанию
    осознанно (веб уже даёт для этого отдельное подтверждённое действие).
    """

    def __init__(self, campaign_id: int, status: str) -> None:
        super().__init__(f"active campaign {campaign_id} already exists with status {status!r}")
        self.campaign_id = campaign_id
        self.status = status


class TermNotSetError(Exception):
    """Срок рекламы в брифе не распознан («нужна консультация», свободный текст).

    От срока зависят дневной лимит и дата окончания, а угадывать их за клиента
    нельзя: запуск ждёт, пока оператор впишет срок в бриф.
    """


class BudgetBelowMinimumError(Exception):
    """Дневной бюджет брифа ниже минимума, который принимает площадка
    (spec 2026-09-19-block1-remaining-gaps §C, боевая проверка 2026-07-27).

    VK отклоняет `budget_limit_day` ниже порога целиком: 100 ₽/день у всех
    площадок ВК/ОК/MAX, 10 000 ₽/день у Дзена
    (`integrations.vk_surfaces.Surface.min_daily_budget_rub`). Молча отправлять
    заниженный бюджет площадке смысла нет — кампания там всё равно не создастся,
    поэтому отказ случается в ядре, до обращения к площадке. Бюджет «обсудить»
    (`daily_budget_rub` вернул `None`) не блокирует — сравнивать не с чем.
    """

    def __init__(self, minimum: int, actual: float, surface_title: str) -> None:
        super().__init__(
            f"daily budget {actual} below minimum {minimum} for surface {surface_title!r}"
        )
        self.minimum = minimum
        self.actual = actual
        self.surface_title = surface_title


class CampaignAccessError(Exception):
    """Доступа к кабинету этой кампании нет. Текст исключения готов для оператора."""


class CampaignStopError(Exception):
    """Площадка не смогла остановить кампанию. Текст готов для оператора."""


class CampaignStartError(Exception):
    """Показы не включены. `message` готов для оператора, `code` для канала.

    Коды отказа до обращения к площадке: `stub_campaign`, `already_running`,
    `status_not_allowed`, `live_disabled`, `ad_account_unavailable`. От площадки:
    `platform_error` (статус не изменился), `start_uncertain` (показы могли начаться,
    остановить не удалось, статус `launched`).
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class LaunchOutcome:
    """Итог подготовки/запуска кампании для оператора."""

    campaign_status: str  # prepared | launched | moderation
    campaign_id: int
    message: str
    # `False`: осталась только запись у нас, в VK кампании нет и включать нечего.
    in_vk: bool = True


_PREPARED_MSG = (
    "📝 Кампания подготовлена по анкете, в VK ничего не создано.\n"
    "Причина: создание рекламы в VK пока выключено. Включает разработчик."
)
_LAUNCHED_MSG = "🚀 Кампания запущена в VK и добавлена в отслеживание."
_CREATED_NOT_STARTED_MSG = (
    "✅ Кампания создана в VK остановленной и пока НЕ запущена, деньги не тратятся.\n"
    "Проверьте её и включите показы."
)
_START_FAILED_MSG = (
    "⚠️ Кампания создана в VK, но включить показы не удалось. Она остановлена, "
    "деньги не тратятся.\nПопробуйте включить показы ещё раз."
)

# Причины, по которым кампания осталась только подготовленной.
_KEYS_REJECTED = (
    "VK отклонил ключи рекламного кабинета, продлить доступ не удалось. "
    "Обновите ключи кабинета и повторите запуск."
)
_VK_UNREACHABLE = "VK не ответил на проверку связи. Повторите запуск позже."
_KOTBOT_FAILED = "сервис kotbot не выполнил запуск."
_SENLER_UNVERIFIED_NOTE = (
    "⚠️ Подключение Senler к сообществу проверить не удалось — сверьте вручную, "
    "что чат-бот отвечает на сообщения."
)


def _build_adapters(settings: Settings, vk_token: SecretStr) -> dict[Channel, PlatformAdapter]:
    """Адаптеры каналов по конфигу. VK-канал без разрешения — заглушка (фолбэк).

    `vk_token` — токен рекламного кабинета (выбранного оператором или кабинета
    по умолчанию). Обязателен: токен из окружения (`VK_ADS_ACCESS_TOKEN`) для
    боевых вызовов больше не используется — только для посева (`seed_from_env`).

    Предохранитель `vk_live_campaigns` проверяется ЗДЕСЬ, до и независимо от
    выбора кабинета: живой кабинет с валидным токеном сам по себе ничего не
    разрешает (CLAUDE.md §1.4).
    """
    adapters: dict[Channel, PlatformAdapter] = {}
    if vk_token.get_secret_value() and settings.vk_live_campaigns:
        adapters[Channel.VK_API] = VkApiAdapter(vk_token)
    else:
        adapters[Channel.VK_API] = StubAdapter()
    if settings.kotbot_base_url:
        adapters[Channel.KOTBOT] = KotbotAdapter(settings.kotbot_base_url)
    return adapters


def _channel_config(settings: Settings) -> ChannelConfig:
    """Канал по умолчанию (VK API) + ручной переключатель (`integration_forced_channel`)."""
    forced: Channel | None = None
    raw = settings.integration_forced_channel.strip()
    if raw:
        try:
            forced = Channel(raw)
        except ValueError:
            logger.warning("Unknown INTEGRATION_FORCED_CHANNEL %r ignored", raw)
    return ChannelConfig(forced=forced)


def _build_router(settings: Settings, vk_token: SecretStr) -> ChannelRouter:
    """Роутер каналов: адаптеры + конфиг выбора (health-check и фолбэк внутри).

    kotbot участвует, только если выбран явно: сам по себе его адрес в настройках
    запуск туда не уводит, даже когда VK не отвечает (spec 2027-01-02 §10).
    """
    adapters = _build_adapters(settings, vk_token)
    config = _channel_config(settings)
    if config.forced is not Channel.KOTBOT:
        adapters.pop(Channel.KOTBOT, None)
    return ChannelRouter(adapters, config)


def _live_channel_expected(settings: Settings, vk_token: SecretStr) -> bool:
    """Ждали ли мы боевого канала (есть ли что «терять» при фолбэке на заглушку)."""
    token = vk_token.get_secret_value()
    kotbot = bool(settings.kotbot_base_url) and _channel_config(settings).forced is Channel.KOTBOT
    return kotbot or bool(token and settings.vk_live_campaigns)


def _channel_name(channel: Channel, adapter: PlatformAdapter) -> str:
    """Имя канала для `Cabinet.channel`: заглушка пишется как `stub`, не как VK."""
    return STUB_CHANNEL if isinstance(adapter, StubAdapter) else channel.value


async def _select_channel(
    settings: Settings, router: ChannelRouter | None, vk_token: SecretStr
) -> tuple[Channel, PlatformAdapter, bool]:
    """Выбрать канал. Третий элемент — был ли фолбэк на заглушку с боевого канала."""
    try:
        channel, adapter = await (router or _build_router(settings, vk_token)).select()
    except NoHealthyChannelError:
        logger.warning("No healthy integration channel; falling back to stub")
        return Channel.VK_API, StubAdapter(), True
    fallback = isinstance(adapter, StubAdapter) and _live_channel_expected(settings, vk_token)
    return channel, adapter, fallback


def _validate_goal(goal: str | None) -> None:
    """Отклонить цель, логики запуска для которой ещё нет.

    Молча подменять цель нельзя: оператор увидел бы «запущено» и получил не ту
    кампанию, за которую платит клиент.
    """
    if goal is not None and goal not in SUPPORTED_GOALS:
        raise UnsupportedGoalError(goal)


def _digits_only(value: str) -> str:
    """ИНН без пробелов и прочих разделителей — оператор мог ввести его как удобно."""
    return re.sub(r"\D+", "", value)


def ad_account_client_mismatch(ad_account: AdAccountView, brief_client_id: int | None) -> bool:
    """Кабинет закреплён за ДРУГИМ клиентом, чем бриф — деньги спишутся не с того
    счёта (spec 2026-08-25 §1.2). Общий кабинет (`client_id is None`) подходит
    любому брифу — не признак ошибки.

    Читающая версия первого правила `_check_ad_account_matches_brief` ниже (не
    бросает исключение) — нужна карточке предпросмотра запуска (`launch_preview`),
    которая показывает оператору то же условие, что реальный запуск отклонит
    `AdAccountClientMismatchError`, но без побочных эффектов.
    """
    return ad_account.client_id is not None and ad_account.client_id != brief_client_id


def _check_ad_account_matches_brief(
    ad_account: AdAccountView, brief_client_id: int | None, brief_tax_id: str | None
) -> None:
    """Сверить выбранный кабинет с брифом (spec 2026-08-25 §1.2-1.3). Два жёстких правила:

    1. у кабинета указан клиент, и он не совпадает с клиентом брифа — отказ
       (`AdAccountClientMismatchError`), в том числе если у брифа клиента нет вовсе;
    2. у кабинета и у брифа известен ИНН конечного рекламодателя, и они различаются
       по цифрам — отказ (`AdvertiserMismatchError`).

    Отсутствие данных — не повод отказывать: общий кабинет (`client_id is None`)
    подходит любому брифу, а ИНН неизвестен хотя бы с одной стороны у большинства
    брифов физлиц. Молчаливое сравнение по имени рекламодателя НЕ делаем — там
    опечатки и сокращения, ложный отказ гарантирован.
    """
    if ad_account_client_mismatch(ad_account, brief_client_id):
        # `ad_account_client_mismatch` истинно только когда `client_id` не пуст —
        # но mypy об этом не знает через границу вызова функции, отсюда `assert`.
        assert ad_account.client_id is not None
        raise AdAccountClientMismatchError(ad_account.id, ad_account.client_id, brief_client_id)

    account_inn = ad_account.advertiser_inn
    if not account_inn or not brief_tax_id:
        return
    account_digits = _digits_only(account_inn)
    brief_digits = _digits_only(brief_tax_id)
    if account_digits and brief_digits and account_digits != brief_digits:
        raise AdvertiserMismatchError(ad_account.id, account_inn, brief_tax_id)


def _is_stub_campaign(campaign: Campaign) -> bool:
    """Кампания создана на заглушке (`StubAdapter`), а не на боевом канале.

    Признак — внешний id: `StubAdapter.create_campaign` (`integrations/stub.py`)
    всегда отдаёт `f"stub-campaign-{cabinet_id}"`, и дефолтная реализация
    `PlatformAdapter.create_campaign_from_spec` (`integrations/adapter.py`), которой
    заглушка пользуется, этот формат не меняет. Строится именно на этом, а не на
    `Cabinet.channel == "stub"`: кабинет для брифов без клиента вообще не
    персистится (`_resolve_cabinet` ниже, `client_id is None` — редкий, но
    возможный край), и тогда `cabinet_id` был бы `None` независимо от того, боевой
    канал был или заглушка — признак по кабинету в этом крае молчал бы неверно.
    """
    return campaign.external_id is not None and campaign.external_id.startswith("stub-campaign-")


def uncertain_reference(campaign: Campaign) -> str | None:
    """Пометка в названии, если неизвестно, есть ли кампания в VK; иначе `None`."""
    external_id = campaign.external_id or ""
    if not external_id.startswith(UNCERTAIN_PREFIX):
        return None
    return external_id.removeprefix(UNCERTAIN_PREFIX)


def meant_to_start(campaign: Campaign) -> bool:
    """Создавалась ли кампания сразу с показами. Не записано — считаем, что нет."""
    return bool((campaign.spec_json or {}).get(_AUTOSTART_KEY))


def created_at(campaign: Campaign) -> datetime:
    """Время создания с часовым поясом: SQLite его теряет."""
    moment = campaign.created_at
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


async def _check_no_active_campaign(
    session: AsyncSession, account_id: int, brief_id: int, *, allow_relaunch: bool
) -> None:
    """Отказать повторному запуску по брифу, если по нему уже есть незавершённая
    кампания на боевом канале (spec §F). `allow_relaunch=True` — оператор явно
    подтвердил повторный запуск (веб уже это умеет, commit 2969d33; бот и прямой
    API теперь спрашивают то же самое, см. `CampaignAlreadyExistsError`) — тогда
    проверка снимается совсем.

    Смотрим ВСЕ кампании брифа (`list_campaigns_for_brief`), не только последнюю:
    честный фолбэк на заглушку (`launch_from_creative` ниже) оставляет по строке
    на каждый запуск, и предыдущая попытка вполне может быть заглушкой, а более
    ранняя — настоящей незавершённой кампанией.
    """
    if allow_relaunch:
        return
    campaigns = await list_campaigns_for_brief(session, account_id, brief_id)
    for campaign in campaigns:
        if campaign.status in ACTIVE_CAMPAIGN_STATUSES and not _is_stub_campaign(campaign):
            raise CampaignAlreadyExistsError(campaign.id, campaign.status)


async def _resolve_brief_object(
    brief: Brief, parsed: ParsedBrief, resolve_object: ObjectResolver
) -> tuple[ParsedBrief, ResolvedVkObject | None]:
    """Подставить числовой адрес объекта вместо короткого, если он уже сохранён
    в брифе или его удаётся узнать у ВК прямо сейчас (spec §D).

    Резолвим только площадку из пары «сообщество/личная страница» — короткий
    адрес других площадок (рассылка, каналы, ОК) её не выражает вовсе, там
    решает только бриф. Уже сохранённый в брифе результат НЕ резолвим повторно
    (решение Вячеслава) — читаем колонки `Brief.object_numeric_id`/
    `object_resolved_kind`, заполненные предыдущим успешным запуском. Неудача
    резолва (сеть, таймаут, нет маркера) не кэшируется и не меняет `parsed` —
    запуск идёт со старой подсказкой брифа, как раньше.

    Второе значение — что сохранить в брифе (`None` — нечего). Сохраняет вызывающий,
    уже под `lock_brief_for_launch`: запись здесь заняла бы бриф раньше клиента, и
    запуск с объединением клиентов ждали бы друг друга.
    """
    if brief.object_numeric_id is not None and brief.object_resolved_kind is not None:
        cached = ResolvedVkObject(
            numeric_id=brief.object_numeric_id,
            kind=brief.object_resolved_kind,  # type: ignore[arg-type]
        )
        return replace(parsed, object_url=cached.canonical_url), None

    if parsed.target_type not in _OBJECT_RESOLVABLE_TARGET_TYPES:
        return parsed, None

    resolved = await resolve_object(parsed.object_url)
    if resolved is None:
        return parsed, None
    return replace(parsed, object_url=resolved.canonical_url), resolved


def _check_daily_budget_meets_minimum(spec: CampaignSpec) -> None:
    """Отказать запуску, если дневной бюджет брифа ниже минимума площадки (spec §C).

    `daily_budget_rub(spec)` уже сводит бюджет брифа к дневному лимиту по сроку
    (та же формула, что показывает предупреждение по балансу) — `None` значит
    «обсудить» и сравнивать не с чем, тогда проверка молча пропускает запуск.
    Площадка берётся по `spec.object_kind` — тому же ключу, что раскладка брифа
    (`services.mapping.build_campaign_spec`) уже сохранила из распознанной
    площадки, поэтому второй раз её распознавать не нужно.
    """
    daily_budget = daily_budget_rub(spec)
    if daily_budget is None:
        return
    surface = surface_for(spec.object_kind)
    if daily_budget < surface.min_daily_budget_rub:
        raise BudgetBelowMinimumError(surface.min_daily_budget_rub, daily_budget, surface.title)


def _is_unauthorized(exc: BaseException) -> bool:
    """Отличить «VK отклонил токен» от прочих отказов канала.

    Смотрим на ответ httpx: 401/403 приходят из `raise_for_status()` адаптера.
    """
    response = getattr(exc, "response", None)
    status_code = getattr(response, "status_code", None)
    return status_code in (401, 403)


async def recheck_ad_account(
    session: AsyncSession, account_id: int, ad_account_id: int, settings: Settings
) -> AdAccountView | None:
    """Проверить доступ к кабинету и при необходимости продлить ключи.

    Отдельной транзакцией, как `ad_accounts._renew_early`: новый ключ не должен
    пропасть, если вызывающий откатится, а незакоммиченная правка строки здесь
    заблокировала бы следующее продление навсегда. Блокировка строки не даёт двум
    проверкам продлить ключи дважды. `None` — кабинета у тенанта нет.
    """
    async with AsyncSession(session.bind, expire_on_commit=False) as own:
        locked = await lock_ad_account(own, account_id, ad_account_id)
        if locked is None:
            return None
        view = await check_health(own, account_id, ad_account_id, settings=settings)
        await own.commit()
    row = await get_ad_account(session, account_id, ad_account_id)
    if row is not None:
        await session.refresh(row)
    return view


async def _restore_access(
    session: AsyncSession, account_id: int, ad_account_id: int, settings: Settings
) -> tuple[SecretStr | None, str]:
    """Рабочий токен после отказа VK либо `None` и причина словами для оператора."""
    checked = await recheck_ad_account(session, account_id, ad_account_id, settings)
    if checked is None or checked.health == HEALTH_UNAUTHORIZED:
        return None, _KEYS_REJECTED
    if checked.health != HEALTH_HEALTHY:
        return None, _VK_UNREACHABLE
    return await resolve_token(session, account_id, ad_account_id, settings=settings), ""


def _failure_reason(exc: BaseException, channel: Channel) -> str:
    """Настоящая причина отказа площадки словами, без технических подробностей."""
    if channel is Channel.KOTBOT:
        return _KOTBOT_FAILED
    if _is_unauthorized(exc):
        return _KEYS_REJECTED
    status_code = getattr(getattr(exc, "response", None), "status_code", None)
    if status_code is not None and status_code < 500:
        return f"VK не принял запрос (код {status_code})."
    if isinstance(exc, httpx.HTTPError):
        return "VK не ответил вовремя, кампания не создана. Повторите запуск позже."
    return "внутренняя ошибка, подробности в журнале сервера."


async def _resolve_ad_account(
    session: AsyncSession,
    account_id: int,
    ad_account_id: int | None,
    settings: Settings,
    client_id: int | None,
) -> tuple[AdAccountView, SecretStr]:
    """Выбранный кабинет и его токен.

    Отдельная функция, потому что оба значения нужны в разных местах запуска:
    токен уходит в адаптер, а сам кабинет — в `external_ref` и в `Campaign`.

    Оператор не выбрал кабинет (`ad_account_id is None`) — берём собственный кабинет
    клиента, затем общий (`_account_for_client`), затем кабинет по умолчанию
    (`resolve_default_account`): единственный активный. Кабинетов нет
    или их несколько — явная ошибка (`NoAdAccountError`/`AmbiguousAdAccountError`),
    а не угадывание и не токен из окружения: `VK_ADS_ACCESS_TOKEN` для запуска
    больше не используется (только для одноразового посева, `seed_from_env`).
    """
    if ad_account_id is None:
        own_or_shared = await _account_for_client(session, account_id, client_id, settings)
        if own_or_shared is None:
            return await resolve_default_account(session, account_id, settings=settings)
        token = await resolve_token(session, account_id, own_or_shared.id, settings=settings)
        return own_or_shared, token
    view = await get_account(session, account_id, ad_account_id)
    if view is None:
        raise AccountNotFoundError(str(ad_account_id))
    token = await resolve_token(session, account_id, ad_account_id, settings=settings)
    return view, token


async def _account_for_client(
    session: AsyncSession, account_id: int, client_id: int | None, settings: Settings
) -> AdAccountView | None:
    """Кабинет клиента, если оператор не выбрал: собственный раньше общего.

    `None` — клиенту не подходит ни один. Несколько равноценных — явная ошибка:
    чей бюджет тратить, решает оператор.
    """
    if client_id is None:
        return None
    views = await list_accounts_for_client(
        session, account_id, client_id, refresh_stale=False, settings=settings
    )
    candidates = [view for view in views if view.client_id == client_id] or views
    candidates = [view for view in candidates if view.is_usable] or candidates
    if len(candidates) > 1:
        raise AmbiguousAdAccountError(f"{len(candidates)} ad accounts suit client {client_id}")
    return candidates[0] if candidates else None


@dataclass(frozen=True, slots=True)
class LaunchPreview:
    """Карточка предпросмотра запуска без креатива — то же самое, что видит
    оператор бота на карточке подтверждения перед отправкой
    (`bot/handlers/creative.py::render_launch_confirmation`), полями, а не
    готовым текстом: рендер — дело канала (CLAUDE.md §1.3). Веб-мастеру запуска
    она нужна затем же, зачем боту: запуск должен идти только после явного
    подтверждения оператором, а не сразу по кнопке.
    """

    client_name: str | None
    client_tax_id: str | None
    object_url: str
    surface_title: str
    goal_title: str
    budget_text: str
    term_text: str
    ad_account_id: int
    ad_account_title: str
    ad_account_external_id: str
    ad_account_client_id: int | None
    ad_account_client_name: str | None
    ad_account_balance_rub: str | None
    daily_budget_rub: float | None
    balance_below_daily_budget: bool
    client_mismatch: bool
    # Последний день рекламы; `None` — срок не распознан, запуск будет отклонён.
    end_date: date | None
    # Минимальный дневной бюджет площадки и признак, что бюджет брифа ниже него
    # (spec 2026-09-19-block1-remaining-gaps §C) — карточка предупреждает заранее,
    # что реальный запуск (`_check_daily_budget_meets_minimum`) отклонит кампанию;
    # кнопку запуска это не прячет — оператор может сначала поднять бюджет в брифе.
    min_daily_budget_rub: int
    budget_below_minimum: bool


async def launch_preview(
    session: AsyncSession,
    account_id: int,
    brief_id: int,
    *,
    ad_account_id: int | None = None,
    goal: str | None = None,
    settings: Settings | None = None,
) -> LaunchPreview:
    """Сводка перед запуском без креатива — только чтение, кампанию не создаёт и
    не запускает; сам запуск остаётся отдельным явным вызовом
    (`launch_without_creative`/`launch_from_creative`).

    Кабинет выбирается тем же правилом, что и реальный запуск
    (`_resolve_ad_account` выше): явно оператором либо единственный активный
    (`resolve_default_account`) — те же ошибки выбора кабинета
    (`AccountNotFoundError`, `NoAdAccountError`, `AmbiguousAdAccountError`,
    `TokenUnavailableError`, `NotConfiguredError`) значат то же самое, что и при
    запуске: маппинг в HTTP — дело роутера.

    Данные клиента/объекта/площадки и сырой текст бюджета/срока берутся из
    `services.brief_view.get_brief_card` — той же карточки, что показывает бот
    (`services.brief_view.field_value`/`tax_id` — публичные версии приватных
    `_field_value`/`_tax_id` бота, см. их докстринги). Предупреждение о балансе —
    той же формулой, что и реальный запуск (`services.launch.
    balance_below_daily_budget`/`daily_budget_rub_from_amount`, перенесены туда
    именно затем, чтобы бот и веб считали одинаково); признак чужого кабинета —
    `ad_account_client_mismatch` выше, читающая версия того же правила, что
    жёстко проверяет `_check_ad_account_matches_brief` при реальном запуске.

    `goal` — цель, которую оператор явно выбрал на отдельном шаге мастера запуска
    (сценарий с креативом: «Подписчики»/«Сообщения»/«Заявки — лид-форма»/«Заявка
    через Senler», те же коды, что отдаёт `services.goals.launch_goals()`).
    Не передан — сводка показывает цель запуска без креатива
    (`card.launch_goal_title`, правило `services.goals.NO_CREATIVE_GOAL`), как и
    раньше. Передан — сводка показывает именно её (`services.goals.
    launch_goal_title`), а не всегда «Подписчики». Проверяется тем же
    `_validate_goal`, что и реальный запуск — неизвестный или ещё не
    реализованный код бросает `UnsupportedGoalError` вместо молчаливой подмены.

    Бросает `BriefNotFoundError`, если брифа нет у тенанта, `UnsupportedGoalError`,
    если передан нереализованный или неизвестный `goal`.
    """
    _validate_goal(goal)
    cfg = settings or get_settings()
    card = await get_brief_card(session, account_id, brief_id)
    if card is None:
        raise BriefNotFoundError(str(brief_id))

    ad_account, _token = await _resolve_ad_account(
        session, account_id, ad_account_id, cfg, card.client_id
    )

    budget_text = field_value(card, "Бюджет")
    amount, needs_discussion = parse_budget(budget_text)
    term_text = field_value(card, "Срок / период")
    term_days = parse_term(term_text)
    daily_budget = daily_budget_rub_from_amount(amount, needs_discussion, term_days)

    balance_warning = False
    if ad_account.balance_rub:
        try:
            balance = float(ad_account.balance_rub)
        except ValueError:
            balance = None
        if balance is not None:
            balance_warning = balance_below_daily_budget(
                balance, amount, needs_discussion, term_days
            )

    min_daily_budget = card.surface_min_daily_budget_rub
    budget_below_minimum = daily_budget is not None and daily_budget < min_daily_budget

    return LaunchPreview(
        client_name=card.client_name,
        client_tax_id=tax_id(card) or None,
        object_url=field_value(card, "Ссылка на страницу VK", "Ссылка на объект продвижения"),
        surface_title=card.surface_title,
        goal_title=launch_goal_title(goal) if goal is not None else card.launch_goal_title,
        budget_text=budget_text,
        term_text=term_text,
        ad_account_id=ad_account.id,
        ad_account_title=ad_account.title,
        ad_account_external_id=ad_account.external_id,
        ad_account_client_id=ad_account.client_id,
        ad_account_client_name=ad_account.client_name,
        ad_account_balance_rub=ad_account.balance_rub,
        daily_budget_rub=daily_budget,
        balance_below_daily_budget=balance_warning,
        client_mismatch=ad_account_client_mismatch(ad_account, card.client_id),
        end_date=campaign_dates(term_days)[1],
        min_daily_budget_rub=min_daily_budget,
        budget_below_minimum=budget_below_minimum,
    )


async def _resolve_cabinet(
    session: AsyncSession,
    account_id: int,
    client_id: int | None,
    spec: CampaignSpec,
    channel_name: str,
    ad_account: AdAccountView,
) -> tuple[str, int | None]:
    """Reuse-or-create кабинет ДО кампании: (внешний ref для площадки, id строки БД).

    Кабинет ищем по четвёрке (тенант, клиент, канал, объект рекламы).

    Внешний ref берём у рекламного кабинета оператора: именно его токеном мы ходим
    в VK, значит там кампания и окажется. Кабинет всегда выбран заранее
    (`_resolve_ad_account`) — явно оператором либо как единственный активный,
    поэтому заводить кабинет на площадке отсюда больше не требуется.
    """
    external_ref = ad_account.external_id
    if client_id is not None:
        existing = await find_cabinet(session, account_id, client_id, channel_name, spec.object_url)
        # Тот же объект, но другой рекламный кабинет: заводим новую строку, иначе
        # кампания числилась бы за чужим кабинетом.
        if existing is not None and existing.external_ref in (None, "", external_ref):
            return external_ref, existing.id

    if client_id is None:
        # Бриф без клиента (редкий случай): кабинет не персистим — FK не заполнить.
        return external_ref, None

    row = await create_cabinet_row(
        session,
        account_id,
        client_id,
        channel_name,
        spec.object_url,
        # Имя объекта рекламы бриф не даёт (только ссылку) — площадка допишет позже.
        external_ref=external_ref,
    )
    return external_ref, row.id


async def _refine_status(adapter: PlatformAdapter, external_id: str) -> str:
    """Уточнить статус у площадки: запущенная кампания часто уходит на модерацию."""
    try:
        platform_status = await adapter.get_status(external_id)
    except Exception:  # noqa: BLE001 — уточнение статуса не должно ронять запуск
        logger.exception("failed to read campaign status from platform")
        return "launched"
    lowered = platform_status.lower()
    if any(marker in lowered for marker in MODERATION_MARKERS):
        return "moderation"
    return "launched"


async def _prepare_on_platform(
    session: AsyncSession,
    account_id: int,
    client_id: int | None,
    spec: CampaignSpec,
    channel: Channel,
    adapter: PlatformAdapter,
    settings: Settings,
    *,
    creative_ref: str | None,
    title: str | None,
    body: str | None,
    ad_account: AdAccountView,
) -> tuple[int | None, LaunchResult, str]:
    """Кабинет и кампания на выбранном канале: (id кабинета, результат, статус).

    Всё общение с площадкой собрано здесь, чтобы отказ канала можно было поймать
    целиком и честно переиграть запуск на заглушке (см. `launch_from_creative`).
    """
    autostart = not isinstance(adapter, StubAdapter) and settings.vk_campaign_autostart
    cabinet_ref, cabinet_id = await _resolve_cabinet(
        session,
        account_id,
        client_id,
        spec,
        _channel_name(channel, adapter),
        ad_account,
    )
    result = await run_campaign(
        adapter,
        cabinet_ref,
        spec,
        creative_ref=creative_ref,
        title=title,
        body=body,
        budget_limit_day=daily_budget_rub(spec),
        autostart=autostart,
    )
    if result.issue == "creation_uncertain":
        status = campaign_status.LAUNCHED
    elif result.launched:
        status = await _refine_status(adapter, result.campaign_id)
    else:
        status = campaign_status.PREPARED
    return cabinet_id, result, status


def _community_reference(object_url: str) -> tuple[str | None, str]:
    """Разобрать ссылку на сообщество из брифа: (числовой id или `None`, короткий адрес).

    Последний сегмент пути, без учёта регистра. Клиенты почти всегда присылают
    короткий адрес (`https://vk.ru/djbeauty` -> `djbeauty`) — числового id там
    просто нет, и раньше проверка на этом молча сдавалась. Префиксы `club`/
    `public`/`event`/`id` перед числом отбрасываются, остаётся сам номер;
    остальное — короткий адрес как есть. Оба признака идут в
    `db.community_tokens.find_decrypted_token`: она сама решает, по какому
    совпало (домены `vk.com` и `vk.ru` — оба обычные http(s)-ссылки, второй
    парсинг для них не нужен).
    """
    raw = object_url.strip()
    if "//" not in raw:
        raw = f"https://{raw}"
    segments = [segment for segment in urlsplit(raw).path.split("/") if segment]
    if not segments:
        return None, ""
    slug = segments[-1].lower()
    match = _COMMUNITY_SLUG_RE.match(slug)
    numeric_id = match.group(1) if match else None
    return numeric_id, slug


async def _verify_senler(
    session: AsyncSession, account_id: int, spec: CampaignSpec, settings: Settings
) -> str | None:
    """Проверить подключение Senler ПЕРЕД запуском цели «Заявка через Senler».

    Три исхода:
    - Senler явно НЕ подключён (токен есть, VK это подтвердил) —
      `SenlerNotConnectedError`, кампания не создаётся;
    - подключён — `None`, запуск продолжается молча;
    - проверить нечем (сообщество из ссылки не сопоставилось ни с одним
      привязанным токеном — ни по числовому id, ни по короткому адресу, —
      либо сходить в VK не вышло, либо сам поиск токена споткнулся об аномалию
      БД) — возвращаем предупреждение, запуск всё равно продолжается: требовать
      токен с каждого клиента мы не будем, но и выдавать непроверенное за
      проверенное нельзя (CLAUDE.md §7). Проверка Senler — страховка, а не
      критический путь: её внутренний отказ не должен ронять запуск кампании
      (ревью 2026-08-24, дефект 1, пункт 3), поэтому ошибку поиска (в т.ч.
      любую неучтённую аномалию данных) ловим и деградируем так же честно, как
      уже обрабатывается недоступность VK ниже — но не молча: логируем, чтобы
      причина не потерялась.
    """
    numeric_id, slug = _community_reference(spec.object_url)
    try:
        match = await find_decrypted_token(
            session, account_id, community_id=numeric_id, screen_name=slug, settings=settings
        )
    except Exception:  # noqa: BLE001 — поиск токена не должен ронять запуск, это подстраховка
        logger.exception(
            "senler token lookup failed for community reference (%s, %s)", numeric_id, slug
        )
        return _SENLER_UNVERIFIED_NOTE
    if match is None:
        return _SENLER_UNVERIFIED_NOTE
    try:
        servers = await fetch_callback_servers(match.token, match.community_id)
    except VkCommunityUnreachable:
        logger.warning("senler check unreachable for community %s", match.community_id)
        return _SENLER_UNVERIFIED_NOTE
    if not detect_senler(servers).connected:
        raise SenlerNotConnectedError(match.community_id)
    return None


async def launch_from_creative(
    session: AsyncSession,
    account_id: int,
    brief_id: int,
    media_type: str,
    file_path: str | None,
    title: str | None,
    body: str | None,
    *,
    settings: Settings | None = None,
    router: ChannelRouter | None = None,
    ad_account_id: int | None = None,
    goal: str | None = None,
    allow_relaunch: bool = False,
    resolve_object: ObjectResolver = resolve_vk_object,
    material_id: int | None = None,
) -> LaunchOutcome:
    """Сохранить креатив, разложить бриф и создать кампанию. Коммит — на вызывающем.

    Порядок (spec §8): parse → spec → `Creative` → reuse-or-create `Cabinet`
    (персистим ДО кампании, чтобы ретрай после таймаута переиспользовал кабинет)
    → создание кампании через адаптер → `Campaign`.

    `ad_account_id` — рекламный кабинет, выбранный оператором: его токеном идёт
    обращение к VK, в нём же окажется кампания. Не передан → берём кабинет по
    умолчанию (единственный активный, `resolve_default_account`); токен из
    окружения для запуска больше не используется.

    `goal` — цель рекламы, которую явно выбрал оператор (кнопка в боте); неизвестное
    значение отклоняется, чтобы кампания не ушла с чужой целью. Отдельно от этого
    параметра цель может прийти из самого брифа (`ParsedBrief.goal`, площадка
    `target_type`) — сейчас раскладка (`services.mapping.build_campaign_spec`)
    поддерживает все четыре цели перечисления `Goal` (подписчики, лид-форма,
    сообщения, Senler); бриф с ещё не реализованной будущей целью по-прежнему
    отклоняется тем же `UnsupportedGoalError`, что и неизвестный параметр `goal`.

    `allow_relaunch` — оператор явно подтвердил повторный запуск по брифу, у
    которого уже есть незавершённая кампания на боевом канале (spec §F). Без
    него второй такой запуск отклоняется `CampaignAlreadyExistsError` —
    см. `_check_no_active_campaign`.

    `material_id` — материал клиента, из которого взят креатив: записывается в
    `Creative`, и клиент такой материал уже не удалит.

    `resolve_object` — резолвер числового id объекта по короткому адресу (spec
    §D), инжектируемый, чтобы тесты не ходили в сеть; по умолчанию
    `integrations.vk_object.resolve_vk_object`. Вызывается ДО `build_campaign_spec`
    для площадки «сообщество/личная страница» — см. `_resolve_brief_object`.
    Инвариант порядка: резолв объекта выполняется ДО `lock_brief_for_launch` —
    это сетевой HTTP-запрос (таймаут 5 с), и он не должен идти под блокировкой
    строки брифа (`FOR UPDATE`). `_check_no_active_campaign` — единственная
    проверка, которая обязана выполняться ПОСЛЕ захвата блокировки; резолв на неё
    не влияет и от неё не зависит.

    Бросает `BriefNotFoundError`, если брифа нет, `BriefValidationError`
    (из `parse_brief`), `UnsupportedGoalError` (неподдержанный параметр `goal`
    ИЛИ неподдержанная цель самого брифа), ошибки выбора кабинета
    (`AccountNotFoundError`, `TokenUnavailableError`, `NoAdAccountError`,
    `AmbiguousAdAccountError`), сверки кабинета с брифом (`AdAccountClientMismatchError`,
    `AdvertiserMismatchError`, spec 2026-08-25-cabinet-client-binding-design §1.2-1.3),
    `CampaignAlreadyExistsError` (повтор без `allow_relaunch`, spec §F),
    `TermNotSetError` (срок рекламы не распознан) и
    `BudgetBelowMinimumError` (дневной бюджет ниже минимума площадки, spec §C) —
    все они срабатывают ДО записи `Creative`/`Cabinet`/`Campaign` и до обращения
    к площадке (см. `_check_ad_account_matches_brief`, `_check_no_active_campaign`,
    `_check_daily_budget_meets_minimum`).
    """
    cfg = settings or get_settings()
    _validate_goal(goal)
    brief = await get_brief(session, account_id, brief_id)
    if brief is None:
        raise BriefNotFoundError(str(brief_id))

    # Кабинет разбираем до брифа: его пригодность от брифа не зависит, а оператор
    # должен узнать про мёртвый доступ сразу, а не после разбора полей.
    ad_account, vk_token = await _resolve_ad_account(
        session, account_id, ad_account_id, cfg, brief.client_id
    )

    # Разбор УЖЕ СОХРАНЁННОГО брифа, не приём нового — `require_tax_id=False`
    # явно: среди старых брифов физлиц есть такие, где ИНН не спрашивали
    # вовсе (обязательность введена позже, решение 2026-08-25), и требовать
    # его задним числом при запуске кампании нельзя. `parse_brief` по
    # умолчанию строгий (`require_tax_id=True`) — это единственное, видимое
    # глазами послабление для разбора исторических данных.
    parsed = parse_brief(brief.payload, BriefVariant(brief.variant), require_tax_id=False)

    # Сверка ДО любых побочных эффектов (Creative/Cabinet/кампания на площадке):
    # чужой кабинет или несовпавший ИНН обязаны прервать запуск начисто (spec §1.2-1.3).
    _check_ad_account_matches_brief(ad_account, brief.client_id, parsed.tax_id)

    # Числовой адрес объекта (spec §D) — ДО раскладки спеки (он способен сменить
    # площадку, а значит и пакет/цель кампании) и ДО блокировки строки брифа: резолв
    # ходит по сети в vk.com (HTTP GET, таймаут 5 с), и держать под ним строку
    # заблокированной (`FOR UPDATE`) значит блокировать конкурентный запуск по этому
    # брифу на всё время сетевого похода. Блокировка нужна только проверке активной
    # кампании и созданию новой — резолв на них не влияет.
    parsed, resolved = await _resolve_brief_object(brief, parsed, resolve_object)

    # Блокировка строки брифа (no-op на SQLite) держит проверку и создание кампании
    # в одной транзакции: два одновременных запуска по одному брифу не должны оба
    # проскочить проверку параллельно (spec §F, гонка двух запросов). `None` —
    # бриф удалили вместе с клиентом, пока шла подготовка.
    if await lock_brief_for_launch(session, account_id, brief_id) is None:
        raise BriefNotFoundError(str(brief_id))
    if resolved is not None:
        await save_brief_object_resolution(
            session, account_id, brief_id, resolved.numeric_id, resolved.kind, datetime.now(UTC)
        )
    await _check_no_active_campaign(session, account_id, brief_id, allow_relaunch=allow_relaunch)

    try:
        spec = build_campaign_spec(parsed)
    except UnsupportedBriefGoalError as exc:
        # Транслируем в тот же тип, что и неподдержанный параметр `goal` (`_validate_goal`
        # выше): роутерам и боту достаточно ловить один `UnsupportedGoalError`, чтобы
        # честно ответить 422 вместо утечки 500 в VK.
        raise UnsupportedGoalError(exc.goal.value) from exc

    if spec.term_days is None:
        raise TermNotSetError(parsed.budget.term)

    # Дневной бюджет ниже минимума площадки (spec §C) — тоже ДО любых побочных
    # эффектов: площадка такую кампанию не примет, значит запуск не имеет смысла.
    _check_daily_budget_meets_minimum(spec)

    senler_note: str | None = None
    if parsed.goal is Goal.SENLER:
        # Проверяем ДО любых побочных эффектов (Creative/Cabinet/кампания): явный
        # отказ (`SenlerNotConnectedError`) обязан прервать запуск начисто.
        senler_note = await _verify_senler(session, account_id, spec, cfg)

    # Продвижение готового поста обходится без креатива: объявлением служит сам пост,
    # и требовать от оператора картинку было бы выдумкой на пустом месте.
    if file_path is not None:
        session.add(
            Creative(
                account_id=account_id,
                brief_id=brief_id,
                media_type=media_type,
                file_path=file_path,
                title=title,
                body=body,
                material_id=material_id,
            )
        )

    channel, adapter, fallback = await _select_channel(cfg, router, vk_token)
    reason = _KOTBOT_FAILED
    used_token = vk_token
    if fallback and cfg.vk_live_campaigns:
        # Просроченный ключ валит уже проверку связи: до боевого вызова, который
        # вернул бы 401, дело не доходит. Продлеваем и пробуем ещё раз.
        fresh_token, reason = await _restore_access(session, account_id, ad_account.id, cfg)
        if fresh_token is not None:
            used_token = fresh_token
            channel, adapter, fallback = await _select_channel(cfg, router, fresh_token)
            reason = _VK_UNREACHABLE

    async def prepare(platform: PlatformAdapter) -> tuple[int | None, LaunchResult, str]:
        return await _prepare_on_platform(
            session,
            account_id,
            brief.client_id,
            spec,
            channel,
            platform,
            cfg,
            creative_ref=file_path,
            title=title,
            body=body,
            ad_account=ad_account,
        )

    async def prepare_renewing(
        platform: PlatformAdapter,
    ) -> tuple[int | None, LaunchResult, str]:
        nonlocal used_token
        try:
            return await prepare(platform)
        except Exception as exc:
            if channel is not Channel.VK_API or not _is_unauthorized(exc):
                raise
            # Ошибка до создания кампании (`run_campaign`), повтор её не удвоит.
            token, _ = await _restore_access(session, account_id, ad_account.id, cfg)
            if token is None:
                raise
            used_token = token
            return await prepare(_build_adapters(cfg, token)[Channel.VK_API])

    try:
        cabinet_id, result, status = await prepare_renewing(adapter)
    except Exception as exc:  # noqa: BLE001 — любой отказ канала → честный фолбэк, не 500
        if isinstance(adapter, StubAdapter):
            # Заглушка ничего не мутирует: её падение — баг, а не отказ канала.
            raise
        # Отозванный токен — не «канал моргнул»: помечаем кабинет мёртвым сразу,
        # чтобы оператор увидел причину в списке, а не гадал по фолбэку.
        if channel is Channel.VK_API and _is_unauthorized(exc):
            # Отдельной транзакцией: ниже запись кампании блокирует клиента, а держать при
            # этом кабинет нельзя, ввод ключей берёт их в обратном порядке.
            async with AsyncSession(session.bind, expire_on_commit=False) as own:
                await mark_unauthorized(
                    own,
                    account_id,
                    ad_account.id,
                    "VK отклонил токен при запуске",
                    used_token=used_token,
                )
                await own.commit()
        # Канал ответил отказом (нет флоу/переавторизация/сеть): успех не имитируем —
        # готовим кампанию на заглушке и честно говорим оператору, что запуска не было.
        logger.exception("Channel %s failed during launch; falling back to stub", channel.value)
        adapter = StubAdapter()
        fallback = True
        reason = _failure_reason(exc, channel)
        cabinet_id, result, status = await prepare(adapter)

    is_live = not isinstance(adapter, StubAdapter)
    campaign = Campaign(
        account_id=account_id,
        brief_id=brief_id,
        client_id=brief.client_id,
        cabinet_id=cabinet_id,
        ad_account_id=ad_account.id,
        status=campaign_status.PREPARED,
        objective=spec.objective,
        spec_json={**asdict(spec), _AUTOSTART_KEY: cfg.vk_campaign_autostart},
        external_id=result.campaign_id,
    )
    session.add(campaign)
    await session.flush()
    # С `issue` показы только возможны: о запуске клиенту не сообщаем.
    await campaign_status.transition(session, campaign, status, notify_client=not result.issue)

    message = _outcome_message(
        status,
        result,
        is_live=is_live,
        fallback_reason=reason if fallback else None,
        ad_account=ad_account,
    )
    if senler_note:
        message = f"{message}\n{senler_note}"
    if fallback or result.issue:
        # Честная обратная связь: успех не имитируем (CLAUDE.md §7).
        button = (
            NotifyButton("🚀 Открыть кампании", "campaign", campaign.id)
            if result.issue
            else NotifyButton("📄 Открыть анкету", "brief", brief_id)
        )
        await notify_operator(message, [button])
    return LaunchOutcome(
        campaign_status=status, campaign_id=campaign.id, message=message, in_vk=is_live
    )


def _outcome_message(
    status: str,
    result: LaunchResult,
    *,
    is_live: bool,
    fallback_reason: str | None,
    ad_account: AdAccountView,
) -> str:
    """Сообщение оператору по факту: запущено / создано без запуска / только подготовлено."""
    if fallback_reason is not None:
        return f"⚠️ Кампания подготовлена, но не запущена.\nПричина: {fallback_reason}"
    if result.issue == "creation_uncertain":
        return (
            "🚨 Кампания могла появиться в VK, но VK это не подтвердил: показы могут идти и "
            f"тратить деньги.\nОткройте рекламный кабинет «{ad_account.title}» "
            f"(№{ad_account.external_id}) и найдите кампанию с пометкой "
            f"{result.campaign_id.removeprefix(UNCERTAIN_PREFIX)} в названии. Если она есть, "
            "остановите её там или здесь. Не создавайте кампанию заново, пока не проверите."
        )
    if result.issue == "stop_failed":
        return (
            "🚨 Кампания создана в VK, но остановить её не удалось: показы могут идти и "
            "тратить деньги.\nОстановите её здесь или в рекламном кабинете VK. "
            f"Номер кампании в VK: {result.campaign_id}"
        )
    if result.issue == "start_failed":
        return _START_FAILED_MSG
    if status in ("launched", "moderation"):
        return _LAUNCHED_MSG
    if is_live:
        return _CREATED_NOT_STARTED_MSG
    return _PREPARED_MSG


def adapter_for_channel(
    settings: Settings, channel_name: str, vk_token: SecretStr
) -> PlatformAdapter:
    """Адаптер канала, которым кампания была создана (для остановки/статуса/статистики).

    `vk_token` обязателен — токен кабинета, к которому относится кампания
    (см. `campaign_access`). Неизвестное имя канала (в т.ч. `stub`) → заглушка:
    боевых мутаций не делаем.
    """
    adapters = _build_adapters(settings, vk_token)
    try:
        channel = Channel(channel_name)
    except ValueError:
        return StubAdapter()
    return adapters.get(channel, StubAdapter())


async def campaign_channel(session: AsyncSession, account_id: int, campaign: Campaign) -> str:
    """Имя канала кампании (по её кабинету).

    Без строки `cabinet` кампания всё равно может быть настоящей: считать её
    заглушкой значило бы «останавливать» её, не обращаясь к VK.
    """
    if _is_stub_campaign(campaign):
        return STUB_CHANNEL
    if campaign.cabinet_id is not None:
        cabinet = await get_cabinet(session, account_id, campaign.cabinet_id)
        if cabinet is not None:
            return cabinet.channel
    return Channel.VK_API.value


async def _campaign_ad_account(
    session: AsyncSession, account_id: int, campaign: Campaign
) -> AdAccount | None:
    """Рекламный кабинет, в котором заведена кампания (spec 2027-01-02, У10).

    Свой кабинет, а если он в архиве, активный с тем же VK-номером (подключили
    заново). У кампаний без `ad_account_id` номер берём из строки `cabinet`. Другой
    кабинет не подставляем никогда: это чужой доступ.
    """
    external_id: str | None = None
    if campaign.ad_account_id is not None:
        row = await get_ad_account(session, account_id, campaign.ad_account_id)
        if row is not None:
            if row.status == "active":
                return row
            external_id = row.external_id
    if external_id is None and campaign.cabinet_id is not None:
        cabinet = await get_cabinet(session, account_id, campaign.cabinet_id)
        external_id = cabinet.external_ref if cabinet is not None else None
    if not external_id:
        return None
    return await find_active_ad_account_by_external_id(session, account_id, external_id)


@dataclass(frozen=True, slots=True)
class CampaignAccess:
    """Чем обращаться к площадке по кампании. `ad_account_id` — только у VK."""

    adapter: PlatformAdapter
    ad_account_id: int | None = None


async def campaign_access(
    session: AsyncSession, account_id: int, campaign: Campaign, settings: Settings
) -> CampaignAccess:
    """Адаптер с доступом кабинета САМОЙ кампании (остановка, включение, статистика).

    Каналам `stub` и `kotbot` токен VK не нужен. Бросает `CampaignAccessError`.
    """
    channel_name = await campaign_channel(session, account_id, campaign)
    if channel_name != Channel.VK_API.value:
        return CampaignAccess(adapter_for_channel(settings, channel_name, SecretStr("")))
    if not settings.vk_live_campaigns:
        # Заглушка здесь «остановила» бы идущую кампанию и записала нули вместо метрик.
        raise CampaignAccessError("Управление рекламой в VK пока выключено. Включает разработчик.")
    row = await _campaign_ad_account(session, account_id, campaign)
    if row is None:
        raise CampaignAccessError(
            "Рекламный кабинет этой кампании удалён или отключён. Подключите его "
            "заново или управляйте кампанией в самом VK."
        )
    try:
        token = await resolve_token(session, account_id, row.id, settings=settings)
    except (AccountNotFoundError, TokenUnavailableError, NotConfiguredError) as exc:
        raise CampaignAccessError(
            "Ключи рекламного кабинета этой кампании недоступны. Обновите их."
        ) from exc
    return CampaignAccess(adapter_for_channel(settings, channel_name, token), row.id)


async def _on_platform(
    session: AsyncSession,
    account_id: int,
    access: CampaignAccess,
    settings: Settings,
    operation: Callable[[PlatformAdapter], Awaitable[None]],
) -> PlatformAdapter:
    """Выполнить действие, при отказе в доступе продлив ключи и повторив один раз.

    Возвращает адаптер, которым действие удалось.
    """
    try:
        await operation(access.adapter)
        return access.adapter
    except Exception as exc:
        if access.ad_account_id is None or not _is_unauthorized(exc):
            raise
        token, _ = await _restore_access(session, account_id, access.ad_account_id, settings)
        if token is None:
            raise
        adapter = adapter_for_channel(settings, Channel.VK_API.value, token)
        await operation(adapter)
        return adapter


async def _save_final_stats(
    session: AsyncSession, account_id: int, campaign: Campaign, adapter: PlatformAdapter
) -> None:
    """Последний срез метрик при остановке: дальше синк эту кампанию не спрашивает.

    Сбой остановку не отменяет. Пустой ответ не пишем: нули поверх накопленного
    итога испортили бы отчёт.
    """
    external_id = campaign.external_id or ""
    try:
        stats = await fetch_campaign_stats(adapter, external_id)
        if not any((stats.shows, stats.clicks, stats.spent, stats.results)):
            return
        async with session.begin_nested():
            await store_snapshot(session, account_id, external_id, stats)
    except Exception:  # noqa: BLE001 — кампания уже остановлена, срез вторичен
        logger.exception("final stats snapshot failed for campaign %s", campaign.id)


async def stop_campaign(
    session: AsyncSession,
    account_id: int,
    campaign_id: int,
    *,
    settings: Settings | None = None,
    adapter: PlatformAdapter | None = None,
) -> Campaign | None:
    """Остановить кампанию на площадке и перевести её в статус `stopped`.

    `None` — кампании нет либо она принадлежит чужому тенанту (скоуп §1.3).
    Коммит — на вызывающем. Ошибку площадки и отсутствие доступа к кабинету кампании
    поднимаем как `CampaignStopError` с текстом для оператора: имитировать успех
    нечем, кампания может продолжать тратить деньги.
    """
    cfg = settings or get_settings()
    campaign = await get_campaign(session, account_id, campaign_id)
    if campaign is None:
        return None
    # Блокировка строки: одновременные «включить» и «остановить» идут по очереди,
    # иначе статус мог бы разойтись с площадкой.
    await session.refresh(campaign, with_for_update=True)

    external_id = campaign.external_id
    final_stats_from: PlatformAdapter | None = None
    if external_id:
        try:
            access = (
                CampaignAccess(adapter)
                if adapter is not None
                else await campaign_access(session, account_id, campaign, cfg)
            )
        except CampaignAccessError as exc:
            raise CampaignStopError(str(exc)) from exc
        reference = uncertain_reference(campaign)

        async def halt(used: PlatformAdapter) -> None:
            target = external_id
            if reference is not None:
                found = await used.find_campaign(reference)
                if found is None:
                    return
                campaign.external_id = target = found
            await used.stop(target)

        try:
            platform = await _on_platform(session, account_id, access, cfg, halt)
        except Exception as exc:  # noqa: BLE001 — любая ошибка канала → понятный ответ
            logger.exception("failed to stop campaign %s", campaign.id)
            raise CampaignStopError(
                "Остановить кампанию не удалось, показы могут продолжаться. "
                "Повторите или остановите её в рекламном кабинете VK."
            ) from exc
        if uncertain_reference(campaign) is not None:
            # VK ответил, что такой кампании нет. Сразу после сбоя это ещё не точно.
            if datetime.now(UTC) - created_at(campaign) < _UNCERTAIN_SETTLES_IN:
                raise CampaignStopError(
                    "Кампании пока нет в VK, но она ещё может появиться. "
                    "Повторите через 10 минут или проверьте рекламный кабинет VK."
                )
        elif not _is_stub_campaign(campaign):
            final_stats_from = platform
    await campaign_status.transition(session, campaign, campaign_status.STOPPED)
    if final_stats_from is not None:
        # После статуса: номер найденной кампании и статус должны уйти одним UPDATE.
        await _save_final_stats(session, account_id, campaign, final_stats_from)
    return campaign


StopOutcome = Literal["stopped", "not_found_in_vk", "never_created"]


def stop_outcome(campaign: Campaign) -> tuple[StopOutcome, str]:
    """Чем на деле кончилась остановка уже остановленной кампании и текст оператору."""
    if uncertain_reference(campaign) is not None:
        return "not_found_in_vk", (
            f"⏹ Кампания №{campaign.id} закрыта: VK ответил, что такой кампании у него нет. "
            "Если она там появится в ближайшие дни, мы остановим её и сообщим."
        )
    if not campaign.external_id or _is_stub_campaign(campaign):
        return "never_created", (
            f"⏹ Кампания №{campaign.id} закрыта. В VK её не создавали, останавливать было нечего."
        )
    return "stopped", (
        f"⏹ Кампания №{campaign.id} остановлена в VK (номер {campaign.external_id}). "
        "Показы прекращены, деньги не тратятся."
    )


async def _start_blocker(
    session: AsyncSession, campaign: Campaign, settings: Settings
) -> CampaignStartError | None:
    """Почему показы нельзя включить прямо сейчас, без обращения к площадке."""
    reference = uncertain_reference(campaign)
    if reference is not None:
        return CampaignStartError(
            "creation_uncertain",
            "VK не подтвердил, что эта кампания создана. Проверьте в рекламном кабинете, "
            f"есть ли кампания с пометкой {reference} в названии.",
        )
    if campaign.status in campaign_status.RUNNING_STATUSES:
        return CampaignStartError("already_running", "Показы этой кампании уже включены.")
    if campaign.status not in (campaign_status.PREPARED, campaign_status.STOPPED):
        return CampaignStartError(
            "status_not_allowed", "Эту кампанию включить нельзя: создайте её заново."
        )
    channel = await campaign_channel(session, campaign.account_id, campaign)
    if not campaign.external_id or channel == STUB_CHANNEL:
        return CampaignStartError(
            "stub_campaign",
            "Кампания только подготовлена, в VK её нет. "
            + (
                "Создайте её заново из анкеты."
                if settings.vk_live_campaigns
                else "Создание рекламы в VK пока выключено. Включает разработчик."
            ),
        )
    last_day = _last_day(campaign)
    if last_day is not None and last_day < campaign_dates(None)[0]:
        return CampaignStartError(
            "term_expired",
            f"Срок рекламы закончился {last_day:%d.%m.%Y}. Создайте кампанию заново.",
        )
    if not settings.vk_live_campaigns:
        return CampaignStartError(
            "live_disabled",
            "Управление рекламой в VK пока выключено. Включает разработчик.",
        )
    return None


def _last_day(campaign: Campaign) -> date | None:
    """Последний день рекламы: считается от дня создания, как и отправлено в VK."""
    term_days = (campaign.spec_json or {}).get("term_days")
    return campaign_dates(term_days, created_at(campaign))[1]


async def start_campaign(
    session: AsyncSession,
    account_id: int,
    campaign_id: int,
    *,
    settings: Settings | None = None,
    adapter: PlatformAdapter | None = None,
) -> Campaign | None:
    """Включить показы созданной или остановленной кампании (spec 2027-01-02, У1).

    `None` — кампании нет либо она чужого тенанта. Коммит на вызывающем, в том числе
    после `CampaignStartError`: при `start_uncertain` статус уже изменён на честный
    `launched`, и терять его нельзя.
    """
    cfg = settings or get_settings()
    campaign = await get_campaign(session, account_id, campaign_id)
    if campaign is None:
        return None
    await session.refresh(campaign, with_for_update=True)

    blocker = await _start_blocker(session, campaign, cfg)
    if blocker is not None:
        raise blocker
    external_id = campaign.external_id or ""
    try:
        access = (
            CampaignAccess(adapter)
            if adapter is not None
            else await campaign_access(session, account_id, campaign, cfg)
        )
    except CampaignAccessError as exc:
        raise CampaignStartError("ad_account_unavailable", str(exc)) from exc

    try:
        await _on_platform(session, account_id, access, cfg, lambda used: used.launch(external_id))
    except Exception as exc:  # noqa: BLE001 — любая ошибка канала → понятный ответ
        logger.exception("failed to start campaign %s", campaign.id)
        # Любая другая ошибка значит, что VK ничего не включил: статус не трогаем.
        if isinstance(exc, CampaignPartlyStartedError):
            await _undo_failed_start(session, campaign, access, cfg)
        reason = (
            _KEYS_REJECTED if _is_unauthorized(exc) else "VK не выполнил запрос, повторите позже."
        )
        raise CampaignStartError("platform_error", f"Показы не включены: {reason}") from exc

    await campaign_status.transition(session, campaign, campaign_status.LAUNCHED)
    return campaign


async def _undo_failed_start(
    session: AsyncSession,
    campaign: Campaign,
    access: CampaignAccess,
    settings: Settings,
) -> None:
    """Погасить всё после оборванного включения; не вышло — честно считать запущенной."""
    external_id = campaign.external_id or ""
    try:
        await _on_platform(
            session, campaign.account_id, access, settings, lambda used: used.stop(external_id)
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("campaign %s may be running after a failed start", campaign.id)
        await campaign_status.transition(
            session, campaign, campaign_status.LAUNCHED, notify_client=False
        )
        message = (
            f"🚨 Кампания №{campaign.id}: включение показов оборвалось, остановить её не "
            "удалось. Показы могут идти и тратить деньги. Проверьте её в рекламном "
            f"кабинете VK. Номер кампании в VK: {campaign.external_id}"
        )
        await notify_operator(
            message, [NotifyButton("🚀 Открыть кампании", "campaign", campaign.id)]
        )
        raise CampaignStartError("start_uncertain", message) from exc


@dataclass(frozen=True, slots=True)
class CampaignStartPreview:
    """Что показать перед включением показов. Только чтение, в VK не ходим."""

    campaign_id: int
    name: str
    status: str
    daily_budget_rub: float | None
    term_days: int | None
    end_date: date | None
    ad_account_id: int | None
    ad_account_title: str | None
    ad_account_external_id: str | None
    can_start: bool
    blocker_code: str | None
    blocker_message: str | None


async def campaign_start_preview(
    session: AsyncSession, account_id: int, campaign_id: int, *, settings: Settings | None = None
) -> CampaignStartPreview | None:
    """Бюджет в день, срок и кабинет кампании плюс можно ли её включить.

    `None` — кампании нет либо она чужого тенанта.
    """
    cfg = settings or get_settings()
    campaign = await get_campaign(session, account_id, campaign_id)
    if campaign is None:
        return None
    spec = campaign.spec_json or {}
    term_days = spec.get("term_days")

    row = await _campaign_ad_account(session, account_id, campaign)
    blocker = await _start_blocker(session, campaign, cfg)
    if blocker is None and row is None:
        blocker = CampaignStartError(
            "ad_account_unavailable", "Рекламный кабинет этой кампании удалён или отключён."
        )
    return CampaignStartPreview(
        campaign_id=campaign.id,
        name=spec.get("name") or f"Кампания №{campaign.id}",
        status=campaign.status,
        daily_budget_rub=daily_budget_rub_from_amount(
            spec.get("budget_rub"), bool(spec.get("needs_budget_discussion")), term_days
        ),
        term_days=term_days,
        end_date=_last_day(campaign),
        ad_account_id=row.id if row is not None else None,
        ad_account_title=row.title if row is not None else None,
        ad_account_external_id=row.external_id if row is not None else None,
        can_start=blocker is None,
        blocker_code=blocker.code if blocker is not None else None,
        blocker_message=blocker.message if blocker is not None else None,
    )
