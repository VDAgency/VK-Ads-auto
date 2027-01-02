"""Снятие метрик кампании с площадки и приведение к производным (CTR/CPC/CPL).

Метрики берём через адаптер (площадка-агностично), срез пишет `store_snapshot`.
Ежедневная сводка оператору (09:00 МСК, задача 3А)
— отдельный модуль `services.daily_digest`, который переиспользует
`fetch_campaign_stats` через `services.stats_sync`, а не эти строки напрямую.
"""

from __future__ import annotations

from dataclasses import dataclass

from db.repositories import save_stat
from db.stats import get_last_real_snapshot
from integrations.adapter import PlatformAdapter
from sqlalchemy.ext.asyncio import AsyncSession

# Поле среза → ключ в ответе адаптера.
_REPLY_KEYS = {"shows": "shows", "clicks": "clicks", "spent": "spent", "results": "goals"}


@dataclass(frozen=True)
class CampaignStats:
    """Срез метрик кампании + производные показатели."""

    campaign_id: str
    shows: float
    clicks: float
    spent: float
    results: float  # результат по цели (подписки)
    # Чего площадка не прислала: в поле стоит 0, но это не измеренный ноль.
    missing: frozenset[str] = frozenset()

    @property
    def cpc(self) -> float:
        return round(self.spent / self.clicks, 2) if self.clicks else 0.0

    @property
    def ctr(self) -> float:
        return round(self.clicks / self.shows * 100, 2) if self.shows else 0.0

    @property
    def cpl(self) -> float:
        return round(self.spent / self.results, 2) if self.results else 0.0


async def fetch_campaign_stats(adapter: PlatformAdapter, campaign_id: str) -> CampaignStats:
    """Снять метрики кампании через адаптер и привести к `CampaignStats`."""
    raw = await adapter.get_stats(campaign_id)
    return CampaignStats(
        campaign_id=campaign_id,
        **{name: raw.get(key, 0.0) for name, key in _REPLY_KEYS.items()},
        missing=frozenset(name for name, key in _REPLY_KEYS.items() if key not in raw),
    )


async def store_snapshot(
    session: AsyncSession, account_id: int, external_id: str, stats: CampaignStats
) -> None:
    """Сохранить срез накопленного итога, не затирая настоящие цифры пустым ответом.

    Ответ из одних нулей после настоящих цифр не пишем: следующая разность приняла бы
    весь прошлый итог за прирост. Не присланное поле берём из прошлого среза.
    Присланное значение пишем как есть, даже если оно меньше прежнего.
    """
    values = {name: getattr(stats, name) for name in _REPLY_KEYS}
    empty = not any(values.values())
    if empty or stats.missing:
        previous = await get_last_real_snapshot(session, account_id, external_id)
        if previous is not None:
            if empty:
                return
            values.update({name: getattr(previous, name) for name in stats.missing})
    await save_stat(session, account_id, external_id, **values)
