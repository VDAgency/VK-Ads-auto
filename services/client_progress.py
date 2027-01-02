"""Ход работы для клиента: этап, что дальше, ответы его анкет (spec 2027-01-02 §11.2, У9).

Одна функция для личного кабинета и карточки оператора. Клиенту не показываем ни
технических ошибок, ни запросов ключей, ни сторонних сервисов: тексты только отсюда.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from db.clients import search_campaigns
from db.models import Brief, Campaign, Client
from db.repositories import list_client_briefs
from sqlalchemy.ext.asyncio import AsyncSession

from services import campaign_status
from services.account_settings import CLIENT_KEYS, OAUTH
from services.brief_fields import numbered
from services.client_report import brief_stages
from services.connections import (
    ATTENTION,
    CONNECTED,
    NOT_STARTED,
    WAITING_KEYS,
    ConnectionView,
    get_connection,
)
from services.launch_service import uncertain_reference

RECEIVED = "received"
CONNECTING = "connecting"
PREPARING = "preparing"
RUNNING = "running"
STOPPED = "stopped"

_TITLES = {
    RECEIVED: "Анкета получена",
    CONNECTING: "Подключаем рекламный кабинет",
    PREPARING: "Готовим рекламу",
    RUNNING: "Реклама идёт",
    STOPPED: "Реклама остановлена",
}
_STAGES = tuple(_TITLES)
_NO_BRIEF_TITLE = "Ждём вашу анкету"


@dataclass(frozen=True, slots=True)
class ProgressStep:
    """Шаг дорожки. `status`: `done` | `current` | `pending`."""

    key: str
    title: str
    status: str


@dataclass(frozen=True, slots=True)
class ClientProgress:
    stage: str
    stage_title: str
    next_step: str
    steps: list[ProgressStep]


@dataclass(frozen=True, slots=True)
class BriefAnswer:
    label: str
    value: str


@dataclass(frozen=True, slots=True)
class ClientBriefView:
    id: int
    variant: str
    status: str
    created_at: datetime
    answers: list[BriefAnswer]


def _campaign_stage(
    campaigns: Sequence[Campaign], briefs: Sequence[Brief]
) -> tuple[str, str] | None:
    """Этап по кампаниям (свежие первыми); `None` — решает подключение.

    Идущая важнее всех, затем проверка площадкой, иначе последняя. Неудачные и не
    подтверждённые площадкой кампании для клиента не существуют.
    """
    known = [
        row
        for row in campaigns
        if row.status != campaign_status.FAILED and uncertain_reference(row) is None
    ]
    statuses = {row.status for row in known}
    if campaign_status.LAUNCHED in statuses:
        return RUNNING, "Показы идут. Результаты смотрите в разделе «Аналитика»."
    if campaign_status.MODERATION in statuses:
        return PREPARING, "Рекламу проверяет площадка. После проверки начнутся показы."
    if not known:
        return None
    latest = known[0]
    if latest.status == campaign_status.PREPARED:
        return PREPARING, "Проверяем рекламу перед показом. От вас ничего не нужно."
    if briefs[:1] and briefs[0].id > max(row.brief_id for row in known):
        # Реклама по прежней анкете закончилась, но клиент уже прислал новую.
        return None
    return STOPPED, "Показы остановлены. Чтобы продолжить, напишите специалисту."


def _connection_stage(connection: ConnectionView) -> tuple[str, str]:
    if connection.state == CONNECTED:
        return PREPARING, (
            "Собираем рекламу по вашей анкете. Фото и видео можно добавить в разделе «Материалы»."
        )
    if connection.state == ATTENTION:
        return CONNECTING, (
            "Обновляем доступ к рекламному кабинету. Если понадобится ваша помощь, мы напишем."
        )
    if connection.state in (WAITING_KEYS, NOT_STARTED):
        if connection.method == CLIENT_KEYS:
            return CONNECTING, (
                "Добавьте ключи доступа в разделе «Рекламный кабинет», там есть подсказка по шагам."
            )
        if connection.method == OAUTH:
            return CONNECTING, "Разрешите доступ к рекламе в разделе «Рекламный кабинет»."
    if connection.state == NOT_STARTED:
        return RECEIVED, "Специалист изучит анкету и подключит рекламный кабинет."
    return CONNECTING, "Подключаем рекламный кабинет. От вас ничего не нужно."


async def get_progress(session: AsyncSession, account_id: int, client: Client) -> ClientProgress:
    """Этап клиента: сначала по кампаниям, потом по подключению (У9)."""
    campaigns, _ = await search_campaigns(session, account_id, client_id=client.id)
    briefs = await list_client_briefs(session, account_id, client.id)
    titles = dict(_TITLES)
    found = _campaign_stage(campaigns, briefs)
    if found is None and not briefs:
        titles[RECEIVED] = _NO_BRIEF_TITLE
        found = RECEIVED, "Заполните анкету, и мы начнём готовить рекламу."
    if found is None:
        found = _connection_stage(await get_connection(session, account_id, client))
    stage, next_step = found
    current = _STAGES.index(stage)
    return ClientProgress(
        stage=stage,
        stage_title=titles[stage],
        next_step=next_step,
        steps=[
            ProgressStep(
                key=key,
                title=titles[key],
                status="done" if n < current else "current" if n == current else "pending",
            )
            for n, key in enumerate(_STAGES)
        ],
    )


async def list_client_brief_answers(
    session: AsyncSession, account_id: int, client_id: int
) -> list[ClientBriefView]:
    """Анкеты клиента с заполненными ответами, свежие первыми."""
    stages = await brief_stages(session, account_id, client_id)
    return [
        ClientBriefView(
            id=brief.id,
            variant=brief.variant,
            status=stages.get(brief.id, brief.status),
            created_at=brief.created_at,
            answers=[
                BriefAnswer(label=field.label, value=value)
                for _, field, value in numbered(brief.payload, brief.variant)
                if value
            ],
        )
        for brief in await list_client_briefs(session, account_id, client_id)
    ]
