"""Синхронизация статистики и статусов активных кампаний (spec 2026-07-17 §9).

Ходим по активным кампаниям тенанта (`launched`/`moderation` с внешним id),
спрашиваем площадку через её `PlatformAdapter` и сохраняем результат:

- `get_stats(external_id)` → срез `Stat` (через `services.stats.fetch_campaign_stats`
  и `db.repositories.save_stat`);
- `get_status(external_id)` → актуальный статус кампании (`campaign_status.transition`).

Адаптер берём тем же способом, что и остановка кампании
(`launch_service.campaign_access`), — ядро по-прежнему не знает про конкретные
площадки (CLAUDE.md §1.3). Токен — кабинета САМОЙ кампании, а не из окружения: при
нескольких кабинетах общий токен подставил бы чужой доступ.

Ошибка по одной кампании не роняет синк остальных: она попадает в сводку как
`error` и уходит в лог. Кампания без доступа к своему кабинету
попадает в сводку как `skipped` — синкать её нечем токеном, но это не повод
ронять остальные.

Сначала читаем VK, потом пишем: каждая кампания — своя короткая транзакция
(`_store`). Общая держала бы блокировки строк весь обход, и «Остановить» ждала бы его.

`sync_cabinet_stats` (задача 2, дефект 1) — та же логика, но по ОДНОМУ кабинету
(`campaign.external_id`): используется входом оператора в кабинет в боте, чтобы
не гонять синк по всем активным кампаниям тенанта ради одного просмотра.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Literal

from config.settings import Settings, get_settings
from db.models import Campaign
from db.repositories import (
    list_active_campaigns,
    list_ad_accounts,
    list_cabinet_campaigns,
    save_stat,
)
from integrations.adapter import PlatformAdapter
from sqlalchemy.ext.asyncio import AsyncSession

from services import client_notify
from services.campaign_status import (
    LAUNCHED,
    PREPARED,
    RUNNING_STATUSES,
    STOPPED,
    transition,
)
from services.launch_service import (
    MODERATION_MARKERS,
    CampaignAccessError,
    _is_stub_campaign,
    campaign_access,
    campaign_channel,
    created_at,
    meant_to_start,
    recheck_ad_account,
    uncertain_reference,
)
from services.notifier import NotifyButton, notify_operator
from services.stats import CampaignStats, fetch_campaign_stats

logger = logging.getLogger(__name__)

# Сколько ещё искать в VK закрытую кампанию, создание которой не подтвердилось.
_LOOKUP_PERIOD = timedelta(days=7)

# Статусы площадки, означающие «кампания крутится».
_ACTIVE_STATUSES = frozenset({"active", "launched", "running", "started"})
# Статусы площадки, означающие «кампания больше не крутится».
_STOPPED_STATUSES = frozenset({"blocked", "stopped", "paused", "deleted", "archived", "completed"})


def _map_platform_status(platform_status: str) -> str | None:
    """Статус площадки → статус кампании в БД. `None` — оставить как есть.

    Незнакомый или неизвестный площадке статус не трогаем: лучше устаревшая
    запись, чем ложная «остановлена» (успех/провал не имитируем, CLAUDE.md §7).
    """
    lowered = platform_status.strip().lower()
    if not lowered or lowered == "unknown":
        return None
    if any(marker in lowered for marker in MODERATION_MARKERS):
        return "moderation"
    if lowered in _ACTIVE_STATUSES:
        return "launched"
    if lowered in _STOPPED_STATUSES:
        return "stopped"
    return None


_STATUS_NOTICES = {
    LAUNCHED: "🚀 Кампания №{}: реклама запущена, показы включены.",
    STOPPED: "⏹ Кампания №{} остановлена в VK, показы прекращены.",
}


def _campaigns_button(campaign: Campaign) -> NotifyButton:
    return NotifyButton("🚀 Открыть кампании", "campaign", campaign.id)


async def _store(
    session: AsyncSession,
    campaign: Campaign,
    seen: tuple[str, str | None],
    *,
    stats: CampaignStats | None = None,
    status: str | None = None,
) -> None:
    """Записать прочитанное у площадки своей транзакцией и обновить `campaign`.

    `seen` — статус и внешний id до похода на площадку. Если строку за это время
    изменили (оператор остановил или включил), прочитанное устарело: не пишем.
    О смене статуса сообщаем оператору: её сделал не он, а VK или рекламный кабинет.
    """
    changed = False
    async with AsyncSession(session.bind, expire_on_commit=False) as own:
        row = await own.get(Campaign, campaign.id, with_for_update=True)
        if row is not None and (row.status, row.external_id) == seen:
            if stats is not None:
                await save_stat(
                    own,
                    row.account_id,
                    row.external_id or "",
                    stats.shows,
                    stats.clicks,
                    stats.spent,
                    stats.results,
                )
            if status is not None:
                changed = await transition(own, row, status)
        await own.commit()
        client_notify.pass_recorded(own, session)
    await session.refresh(campaign)
    if changed and status in _STATUS_NOTICES:
        await notify_operator(
            _STATUS_NOTICES[status].format(campaign.id), [_campaigns_button(campaign)]
        )


async def _sync_one(session: AsyncSession, campaign: Campaign, adapter: PlatformAdapter) -> None:
    """Один цикл «метрики и статус с площадки → БД» по кампании."""
    seen = (campaign.status, campaign.external_id)
    external_id = campaign.external_id or ""
    stats = await fetch_campaign_stats(adapter, external_id)
    status = _map_platform_status(await adapter.get_status(external_id))
    await _store(session, campaign, seen, stats=stats, status=status)


async def _adopt(
    session: AsyncSession, campaign: Campaign, adapter: PlatformAdapter, reference: str
) -> bool:
    """Найти в VK кампанию, создание которой не подтвердилось. `False` — пока нет.

    Показы не просили или оператор кампанию уже закрыл — найденную сразу гасим. Поиск
    идёт без блокировки, под ней только сама остановка: как и в `stop_campaign`, она
    не должна перемешаться с действием оператора.
    """
    seen = (campaign.status, campaign.external_id)
    found = await adapter.find_campaign(reference)
    if found is None:
        return False
    async with AsyncSession(session.bind, expire_on_commit=False) as own:
        row = await own.get(Campaign, campaign.id, with_for_update=True)
        fresh = row is not None and (row.status, row.external_id) == seen
        if row is not None and fresh:
            row.external_id = found
            outcome = "показы идут, как и было задано при запуске."
            if row.status == STOPPED or not meant_to_start(row):
                try:
                    await adapter.stop(found)
                except Exception:  # noqa: BLE001 — номер и тревога важнее причины
                    logger.exception("adopted campaign %s could not be stopped", row.id)
                    await transition(own, row, LAUNCHED, notify_client=False)
                    outcome = (
                        "остановить её не удалось. Показы могут идти и тратить деньги. "
                        "Остановите её здесь или в рекламном кабинете VK."
                    )
                else:
                    # Закрытая оператором остаётся закрытой, остальные ждут включения.
                    await transition(own, row, STOPPED if row.status == STOPPED else PREPARED)
                    outcome = "мы её остановили, деньги не тратятся."
            elif row.status == LAUNCHED:
                # Статус прежний, но о запуске клиент ещё не знает: его не подтверждали.
                client_notify.note_campaign(own, row, client_notify.CAMPAIGN_STARTED)
        await own.commit()
        client_notify.pass_recorded(own, session)
    await session.refresh(campaign)
    if fresh:
        await notify_operator(
            f"🚨 Кампания №{campaign.id} нашлась в VK, номер {found}: {outcome}",
            [_campaigns_button(campaign)],
        )
    return fresh


async def _adapter_for_campaign(
    session: AsyncSession,
    account_id: int,
    campaign: Campaign,
    channel_name: str,
    settings: Settings,
    overrides: Mapping[str, PlatformAdapter],
    cache: dict[tuple[str, int | None, int | None], PlatformAdapter],
) -> PlatformAdapter | None:
    """Адаптер для одной кампании: подмена теста → кэш → сборка токеном её кабинета.

    Кэш ключуется кабинетом, а не одним каналом: у одного канала (`vk_api`) разные
    кабинеты живут на разных токенах, общий кэш по имени канала подсунул бы чужой
    доступ соседней кампании. `cabinet_id` в ключе нужен кампаниям без
    `ad_account_id`: их кабинет определяется по нему.

    `None` — доступа к кабинету кампании нет (`campaign_access`): синкать нечем.
    """
    override = overrides.get(channel_name)
    if override is not None:
        return override

    cache_key = (channel_name, campaign.ad_account_id, campaign.cabinet_id)
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    try:
        access = await campaign_access(session, account_id, campaign, settings)
    except CampaignAccessError as exc:
        logger.warning("campaign %s is not synced: %s", campaign.id, exc)
        return None
    cache[cache_key] = access.adapter
    return access.adapter


async def _sync_campaigns(
    session: AsyncSession,
    account_id: int,
    campaigns: Sequence[Campaign],
    cfg: Settings,
    overrides: Mapping[str, PlatformAdapter],
) -> dict[int, str]:
    """Общий цикл «метрики → срез, статус → БД» по уже отобранному списку кампаний.

    Переиспользуется `sync_campaign_stats` (весь тенант) и `sync_cabinet_stats`
    (один кабинет) — отличается только то, какие кампании в него попадают.
    """
    cache: dict[tuple[str, int | None, int | None], PlatformAdapter] = {}
    summary: dict[int, str] = {}

    for campaign in campaigns:
        try:
            channel_name = await campaign_channel(session, account_id, campaign)
            adapter = await _adapter_for_campaign(
                session, account_id, campaign, channel_name, cfg, overrides, cache
            )
            if adapter is None:
                summary[campaign.id] = "skipped"
                continue
            reference = uncertain_reference(campaign)
            if reference and not await _adopt(session, campaign, adapter, reference):
                summary[campaign.id] = "skipped"
                continue
            # Найденную и погашенную спрашивать не о чем: показов у неё нет.
            if campaign.status in RUNNING_STATUSES:
                await _sync_one(session, campaign, adapter)
            summary[campaign.id] = "ok"
        except Exception:  # noqa: BLE001 — одна кампания не должна ронять синк остальных
            logger.exception("stats sync failed for campaign %s", campaign.id)
            summary[campaign.id] = "error"
    return summary


async def _mark_started_on_platform(
    session: AsyncSession,
    account_id: int,
    cfg: Settings,
    overrides: Mapping[str, PlatformAdapter],
) -> None:
    """Отметить `launched` кампании, которые запустили в самом кабинете площадки.

    По умолчанию кампания создаётся незапущенной (`vk_campaign_autostart=False`), и
    оператор включает её руками в VK; остановленную там же могут возобновить. Без
    этой проверки ядро о запуске не узнаёт: клиент видит «Готово к запуску», а
    метрики не собираются. Закрытую кампанию, которую VK не подтвердил, здесь же
    продолжаем искать: могла появиться позже и тратить деньги.
    Сбой проверки не мешает синку идущих кампаний.

    shortcut: один запрос на каждую незапущенную/остановленную кампанию; когда их
    станут сотни — спрашивать статусы пачкой.
    """
    cache: dict[tuple[str, int | None, int | None], PlatformAdapter] = {}
    for campaign in await list_cabinet_campaigns(session, account_id):
        if campaign.status not in ("prepared", "stopped") or _is_stub_campaign(campaign):
            continue
        reference = uncertain_reference(campaign)
        if reference and datetime.now(UTC) - created_at(campaign) > _LOOKUP_PERIOD:
            continue
        seen = (campaign.status, campaign.external_id)
        try:
            channel_name = await campaign_channel(session, account_id, campaign)
            adapter = await _adapter_for_campaign(
                session, account_id, campaign, channel_name, cfg, overrides, cache
            )
            if adapter is None:
                continue
            if reference:
                await _adopt(session, campaign, adapter, reference)
                continue
            status = _map_platform_status(await adapter.get_status(campaign.external_id or ""))
            if status == "launched":
                await _store(session, campaign, seen, status=status)
        except Exception:  # noqa: BLE001 — одна кампания не должна ронять синк остальных
            logger.warning("start check failed for campaign %s", campaign.id, exc_info=True)


async def _check_ad_accounts(session: AsyncSession, account_id: int, cfg: Settings) -> None:
    """Проверить доступ ко всем кабинетам (У15).

    Ключи, которые можно продлить, проверка продлевает сама; о потере доступа
    сообщает `ad_accounts.mark_unauthorized`.
    """
    for row in await list_ad_accounts(session, account_id):
        try:
            await recheck_ad_account(session, account_id, row.id, cfg)
        except Exception:  # noqa: BLE001 — один кабинет не должен ронять синк
            logger.exception("access check failed for an ad account")


async def sync_campaign_stats(
    session: AsyncSession,
    account_id: int,
    *,
    settings: Settings | None = None,
    adapters: Mapping[str, PlatformAdapter] | None = None,
) -> dict[int, str]:
    """Синхронизировать метрики и статусы активных кампаний тенанта.

    Возвращает сводку `{campaign_id: "ok" | "error" | "skipped"}`. `adapters` —
    подмена «канал → адаптер» по имени канала (тесты и ручные прогоны); по
    умолчанию адаптер собирается токеном кабинета САМОЙ кампании — так же, как
    при остановке (`launch_service.stop_campaign`), а не общим токеном канала.
    """
    cfg = settings or get_settings()
    overrides = dict(adapters or {})
    # До кампаний: продлённые здесь ключи сразу нужны их статистике.
    await _check_ad_accounts(session, account_id, cfg)
    await _mark_started_on_platform(session, account_id, cfg, overrides)
    campaigns = await list_active_campaigns(session, account_id)
    summary = await _sync_campaigns(session, account_id, campaigns, cfg, overrides)
    # Новые, неудачные и не отправленные из-за перезапуска уведомления (У15). Своя
    # транзакция до этого закрывается: отправка ходит в сеть.
    await session.commit()
    await client_notify.deliver(session, account_id, retry=True)
    return summary


async def sync_cabinet_stats(
    session: AsyncSession,
    account_id: int,
    cabinet_id: str,
    *,
    settings: Settings | None = None,
    adapters: Mapping[str, PlatformAdapter] | None = None,
) -> dict[int, str]:
    """Синхронизировать метрики и статус кампаний ОДНОГО кабинета (задача 2, дефект 1).

    «Кабинет» здесь — то же, чем оперирует `services.cabinet_stats`: внешний id
    кампании (`Campaign.external_id`, см. `db.repositories.list_cabinet_campaigns`).
    Используется входом оператора в кабинет в боте — обновить метрики ИМЕННО этого
    кабинета перед показом, не трогая остальные активные кампании тенанта.

    Возвращает пустую сводку, если среди активных кампаний нет ни одной с таким
    `external_id` — честно нечего синкать, это не ошибка сама по себе (кампания
    вне `launched`/`moderation`: ещё не запущена — `prepared`/`failed`, — либо
    уже остановлена оператором — `stopped`). Вызывающий определяет итоговый исход
    через `cabinet_sync_outcome` — пустая сводка это `"nothing_to_update"`, а не
    `"updated"` и не `"failed"`.
    """
    cfg = settings or get_settings()
    overrides = dict(adapters or {})
    campaigns = [
        c for c in await list_active_campaigns(session, account_id) if c.external_id == cabinet_id
    ]
    return await _sync_campaigns(session, account_id, campaigns, cfg, overrides)


CabinetSyncOutcome = Literal["updated", "nothing_to_update", "failed"]


def cabinet_sync_outcome(results: Mapping[int, str]) -> CabinetSyncOutcome:
    """Трёхзначная честная оценка синка ОДНОГО кабинета (A2, доработка того же дефекта).

    `cabinet_sync_ok` (первая версия A2) сводила оценку к двум состояниям: пустая
    сводка — под этим `external_id` нет ни одной активной кампании (кабинет не
    найден или ничего не запущено) — раньше на уровне `core/api/v1/cabinets.py`
    ошибочно засчитывалась успехом (`failed == sum(... != "ok")` тривиально равен
    нулю на пустом словаре), и это было честно исправлено на «не успех». Но
    «не успех» бот тогда рисовал как сбой площадки (⚠️ «не удалось обновить») —
    а пустая сводка по кампании в статусе `prepared`/`stopped`/`failed` (см.
    `db.repositories.list_active_campaigns` — в неё отбираются только `launched`/
    `moderation`) получается КАЖДЫЙ раз, когда кампания вне этих двух статусов:
    ещё не запущена (`prepared`), упала при запуске (`failed`) — или уже
    остановлена оператором (`stopped`, см. `launch_service.stop_campaign`) ПОСЛЕ
    того, как реально откручивалась и набрала статистику. Это норма, а не сбой:
    цифры по такой кампании окончательные, обновлять нечего.

    Три исхода вместо двух:
    - `"updated"` — сводка не пуста и по всем кампаниям кабинета `"ok"`: что-то
      реально совпало и синкнулось без ошибок;
    - `"nothing_to_update"` — сводка пуста: под кабинетом нет ни одной активной
      кампании (не запущена или не найдена) — синкать было нечего, это ожидаемо;
    - `"failed"` — сводка не пуста, но есть хотя бы один `"error"`/`"skipped"`:
      были настоящие проблемы синка (площадка не ответила, адаптер не собрался) —
      вот здесь тревожная пометка в боте обязана остаться (не имитируем успех,
      CLAUDE.md §7).
    """
    if not results:
        return "nothing_to_update"
    if all(outcome == "ok" for outcome in results.values()):
        return "updated"
    return "failed"
