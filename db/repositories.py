"""Слой доступа к данным (репозитории). Каналы/роутеры ходят сюда, не пишут SQL сами."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import cast

from sqlalchemy import CursorResult, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from db.contacts import normalize_email
from db.models import (
    AdAccount,
    Brief,
    BriefInvite,
    Cabinet,
    Campaign,
    Client,
    ClientBankDetails,
    Creative,
    Discount,
    IntegrationConfig,
    Operator,
    Referral,
    Stat,
)


async def create_referral(
    session: AsyncSession,
    account_id: int,
    referrer_client_id: int,
    referred_client_id: int,
) -> Referral:
    """Записать факт «реферер привёл клиента»."""
    referral = Referral(
        account_id=account_id,
        referrer_client_id=referrer_client_id,
        referred_client_id=referred_client_id,
    )
    session.add(referral)
    await session.flush()
    return referral


async def create_discount(
    session: AsyncSession,
    account_id: int,
    client_id: int,
    percent: int,
    month: str,
) -> Discount:
    """Начислить скидку клиенту на месяц."""
    discount = Discount(
        account_id=account_id,
        client_id=client_id,
        percent=percent,
        month=month,
        status="pending",
    )
    session.add(discount)
    await session.flush()
    return discount


async def list_client_discounts(
    session: AsyncSession, account_id: int, client_id: int
) -> list[Discount]:
    """Скидки клиента, новые сверху."""
    stmt = (
        select(Discount)
        .where(Discount.account_id == account_id, Discount.client_id == client_id)
        .order_by(Discount.id.desc())
    )
    return list((await session.execute(stmt)).scalars().all())


async def lock_discount(
    session: AsyncSession, account_id: int, discount_id: int
) -> Discount | None:
    """Скидка с блокировкой строки: две отметки сразу не перетрут дату друг друга."""
    stmt = (
        select(Discount)
        .where(Discount.account_id == account_id, Discount.id == discount_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_client(session: AsyncSession, account_id: int, client_id: int) -> Client | None:
    """Получить клиента тенанта по id."""
    stmt = select(Client).where(Client.account_id == account_id, Client.id == client_id)
    return (await session.execute(stmt)).scalar_one_or_none()


async def list_client_briefs(session: AsyncSession, account_id: int, client_id: int) -> list[Brief]:
    """Брифы клиента (свежие первыми)."""
    stmt = (
        select(Brief)
        .where(Brief.account_id == account_id, Brief.client_id == client_id)
        .order_by(Brief.id.desc())
    )
    return list((await session.execute(stmt)).scalars().all())


async def get_brief(session: AsyncSession, account_id: int, brief_id: int) -> Brief | None:
    """Получить бриф тенанта по id (для операторской карточки)."""
    stmt = select(Brief).where(Brief.account_id == account_id, Brief.id == brief_id)
    return (await session.execute(stmt)).scalar_one_or_none()


async def lock_brief_for_launch(
    session: AsyncSession, account_id: int, brief_id: int
) -> Brief | None:
    """Бриф тенанта с блокировкой строки (`SELECT … FOR UPDATE`) — защита от гонки
    двух одновременных запусков по одному брифу (задача 6, spec F): пока одна
    транзакция держит блокировку между проверкой активной кампании и её созданием,
    вторая ждёт и увидит уже созданную кампанию, а не проскочит ту же проверку
    параллельно. На SQLite (тесты) `FOR UPDATE` — no-op: там нет конкурентных
    писателей, блокировка не нужна и не поддерживается драйвером.

    Раньше брифа берём слабую блокировку клиента: кампания потом сошлётся на него. Иначе
    объединение клиентов, начатое во время ответа VK, ждало бы бриф, запуск ждал бы
    клиента, и база оборвала бы запуск уже после создания кампании в VK.
    """
    owner_stmt = select(Brief.client_id).where(Brief.account_id == account_id, Brief.id == brief_id)
    brief_stmt = (
        select(Brief)
        .where(Brief.account_id == account_id, Brief.id == brief_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    while True:
        attempt = await session.begin_nested()
        owner_id = (await session.execute(owner_stmt)).scalar_one_or_none()
        if owner_id is not None:
            await session.execute(
                select(Client.id)
                .where(Client.id == owner_id)
                .with_for_update(read=True, key_share=True)
            )
        brief = (await session.execute(brief_stmt)).scalar_one_or_none()
        if brief is None or brief.client_id == owner_id:
            await attempt.commit()
            return brief
        # Пока ждали, клиента объединили с другим: начинаем заново, отпустив блокировки.
        await attempt.rollback()


async def save_brief_object_resolution(
    session: AsyncSession,
    account_id: int,
    brief_id: int,
    numeric_id: int,
    kind: str,
    resolved_at: datetime,
) -> Brief | None:
    """Сохранить итог резолва числового id объекта рекламы (задача 8, spec §D).

    Заполненные колонки — признак «резолвить больше не нужно»: вызывающая
    сторона (`services/launch_service.py`) проверяет их перед тем, как звать
    резолвер повторно. Возвращает `None`, если брифа нет в тенанте — сохранять
    тогда некуда.
    """
    stmt = select(Brief).where(Brief.account_id == account_id, Brief.id == brief_id)
    brief = (await session.execute(stmt)).scalar_one_or_none()
    if brief is None:
        return None
    brief.object_numeric_id = numeric_id
    brief.object_resolved_kind = kind
    brief.object_resolved_at = resolved_at
    await session.flush()
    return brief


async def list_clients(session: AsyncSession, account_id: int) -> list[Client]:
    """Все клиенты тенанта (свежие первыми) — для админ-панели."""
    stmt = select(Client).where(Client.account_id == account_id).order_by(Client.id.desc())
    return list((await session.execute(stmt)).scalars().all())


async def count_briefs_by_client(session: AsyncSession, account_id: int) -> dict[int, int]:
    """Число брифов по каждому клиенту (`client_id → count`) — для списка клиентов."""
    stmt = (
        select(Brief.client_id, func.count())
        .where(Brief.account_id == account_id, Brief.client_id.is_not(None))
        .group_by(Brief.client_id)
    )
    return {cid: cnt for cid, cnt in (await session.execute(stmt)).all() if cid is not None}


async def list_briefs(
    session: AsyncSession,
    account_id: int,
    *,
    limit: int = 50,
) -> list[tuple[Brief, str | None]]:
    """Все брифы тенанта, свежие сверху — не только пришедшие по приглашению.

    В отличие от `list_pending_invites`/`list_recent_received_invites` (источник —
    таблица `BriefInvite`), здесь источник — сама таблица `Brief`: бриф может
    прийти без приглашения (реферальная ссылка от клиента или холодный трафик
    с лендинга, PRODUCT.md §«Три источника трафика»), и такие брифы иначе нигде
    не видны оператору. `outerjoin` к `Client` одним запросом — имя клиента для
    строки списка без отдельного запроса на каждую строку (N+1).
    """
    stmt = (
        select(Brief, Client.full_name)
        .outerjoin(Client, Client.id == Brief.client_id)
        .where(Brief.account_id == account_id)
        .order_by(Brief.created_at.desc(), Brief.id.desc())
        .limit(limit)
    )
    return [(brief, full_name) for brief, full_name in (await session.execute(stmt)).all()]


async def list_campaigns(session: AsyncSession, account_id: int) -> list[Campaign]:
    """Все кампании тенанта (свежие первыми) — для админ-панели."""
    stmt = select(Campaign).where(Campaign.account_id == account_id).order_by(Campaign.id.desc())
    return list((await session.execute(stmt)).scalars().all())


async def count_briefs_since(session: AsyncSession, account_id: int, since: datetime) -> int:
    """Сколько анкет пришло с этого момента, по ссылке или без неё."""
    stmt = (
        select(func.count())
        .select_from(Brief)
        .where(Brief.account_id == account_id, Brief.created_at >= since)
    )
    return int((await session.execute(stmt)).scalar_one())


async def count_campaigns(session: AsyncSession, account_id: int) -> int:
    """Число кампаний тенанта — для дашборда админки."""
    stmt = select(func.count()).select_from(Campaign).where(Campaign.account_id == account_id)
    return int((await session.execute(stmt)).scalar_one())


async def get_creative_for_brief(
    session: AsyncSession, account_id: int, brief_id: int
) -> Creative | None:
    """Последний загруженный креатив брифа (для статуса карточки)."""
    stmt = (
        select(Creative)
        .where(Creative.account_id == account_id, Creative.brief_id == brief_id)
        .order_by(Creative.id.desc())
        .limit(1)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_latest_campaign_for_brief(
    session: AsyncSession, account_id: int, brief_id: int
) -> Campaign | None:
    """Последняя кампания, созданная по брифу (для статуса карточки)."""
    stmt = (
        select(Campaign)
        .where(Campaign.account_id == account_id, Campaign.brief_id == brief_id)
        .order_by(Campaign.id.desc())
        .limit(1)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def list_campaigns_for_brief(
    session: AsyncSession, account_id: int, brief_id: int
) -> list[Campaign]:
    """Все кампании по брифу, свежие сверху — проверка повторного запуска (задача 6):
    в отличие от `get_latest_campaign_for_brief` нужны все попытки, потому что
    честный фолбэк на заглушку (`services.launch_service.launch_from_creative`)
    оставляет по строке на КАЖДЫЙ запуск, а не переиспользует старую.
    """
    stmt = (
        select(Campaign)
        .where(Campaign.account_id == account_id, Campaign.brief_id == brief_id)
        .order_by(Campaign.id.desc())
    )
    return list((await session.execute(stmt)).scalars().all())


async def get_brief_ids_for_invites(
    session: AsyncSession, account_id: int, invite_ids: Sequence[int]
) -> dict[int, int]:
    """Отображение `invite_id → brief_id` для присланных брифов (для кликабельного списка)."""
    if not invite_ids:
        return {}
    stmt = select(Brief.invite_id, Brief.id).where(
        Brief.account_id == account_id, Brief.invite_id.in_(invite_ids)
    )
    return {
        invite_id: brief_id
        for invite_id, brief_id in (await session.execute(stmt)).all()
        if invite_id is not None
    }


async def save_stat(
    session: AsyncSession,
    account_id: int,
    campaign_id: str,
    shows: float,
    clicks: float,
    spent: float,
    results: float,
) -> Stat:
    """Сохранить срез метрик кампании."""
    stat = Stat(
        account_id=account_id,
        campaign_id=campaign_id,
        shows=shows,
        clicks=clicks,
        spent=spent,
        results=results,
    )
    session.add(stat)
    await session.flush()
    return stat


async def find_client_by_email(session: AsyncSession, account_id: int, email: str) -> Client | None:
    """Найти клиента тенанта по почте: без учёта регистра и пробелов по краям.

    Старые строки, отличавшиеся только регистром, миграция не объединяла, поэтому
    точное совпадение важнее.
    """
    normalized = normalize_email(email)
    stmt = (
        select(Client)
        .where(Client.account_id == account_id, func.lower(func.trim(Client.email)) == normalized)
        .order_by((Client.email == normalized).desc(), Client.id)
        .limit(1)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def set_client_password(
    session: AsyncSession, account_id: int, client_id: int, password_hash: str
) -> Client | None:
    """Установить хеш пароля клиента и отметить время установки. `None` — нет клиента."""
    client = await get_client(session, account_id, client_id)
    if client is None:
        return None
    client.password_hash = password_hash
    client.password_set_at = datetime.now(UTC)
    await session.flush()
    return client


async def revoke_client_sessions(session: AsyncSession, account_id: int, client_id: int) -> bool:
    """Отозвать доступ клиенту: сессии, все ссылки и Telegram. False — клиента нет.

    Отправленное письмо больше не работает, поэтому новое можно просить сразу. Telegram
    мог подключить похититель сессии: через него он вошёл бы снова.
    """
    now = datetime.now(UTC)
    result = cast(
        CursorResult[tuple[int, ...]],
        await session.execute(
            update(Client)
            .where(Client.account_id == account_id, Client.id == client_id)
            .values(
                sessions_valid_from=now,
                links_valid_from=now,
                login_link_sent_at=None,
                telegram_user_id=None,
                telegram_link_hash=None,
                telegram_link_expires_at=None,
            )
        ),
    )
    return bool(result.rowcount)


async def find_operator_by_telegram_id(
    session: AsyncSession, account_id: int, telegram_id: int
) -> Operator | None:
    """Найти оператора тенанта по telegram_id, не создавая (для входа по паролю).

    В отличие от `get_or_create_operator` не заводит строку на неизвестный
    telegram_id — иначе подбор ID при входе плодил бы мусорные записи операторов.
    """
    stmt = select(Operator).where(
        Operator.account_id == account_id, Operator.telegram_id == telegram_id
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_operator_sessions_valid_from(
    session: AsyncSession, account_id: int, telegram_id: int
) -> datetime | None:
    """Граница отзыва сессий оператора. None — отзыва не было (проверка не применяется)."""
    stmt = select(Operator.sessions_valid_from).where(
        Operator.account_id == account_id, Operator.telegram_id == telegram_id
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def revoke_operator_sessions(
    session: AsyncSession, account_id: int, telegram_id: int
) -> bool:
    """Отозвать все сессии оператора. False — такого оператора нет."""
    result = cast(
        CursorResult[tuple[int, ...]],
        await session.execute(
            update(Operator)
            .where(Operator.account_id == account_id, Operator.telegram_id == telegram_id)
            .values(sessions_valid_from=datetime.now(UTC))
        ),
    )
    return bool(result.rowcount)


async def set_operator_password_hash(
    session: AsyncSession, operator: Operator, password_hash: str
) -> None:
    """Записать хеш пароля оператору и отметить время установки."""
    operator.password_hash = password_hash
    operator.password_set_at = datetime.now(UTC)
    await session.flush()


async def get_or_create_operator(
    session: AsyncSession,
    account_id: int,
    telegram_id: int,
    full_name: str | None = None,
) -> Operator:
    """Найти оператора по telegram_id или создать. Нужен для FK инвайтов/задач.

    Сидинга операторов нет: оператор материализуется при первом обращении из бота.
    Скоуп тенанта в текущем этапе единый (см. briefs.py), telegram_id уникален глобально.
    """
    stmt = select(Operator).where(Operator.telegram_id == telegram_id)
    operator = (await session.execute(stmt)).scalar_one_or_none()
    if operator is not None:
        return operator
    operator = Operator(account_id=account_id, telegram_id=telegram_id, full_name=full_name)
    session.add(operator)
    await session.flush()
    return operator


async def create_client(
    session: AsyncSession,
    account_id: int,
    full_name: str | None,
    email: str | None,
    phone: str | None,
    telegram: str | None,
    is_self: bool = False,
) -> Client:
    """Создать клиента и получить его id (flush без commit)."""
    client = Client(
        account_id=account_id,
        full_name=full_name,
        email=(normalize_email(email) or None) if email else None,
        phone=phone,
        telegram=telegram,
        is_self=is_self,
    )
    session.add(client)
    await session.flush()
    return client


# ============================================================================
# BriefInvite (см. spec docs/superpowers/specs/2026-07-13-brief-userbot-delivery-design.md)
# ============================================================================


async def create_brief_invite(
    session: AsyncSession,
    account_id: int,
    operator_id: int,
    token: str,
    variant: str,
    contact_type: str,
    contact_value: str,
    channel: str,
    client_id: int | None = None,
) -> BriefInvite:
    """Создать инвайт в статусе pending. Токен должен быть уже сгенерирован сервисом."""
    invite = BriefInvite(
        account_id=account_id,
        operator_id=operator_id,
        token=token,
        variant=variant,
        contact_type=contact_type,
        contact_value=contact_value,
        channel=channel,
        client_id=client_id,
        status="pending",
    )
    session.add(invite)
    await session.flush()
    return invite


async def find_brief_invite_by_token(
    session: AsyncSession,
    account_id: int,
    token: str,
) -> BriefInvite | None:
    """Найти инвайт по токену.

    Токен и сам по себе уникален глобально, но скоуп по тенанту обязателен как
    инвариант мульти-тенантности (CLAUDE.md §1.3) — на нём не экономят.
    """
    stmt = select(BriefInvite).where(
        BriefInvite.account_id == account_id, BriefInvite.token == token
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def find_last_failed_invite(
    session: AsyncSession,
    account_id: int,
    operator_id: int,
    contact_value: str,
) -> BriefInvite | None:
    """Найти самый свежий failed-инвайт того же оператора по тому же контакту.

    Нужен для supersede-логики: при повторной ошибочной отправке предыдущий failed
    получит статус `superseded`, чтобы не копить мусор.
    """
    stmt = (
        select(BriefInvite)
        .where(
            BriefInvite.account_id == account_id,
            BriefInvite.operator_id == operator_id,
            BriefInvite.contact_value == contact_value,
            BriefInvite.status == "failed",
        )
        .order_by(BriefInvite.id.desc())
        .limit(1)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def mark_invite_sent(
    session: AsyncSession, account_id: int, invite_id: int, contact_name: str | None = None
) -> None:
    """Пометить инвайт доставленным (channel: telegram/email/manual).

    `contact_name` — имя получателя, добытое каналом при отправке (Telegram);
    None для email/phone.
    """
    await session.execute(
        update(BriefInvite)
        .where(BriefInvite.account_id == account_id, BriefInvite.id == invite_id)
        .values(
            status="sent",
            delivered_at=datetime.now(UTC),
            error=None,
            contact_name=contact_name,
        )
    )


async def mark_invite_failed(
    session: AsyncSession,
    account_id: int,
    invite_id: int,
    error: str,
) -> None:
    """Пометить инвайт failed с кодом ошибки (напр. username_not_occupied)."""
    await session.execute(
        update(BriefInvite)
        .where(BriefInvite.account_id == account_id, BriefInvite.id == invite_id)
        .values(status="failed", error=error)
    )


async def mark_invite_superseded(session: AsyncSession, account_id: int, invite_id: int) -> None:
    """Пометить старый failed-инвайт заменённым — не показываем оператору дальше."""
    await session.execute(
        update(BriefInvite)
        .where(BriefInvite.account_id == account_id, BriefInvite.id == invite_id)
        .values(status="superseded")
    )


async def count_clients(session: AsyncSession, account_id: int) -> int:
    """Сколько клиентов у тенанта — вход мок-гейта (§7)."""
    stmt = select(func.count()).select_from(Client).where(Client.account_id == account_id)
    return int((await session.execute(stmt)).scalar_one())


async def list_cabinet_campaigns(session: AsyncSession, account_id: int) -> list[Campaign]:
    """Кампании, заведённые на площадке: они и есть «кабинеты» на экране статистики.

    Раньше список строился из сохранённых срезов `Stat` (`list_stat_campaign_ids`,
    удалена вместе с этой правкой) — из-за этого удалённая кампания оставалась
    висеть кабинетом-призраком (срезы не удалялись вместе с ней, см.
    `delete_campaign_row`), а свежезапущенная не показывалась вовсе, пока не пройдёт
    первый синк. Кампания без внешнего id ещё не заведена ни на какой площадке — её
    нечем показывать кабинетом.
    """
    stmt = (
        select(Campaign)
        .where(
            Campaign.account_id == account_id,
            Campaign.external_id.is_not(None),
            Campaign.external_id != "",
        )
        .order_by(Campaign.id)
    )
    return list((await session.execute(stmt)).scalars().all())


async def list_client_campaigns(
    session: AsyncSession, account_id: int, client_id: int
) -> list[Campaign]:
    """Кампании ОДНОГО клиента с непустым `external_id` — вход мини-отчёта клиента (B1).

    Тот же фильтр непустого `external_id`, что и `list_cabinet_campaigns` (кампания
    без него ещё не заведена ни на одной площадке — показывать клиенту нечего), плюс
    скоуп по `client_id`: клиент обязан видеть только свои кампании, не кампании
    других клиентов того же тенанта.
    """
    stmt = (
        select(Campaign)
        .where(
            Campaign.account_id == account_id,
            Campaign.client_id == client_id,
            Campaign.external_id.is_not(None),
            Campaign.external_id != "",
        )
        .order_by(Campaign.id)
    )
    return list((await session.execute(stmt)).scalars().all())


async def aggregate_cabinet_stats(
    session: AsyncSession,
    account_id: int,
    campaign_id: str,
) -> dict[str, float]:
    """Метрики кабинета: последний срез по каждой кампании, сложенные между собой.

    `integrations/vk_api.py::get_stats` запрашивает у VK сводку БЕЗ дат — площадка
    отдаёт НАКОПИТЕЛЬНЫЙ итог с начала кампании, а не дельту за период. Суммировать
    все сохранённые срезы значит задваивать историю при каждом повторном синке
    (дефект задачи 2 — обновление при входе оператора удваивало бы метрики). Поэтому
    берём САМЫЙ СВЕЖИЙ срез по каждому `campaign_id` в выборке (через `ROW_NUMBER`,
    без риска задвоить при точном совпадении `captured_at`) и складываем уже эти
    срезы между собой — сегодня кабинет это одна кампания, но агрегатор готов к
    кабинету из нескольких кампаний без переписывания.

    Возвращает нули, если срезов нет. Остался для ежедневной сводки; значения за период
    считает `services.analytics`.
    """
    rank = (
        func.row_number()
        .over(partition_by=Stat.campaign_id, order_by=Stat.captured_at.desc())
        .label("rank")
    )
    latest = (
        select(Stat.shows, Stat.clicks, Stat.spent, Stat.results, rank)
        .where(Stat.account_id == account_id, Stat.campaign_id == campaign_id)
        .subquery()
    )
    stmt = select(
        func.coalesce(func.sum(latest.c.shows), 0.0),
        func.coalesce(func.sum(latest.c.clicks), 0.0),
        func.coalesce(func.sum(latest.c.spent), 0.0),
        func.coalesce(func.sum(latest.c.results), 0.0),
    ).where(latest.c.rank == 1)
    row = (await session.execute(stmt)).one()
    return {
        "shows": float(row[0]),
        "clicks": float(row[1]),
        "spent": float(row[2]),
        "results": float(row[3]),
    }


async def list_pending_invites(
    session: AsyncSession,
    account_id: int,
) -> list[BriefInvite]:
    """Инвайты, доставленные клиенту, но ещё не вернувшиеся брифом (`sent`).

    Сортировка: самые старые сверху — их дольше всех ждём.
    """
    stmt = (
        select(BriefInvite)
        .where(BriefInvite.account_id == account_id, BriefInvite.status == "sent")
        .order_by(BriefInvite.delivered_at.asc().nullslast(), BriefInvite.id.asc())
    )
    return list((await session.execute(stmt)).scalars().all())


async def list_recent_received_invites(
    session: AsyncSession,
    account_id: int,
    since: datetime,
) -> list[BriefInvite]:
    """Инвайты, по которым бриф пришёл начиная с момента `since` (свежие сверху)."""
    stmt = (
        select(BriefInvite)
        .where(
            BriefInvite.account_id == account_id,
            BriefInvite.status == "received",
            BriefInvite.received_at >= since,
        )
        .order_by(BriefInvite.received_at.desc(), BriefInvite.id.desc())
    )
    return list((await session.execute(stmt)).scalars().all())


async def mark_invite_received_if_sent(
    session: AsyncSession, account_id: int, invite_id: int, contact_name: str | None = None
) -> bool:
    """Атомарный переход `sent`/`failed` → `received` (защита от двойного POST /briefs).

    `contact_name` — имя клиента из присланного брифа (`full_name`): при приёме
    записываем его в инвайт, чтобы список «Пришли за неделю» показывал имя.

    `failed` — канал не сработал, но оператор мог переслать ссылку сам.

    Возвращает True, если ровно эта строка обновилась. False — если инвайт был
    в другом статусе (уже received, superseded) → вызов клиента вернёт 409.
    """
    stmt = (
        update(BriefInvite)
        .where(
            BriefInvite.account_id == account_id,
            BriefInvite.id == invite_id,
            BriefInvite.status.in_(("sent", "failed")),
        )
        .values(status="received", received_at=datetime.now(UTC))
    )
    if contact_name:
        stmt = stmt.values(contact_name=contact_name)
    # cast: session.execute() возвращает Result[Any], но для DML это CursorResult
    # с полем rowcount — известное ограничение типизации SQLAlchemy async.
    result = cast(CursorResult[tuple[int, ...]], await session.execute(stmt))
    return bool(result.rowcount)


# ============================================================================
# Cabinet + статусы Campaign
# (K-PR2, spec docs/superpowers/specs/2026-07-17-kotbot-channel-design.md §6)
# ============================================================================


async def find_cabinet(
    session: AsyncSession,
    account_id: int,
    client_id: int,
    channel: str,
    ad_object_url: str,
) -> Cabinet | None:
    """Найти кабинет по reuse-четвёрке (точное совпадение); при дублях — самый свежий по id.

    Основа правила reuse-or-create: перед созданием кабинета на площадке
    сначала ищем уже существующий для того же клиента/канала/объекта рекламы.
    """
    stmt = (
        select(Cabinet)
        .where(
            Cabinet.account_id == account_id,
            Cabinet.client_id == client_id,
            Cabinet.channel == channel,
            Cabinet.ad_object_url == ad_object_url,
        )
        .order_by(Cabinet.id.desc())
        .limit(1)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_cabinet(session: AsyncSession, account_id: int, cabinet_id: int) -> Cabinet | None:
    """Кабинет тенанта по id (нужен, чтобы понять канал кампании при остановке)."""
    stmt = select(Cabinet).where(Cabinet.account_id == account_id, Cabinet.id == cabinet_id)
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_campaign(session: AsyncSession, account_id: int, campaign_id: int) -> Campaign | None:
    """Кампания тенанта по id. `None` — нет такой либо принадлежит чужому тенанту."""
    stmt = select(Campaign).where(Campaign.account_id == account_id, Campaign.id == campaign_id)
    return (await session.execute(stmt)).scalar_one_or_none()


async def create_cabinet_row(
    session: AsyncSession,
    account_id: int,
    client_id: int,
    channel: str,
    ad_object_url: str,
    *,
    ad_object_name: str | None = None,
    external_ref: str | None = None,
    status: str = "created",
) -> Cabinet:
    """Создать запись кабинета и получить её id (flush без commit)."""
    cabinet = Cabinet(
        account_id=account_id,
        client_id=client_id,
        channel=channel,
        ad_object_url=ad_object_url,
        ad_object_name=ad_object_name,
        external_ref=external_ref,
        status=status,
    )
    session.add(cabinet)
    await session.flush()
    return cabinet


async def list_active_campaigns(session: AsyncSession, account_id: int) -> list[Campaign]:
    """Активные кампании тенанта для синка статистики.

    Активная = статус `launched` или `moderation` И есть `external_id`
    (без внешнего id площадку спросить не о чем). Сортировка по id.
    """
    stmt = (
        select(Campaign)
        .where(
            Campaign.account_id == account_id,
            Campaign.status.in_(("launched", "moderation")),
            Campaign.external_id.is_not(None),
        )
        .order_by(Campaign.id)
    )
    return list((await session.execute(stmt)).scalars().all())


async def set_campaign_status(
    session: AsyncSession,
    account_id: int,
    campaign_id: int,
    status: str,
    *,
    launched_at: datetime | None = None,
) -> Campaign | None:
    """Обновить статус кампании (и `launched_at`, если передан).

    Возвращает кампанию или None, если не найдена либо принадлежит чужому
    тенанту (скоуп по `account_id` — изоляция строк, CLAUDE.md §1.3).
    """
    stmt = select(Campaign).where(Campaign.account_id == account_id, Campaign.id == campaign_id)
    campaign = (await session.execute(stmt)).scalar_one_or_none()
    if campaign is None:
        return None
    campaign.status = status
    if launched_at is not None:
        campaign.launched_at = launched_at
    await session.flush()
    return campaign


async def delete_campaign_row(session: AsyncSession, account_id: int, campaign_id: int) -> bool:
    """Удалить строку кампании тенанта вместе с её срезами `Stat`.

    `True` — удалена, `False` — не найдена/чужой тенант.

    Только строка в БД: удаление на площадке (если применимо для канала) — забота
    вызывающего сервиса (`services.campaign_cleanup`), делается ДО вызова этой
    функции. Скоуп по `account_id` — изоляция тенанта, CLAUDE.md §1.3.

    Срезы удаляются по внешнему id кампании (`Stat.campaign_id` хранит именно его,
    не локальный `Campaign.id`) — иначе они остаются сиротами и список кабинетов
    (`list_cabinet_campaigns`) снова рискует показать призрак удалённой кампании.
    """
    campaign = await get_campaign(session, account_id, campaign_id)
    if campaign is None:
        return False
    if campaign.external_id:
        await session.execute(
            delete(Stat).where(
                Stat.account_id == account_id, Stat.campaign_id == campaign.external_id
            )
        )
    await session.delete(campaign)
    await session.flush()
    return True


# --- Рекламные кабинеты (AdAccount, spec 2026-07-27 §4) -----------------------
#
# Все выборки скоупятся по `account_id` и по умолчанию скрывают архивные строки:
# удалённый кабинет обязан исчезнуть из выбора, но остаться в истории кампаний.

ACTIVE = "active"
ARCHIVED = "archived"


async def list_ad_accounts(
    session: AsyncSession,
    account_id: int,
    *,
    include_archived: bool = False,
) -> Sequence[AdAccount]:
    """Кабинеты тенанта, свежие сверху. Архивные скрыты, если не попросили явно."""
    stmt = select(AdAccount).where(AdAccount.account_id == account_id)
    if not include_archived:
        stmt = stmt.where(AdAccount.status == ACTIVE)
    stmt = stmt.order_by(AdAccount.id.desc())
    return list((await session.execute(stmt)).scalars().all())


async def get_ad_account(
    session: AsyncSession, account_id: int, ad_account_id: int
) -> AdAccount | None:
    """Кабинет тенанта по id (включая архивный — нужен для остановки старых кампаний)."""
    stmt = select(AdAccount).where(
        AdAccount.account_id == account_id, AdAccount.id == ad_account_id
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def lock_ad_account(
    session: AsyncSession, account_id: int, ad_account_id: int
) -> AdAccount | None:
    """Кабинет с блокировкой строки на время обновления токена.

    `FOR NO KEY UPDATE`, а не `FOR UPDATE`: вызывающая транзакция могла уже вставить
    кампанию со ссылкой на этот кабинет, и полная блокировка ждала бы её вечно.
    """
    stmt = (
        select(AdAccount)
        .where(AdAccount.account_id == account_id, AdAccount.id == ad_account_id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def find_active_ad_account_by_external_id(
    session: AsyncSession, account_id: int, external_id: str
) -> AdAccount | None:
    """Активный кабинет с таким VK-id — защита от повторного добавления."""
    stmt = select(AdAccount).where(
        AdAccount.account_id == account_id,
        AdAccount.external_id == external_id,
        AdAccount.status == ACTIVE,
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def count_active_ad_accounts(session: AsyncSession, account_id: int) -> int:
    """Сколько активных кабинетов у тенанта (решает, нужен ли посев из `.env`)."""
    stmt = (
        select(func.count())
        .select_from(AdAccount)
        .where(AdAccount.account_id == account_id, AdAccount.status == ACTIVE)
    )
    return int((await session.execute(stmt)).scalar_one())


async def create_ad_account(
    session: AsyncSession,
    account_id: int,
    *,
    title: str,
    external_id: str,
    username: str | None,
    token_encrypted: str,
    refresh_encrypted: str | None,
    token_tail: str,
    advertiser_kind: str,
    advertiser_name: str | None = None,
    advertiser_inn: str | None = None,
    client_id: int | None = None,
    health: str = "healthy",
    balance_rub: str | None = None,
    oauth_client_id_encrypted: str | None = None,
    oauth_client_secret_encrypted: str | None = None,
    token_expires_at: datetime | None = None,
) -> AdAccount:
    """Завести кабинет. Токен приходит уже зашифрованным — сырой сюда не попадает.

    `client_id` — необязательная привязка к клиенту (spec 2026-08-25 §1.1):
    `None` заводит кабинет общим, доступным любому клиенту.
    """
    row = AdAccount(
        account_id=account_id,
        title=title,
        external_id=external_id,
        username=username,
        token_encrypted=token_encrypted,
        refresh_encrypted=refresh_encrypted,
        token_tail=token_tail,
        advertiser_kind=advertiser_kind,
        advertiser_name=advertiser_name,
        advertiser_inn=advertiser_inn,
        client_id=client_id,
        status=ACTIVE,
        health=health,
        health_checked_at=datetime.now(UTC),
        balance_rub=balance_rub,
        oauth_client_id_encrypted=oauth_client_id_encrypted,
        oauth_client_secret_encrypted=oauth_client_secret_encrypted,
        token_expires_at=token_expires_at,
    )
    session.add(row)
    await session.flush()
    return row


async def set_ad_account_health(
    session: AsyncSession,
    account_id: int,
    ad_account_id: int,
    health: str,
    *,
    error: str | None = None,
    balance_rub: str | None = None,
) -> AdAccount | None:
    """Записать результат health-check. `None` — нет такого кабинета у тенанта."""
    row = await get_ad_account(session, account_id, ad_account_id)
    if row is None:
        return None
    row.health = health
    row.health_error = error
    row.health_checked_at = datetime.now(UTC)
    if balance_rub is not None:
        row.balance_rub = balance_rub
    await session.flush()
    return row


async def set_ad_account_tokens(
    session: AsyncSession,
    account_id: int,
    ad_account_id: int,
    *,
    token_encrypted: str,
    refresh_encrypted: str | None,
    token_tail: str,
    token_expires_at: datetime | None = None,
) -> AdAccount | None:
    """Заменить токен кабинета после обновления по refresh-токену (B3, план
    2026-08-25-agency-cabinets.md). `None` — нет такого кабинета у тенанта.

    Здоровье кабинета здесь не трогаем — решает вызывающий код
    (`services.ad_accounts.refresh_account_token`), он же и пишет его отдельным
    вызовом `set_ad_account_health`.
    """
    row = await get_ad_account(session, account_id, ad_account_id)
    if row is None:
        return None
    row.token_encrypted = token_encrypted
    row.refresh_encrypted = refresh_encrypted
    row.token_tail = token_tail
    row.token_expires_at = token_expires_at
    await session.flush()
    return row


async def set_ad_account_oauth_pair(
    session: AsyncSession,
    account_id: int,
    ad_account_id: int,
    *,
    oauth_client_id_encrypted: str | None,
    oauth_client_secret_encrypted: str | None,
) -> AdAccount | None:
    """Сохранить собственную пару ключей кабинета (уже зашифрованную)."""
    row = await get_ad_account(session, account_id, ad_account_id)
    if row is None:
        return None
    row.oauth_client_id_encrypted = oauth_client_id_encrypted
    row.oauth_client_secret_encrypted = oauth_client_secret_encrypted
    await session.flush()
    return row


async def archive_ad_account(
    session: AsyncSession, account_id: int, ad_account_id: int
) -> AdAccount | None:
    """Мягкое удаление: убрать из выбора и БЕЗВОЗВРАТНО затереть все секреты.

    Строка остаётся, чтобы у прошлых кампаний сохранилась связь «где запускали».
    Повторная архивация безопасна (идемпотентна).
    """
    row = await get_ad_account(session, account_id, ad_account_id)
    if row is None:
        return None
    row.status = ARCHIVED
    row.token_encrypted = None
    row.refresh_encrypted = None
    row.oauth_client_id_encrypted = None
    row.oauth_client_secret_encrypted = None
    row.token_expires_at = None
    row.health = "unknown"
    row.health_error = None
    if row.archived_at is None:
        row.archived_at = datetime.now(UTC)
    await session.flush()
    return row


async def rename_ad_account(
    session: AsyncSession, account_id: int, ad_account_id: int, title: str
) -> AdAccount | None:
    """Переименовать кабинет (название из VK — лишь значение по умолчанию)."""
    row = await get_ad_account(session, account_id, ad_account_id)
    if row is None:
        return None
    row.title = title
    await session.flush()
    return row


async def list_ad_accounts_for_client(
    session: AsyncSession, account_id: int, client_id: int
) -> Sequence[AdAccount]:
    """Активные кабинеты тенанта, пригодные клиенту (spec 2026-08-25 §1.1).

    Пустая привязка — общий кабинет оператора, подходит любому клиенту (текущее
    поведение); заполненная — виден только своему. `account_id` — обязательный
    скоуп тенанта, как и во всех остальных выборках этого файла.
    """
    stmt = (
        select(AdAccount)
        .where(
            AdAccount.account_id == account_id,
            AdAccount.status == ACTIVE,
            or_(AdAccount.client_id.is_(None), AdAccount.client_id == client_id),
        )
        .order_by(AdAccount.id.desc())
    )
    return list((await session.execute(stmt)).scalars().all())


async def set_ad_account_client(
    session: AsyncSession, account_id: int, ad_account_id: int, client_id: int | None
) -> AdAccount | None:
    """Изменить привязку кабинета к клиенту. `client_id=None` делает его снова общим."""
    row = await get_ad_account(session, account_id, ad_account_id)
    if row is None:
        return None
    row.client_id = client_id
    await session.flush()
    return row


# --- Банковские реквизиты клиента (ClientBankDetails, spec 2026-09-19 §E) -----


async def get_bank_details(
    session: AsyncSession, account_id: int, client_id: int
) -> ClientBankDetails | None:
    """Сохранённые реквизиты клиента тенанта. `None` — ещё не заполнены."""
    stmt = select(ClientBankDetails).where(
        ClientBankDetails.account_id == account_id, ClientBankDetails.client_id == client_id
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def upsert_bank_details(
    session: AsyncSession,
    account_id: int,
    client_id: int,
    *,
    payer_name: str,
    bank_name: str,
    bik: str,
    settlement_account: str,
    correspondent_account: str,
) -> ClientBankDetails:
    """Создать реквизиты клиента или заменить существующие (одна запись на клиента)."""
    row = await get_bank_details(session, account_id, client_id)
    if row is None:
        row = ClientBankDetails(account_id=account_id, client_id=client_id)
        session.add(row)
    row.payer_name = payer_name
    row.bank_name = bank_name
    row.bik = bik
    row.settlement_account = settlement_account
    row.correspondent_account = correspondent_account
    await session.flush()
    return row


# --- Настройки тенанта (IntegrationConfig, spec 2027-01-02 §4) ---------------


async def find_integration_config(
    session: AsyncSession, account_id: int
) -> IntegrationConfig | None:
    stmt = select(IntegrationConfig).where(IntegrationConfig.account_id == account_id)
    return (await session.execute(stmt)).scalar_one_or_none()
