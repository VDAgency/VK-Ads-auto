"""Выборки и массовые правки по клиентам: список, связи, объединение, удаление.

Функции только двигают строки внутри транзакции вызывающего (без commit). Что можно и
чего нельзя, решает `services/clients.py`.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import cast

from sqlalchemy import (
    ColumnElement,
    CursorResult,
    and_,
    delete,
    exists,
    func,
    or_,
    select,
    update,
)
from sqlalchemy.ext.asyncio import AsyncSession

from db.models import (
    AdAccount,
    Brief,
    BriefInvite,
    Cabinet,
    Campaign,
    Client,
    ClientBankDetails,
    ClientMaterial,
    ClientNotification,
    Creative,
    Discount,
    KeyRequest,
    Referral,
    Stat,
)

RUNNING_STATUSES = ("launched", "moderation")

# Таблицы, где клиент записан просто ссылкой: при объединении она переписывается.
# Остальные ссылки на `client` разбираются отдельно в `move_client_rows`.
_PLAIN_LINKS = (
    AdAccount,
    Brief,
    BriefInvite,
    Cabinet,
    Campaign,
    ClientMaterial,
    Discount,
    KeyRequest,
)


async def lock_client(
    session: AsyncSession,
    account_id: int,
    client_id: int,
    *,
    allow_links: bool = False,
    skip_locked: bool = False,
) -> Client | None:
    """Клиент с блокировкой строки; данные перечитываются. SQLite блокировку игнорирует.

    `allow_links` — другие транзакции могут тем временем добавлять строки со ссылкой на
    клиента (кампании, анкеты). Без этого загрузка файла и запуск рекламы ждали бы друг
    друга, и база оборвала бы запуск уже после создания кампании в VK. Удалению и
    объединению нужна полная блокировка.
    `skip_locked` — не ждать: занятого другим запросом не возвращаем.
    """
    stmt = (
        select(Client)
        .where(Client.account_id == account_id, Client.id == client_id)
        .with_for_update(key_share=allow_links, skip_locked=skip_locked)
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def list_marked_duplicates(
    session: AsyncSession, account_id: int, client_id: int
) -> list[int]:
    """Клиенты с пометкой «возможный дубль» этого клиента."""
    stmt = select(Client.id).where(
        Client.account_id == account_id, Client.possible_duplicate_of_id == client_id
    )
    return list((await session.execute(stmt)).scalars())


async def find_client_by_phone_or_telegram(
    session: AsyncSession,
    account_id: int,
    phone: str | None,
    telegram: str | None,
    *,
    exclude_id: int | None = None,
) -> Client | None:
    """Самый ранний клиент с тем же телефоном или Telegram: кандидат в дубли."""
    conditions: list[ColumnElement[bool]] = []
    if phone:
        conditions.append(Client.phone == phone)
    if telegram:
        conditions.append(func.lower(Client.telegram) == telegram.lower())
    if not conditions:
        return None
    stmt = select(Client).where(Client.account_id == account_id, or_(*conditions))
    if exclude_id is not None:
        stmt = stmt.where(Client.id != exclude_id)
    return (await session.execute(stmt.order_by(Client.id).limit(1))).scalar_one_or_none()


async def search_clients(
    session: AsyncSession,
    account_id: int,
    *,
    status: str,
    query: str = "",
    phone_digits: str = "",
    limit: int | None = None,
    offset: int = 0,
) -> tuple[list[Client], int]:
    """Страница клиентов (свежие первыми) и сколько их всего под фильтром.

    `status`: `active` | `archived` | `duplicates` (пометка «возможный дубль», без архива).
    `phone_digits` — цифры из запроса, если он похож на телефон.
    """
    conditions = [Client.account_id == account_id]
    conditions.append(
        Client.archived_at.is_not(None) if status == "archived" else Client.archived_at.is_(None)
    )
    if status == "duplicates":
        conditions.append(Client.possible_duplicate_of_id.is_not(None))
    if query:
        matches = [
            column.icontains(query, autoescape=True)
            for column in (Client.full_name, Client.email, Client.phone, Client.telegram)
        ]
        if phone_digits:
            matches.append(Client.phone.contains(phone_digits, autoescape=True))
        conditions.append(or_(*matches))
    total = (
        await session.execute(select(func.count()).select_from(Client).where(*conditions))
    ).scalar_one()
    stmt = select(Client).where(*conditions).order_by(Client.id.desc()).offset(offset)
    if limit is not None:
        stmt = stmt.limit(limit)
    return list((await session.execute(stmt)).scalars().all()), int(total)


async def list_own_ad_accounts(
    session: AsyncSession, account_id: int, client_ids: Sequence[int]
) -> list[AdAccount]:
    """Активные рекламные кабинеты, закреплённые за этими клиентами (общие не входят)."""
    stmt = (
        select(AdAccount)
        .where(
            AdAccount.account_id == account_id,
            AdAccount.status == "active",
            AdAccount.client_id.in_(client_ids),
        )
        .order_by(AdAccount.id.desc())
    )
    return list((await session.execute(stmt)).scalars().all())


async def claim_login_link(
    session: AsyncSession, account_id: int, client_id: int, now: datetime, not_after: datetime
) -> bool:
    """Занять право отправить письмо со ссылкой. False — недавно уже отправляли.

    Одним UPDATE: два одновременных запроса не должны отправить два письма.
    """
    stmt = (
        update(Client)
        .where(
            Client.account_id == account_id,
            Client.id == client_id,
            or_(Client.login_link_sent_at.is_(None), Client.login_link_sent_at <= not_after),
        )
        .values(login_link_sent_at=now)
        .execution_options(synchronize_session=False)
    )
    result = cast(CursorResult[tuple[int, ...]], await session.execute(stmt))
    return bool(result.rowcount)


def _campaigns_of(account_id: int, client_id: int) -> ColumnElement[bool]:
    """Кампании клиента: у старых строк `client_id` пуст, но есть анкета."""
    briefs = select(Brief.id).where(Brief.account_id == account_id, Brief.client_id == client_id)
    return and_(
        Campaign.account_id == account_id,
        or_(Campaign.client_id == client_id, Campaign.brief_id.in_(briefs)),
    )


async def search_campaigns(
    session: AsyncSession,
    account_id: int,
    *,
    client_id: int | None = None,
    statuses: Sequence[str] | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> tuple[list[Campaign], int]:
    """Страница кампаний (свежие первыми) и сколько их всего под фильтром."""
    conditions = [Campaign.account_id == account_id]
    if client_id is not None:
        conditions.append(_campaigns_of(account_id, client_id))
    if statuses:
        conditions.append(Campaign.status.in_(statuses))
    total = (
        await session.execute(select(func.count()).select_from(Campaign).where(*conditions))
    ).scalar_one()
    stmt = select(Campaign).where(*conditions).order_by(Campaign.id.desc()).offset(offset)
    if limit is not None:
        stmt = stmt.limit(limit)
    return list((await session.execute(stmt)).scalars().all()), int(total)


async def list_ad_objects(
    session: AsyncSession, account_id: int
) -> list[tuple[int | None, str, str | None]]:
    """Что рекламируют анкеты тенанта: клиент, ссылка, числовой id сообщества."""
    stmt = select(
        Brief.client_id, Brief.payload, Brief.object_numeric_id, Brief.object_resolved_kind
    ).where(Brief.account_id == account_id)
    return [
        (
            client_id,
            payload.get("object_url") or "",
            str(number) if number and kind == "community" else None,
        )
        for client_id, payload, number, kind in (await session.execute(stmt)).all()
    ]


async def has_running_campaign(session: AsyncSession, account_id: int, client_id: int) -> bool:
    stmt = select(
        exists().where(_campaigns_of(account_id, client_id), Campaign.status.in_(RUNNING_STATUSES))
    )
    return bool((await session.execute(stmt)).scalar_one())


async def move_client_rows(
    session: AsyncSession, account_id: int, *, source_id: int, target_id: int
) -> None:
    """Перевесить всё с одного клиента на другого и удалить первого."""
    source = (
        await session.execute(
            select(Client).where(Client.account_id == account_id, Client.id == source_id)
        )
    ).scalar_one()
    # Контакты дубля дальше нигде не хранятся: без привязки эти приглашения не нашло бы
    # полное удаление основного клиента.
    await session.execute(
        update(BriefInvite)
        .where(_unbound_invites(account_id, source))
        .values(client_id=target_id)
        .execution_options(synchronize_session=False)
    )
    sent = select(ClientNotification.kind, ClientNotification.entity_id).where(
        ClientNotification.account_id == account_id, ClientNotification.client_id == target_id
    )
    for kind, entity_id in (await session.execute(sent)).all():
        await session.execute(
            delete(ClientNotification).where(
                ClientNotification.account_id == account_id,
                ClientNotification.client_id == source_id,
                ClientNotification.kind == kind,
                ClientNotification.entity_id == entity_id,
            )
        )
    has_bank_details = select(
        exists().where(
            ClientBankDetails.account_id == account_id, ClientBankDetails.client_id == target_id
        )
    )
    if (await session.execute(has_bank_details)).scalar_one():
        await session.execute(
            delete(ClientBankDetails).where(
                ClientBankDetails.account_id == account_id,
                ClientBankDetails.client_id == source_id,
            )
        )
    for model in (*_PLAIN_LINKS, ClientNotification, ClientBankDetails):
        await session.execute(
            update(model)
            .where(model.account_id == account_id, model.client_id == source_id)
            .values(client_id=target_id)
        )
    for column in (Referral.referrer_client_id, Referral.referred_client_id):
        await session.execute(
            update(Referral)
            .where(Referral.account_id == account_id, column == source_id)
            .values({column: target_id})
        )
    self_referral = and_(
        Referral.account_id == account_id,
        Referral.referrer_client_id == target_id,
        Referral.referred_client_id == target_id,
    )
    # Скидку начисляют в одной транзакции с рефералом, поэтому время создания у них общее.
    # Уже применённую не отбираем.
    await session.execute(
        delete(Discount)
        .where(
            Discount.account_id == account_id,
            Discount.client_id == target_id,
            Discount.status == "pending",
            Discount.created_at.in_(select(Referral.created_at).where(self_referral)),
        )
        .execution_options(synchronize_session=False)
    )
    await session.execute(delete(Referral).where(self_referral))
    await _repoint_duplicates(session, account_id, source_id, target_id)
    await _delete_client_row(session, account_id, source_id)


def _unbound_invites(account_id: int, client: Client) -> ColumnElement[bool]:
    """Приглашения без привязки, отправленные на контакты клиента."""
    contacts = [value.lower() for value in (client.email, client.phone, client.telegram) if value]
    return and_(
        BriefInvite.account_id == account_id,
        BriefInvite.client_id.is_(None),
        func.lower(BriefInvite.contact_value).in_(contacts),
    )


async def _repoint_duplicates(
    session: AsyncSession, account_id: int, client_id: int, new_id: int | None
) -> None:
    """Пометки «дубль этого клиента» перевести на другого; сам на себя не указывает."""
    marked = and_(Client.account_id == account_id, Client.possible_duplicate_of_id == client_id)
    if new_id is not None:
        await session.execute(
            update(Client)
            .where(marked, Client.id != new_id)
            .values(possible_duplicate_of_id=new_id)
        )
    await session.execute(update(Client).where(marked).values(possible_duplicate_of_id=None))


async def _delete_client_row(session: AsyncSession, account_id: int, client_id: int) -> None:
    await session.execute(
        delete(Client).where(Client.account_id == account_id, Client.id == client_id)
    )


async def delete_client_rows(session: AsyncSession, account_id: int, client: Client) -> list[str]:
    """Удалить клиента и всё его во всех таблицах. Возвращает пути файлов на диске.

    Порядок задан внешними ключами: сначала строки, которые ссылаются, потом их цели.
    """
    client_id = client.id
    brief_ids = list(
        (
            await session.execute(
                select(Brief.id).where(Brief.account_id == account_id, Brief.client_id == client_id)
            )
        ).scalars()
    )
    creatives = and_(Creative.account_id == account_id, Creative.brief_id.in_(brief_ids))
    materials = and_(ClientMaterial.account_id == account_id, ClientMaterial.client_id == client_id)
    paths = {
        *(await session.execute(select(Creative.file_path).where(creatives))).scalars(),
        *(await session.execute(select(ClientMaterial.file_path).where(materials))).scalars(),
    }

    await _delete_stats(session, account_id, client_id)
    await session.execute(
        delete(KeyRequest).where(
            KeyRequest.account_id == account_id,
            or_(KeyRequest.client_id == client_id, KeyRequest.brief_id.in_(brief_ids)),
        )
    )
    await session.execute(
        delete(Campaign)
        .where(_campaigns_of(account_id, client_id))
        .execution_options(synchronize_session=False)
    )
    await session.execute(delete(Creative).where(creatives))
    await session.execute(delete(ClientMaterial).where(materials))
    for model in (ClientNotification, ClientBankDetails, Discount, Cabinet):
        await session.execute(
            delete(model).where(model.account_id == account_id, model.client_id == client_id)
        )
    await session.execute(
        delete(Referral).where(
            Referral.account_id == account_id,
            or_(Referral.referrer_client_id == client_id, Referral.referred_client_id == client_id),
        )
    )
    await _delete_ad_accounts(session, account_id, client_id)
    await _delete_briefs_and_invites(session, account_id, client, brief_ids)
    await _repoint_duplicates(session, account_id, client_id, None)
    await _delete_client_row(session, account_id, client_id)
    return sorted(path for path in paths if path)


async def _delete_stats(session: AsyncSession, account_id: int, client_id: int) -> None:
    """Срезы кампаний клиента. Номер заглушки бывает общим с чужой кампанией: его оставляем."""
    own = _campaigns_of(account_id, client_id)
    own_ids = set((await session.execute(select(Campaign.external_id).where(own))).scalars().all())
    foreign_ids = set(
        (
            await session.execute(
                select(Campaign.external_id).where(
                    Campaign.account_id == account_id,
                    Campaign.external_id.in_([value for value in own_ids if value]),
                    Campaign.id.not_in(select(Campaign.id).where(own)),
                )
            )
        )
        .scalars()
        .all()
    )
    await session.execute(
        delete(Stat).where(
            Stat.account_id == account_id,
            Stat.campaign_id.in_([value for value in own_ids - foreign_ids if value]),
        )
    )


async def _delete_ad_accounts(session: AsyncSession, account_id: int, client_id: int) -> None:
    """Рекламные кабинеты клиента.

    Кабинет мог раньше быть общим, и на него ссылаются кампании других клиентов. Такую
    строку удалить нельзя: стираем из неё всё о клиенте и ключи.
    """
    rows = (
        (
            await session.execute(
                select(AdAccount).where(
                    AdAccount.account_id == account_id, AdAccount.client_id == client_id
                )
            )
        )
        .scalars()
        .all()
    )
    for row in rows:
        used = select(
            or_(
                exists().where(Campaign.ad_account_id == row.id),
                exists().where(KeyRequest.ad_account_id == row.id),
            )
        )
        if not (await session.execute(used)).scalar_one():
            await session.delete(row)
            continue
        row.client_id = None
        row.status = "archived"
        row.title = row.external_id
        row.username = None
        row.advertiser_name = None
        row.advertiser_inn = None
        row.token_encrypted = None
        row.refresh_encrypted = None
        row.oauth_client_id_encrypted = None
        row.oauth_client_secret_encrypted = None
    await session.flush()


async def _delete_briefs_and_invites(
    session: AsyncSession, account_id: int, client: Client, brief_ids: Sequence[int]
) -> None:
    """Анкеты и приглашения, включая непривязанные приглашения на контакты клиента."""
    invite_ids = select(Brief.invite_id).where(
        Brief.account_id == account_id, Brief.id.in_(brief_ids), Brief.invite_id.is_not(None)
    )
    used_by_brief = list((await session.execute(invite_ids)).scalars().all())
    await session.execute(
        delete(Brief).where(Brief.account_id == account_id, Brief.id.in_(brief_ids))
    )
    await session.execute(
        delete(BriefInvite)
        .where(
            BriefInvite.account_id == account_id,
            or_(
                BriefInvite.client_id == client.id,
                BriefInvite.id.in_(used_by_brief),
                _unbound_invites(account_id, client),
            ),
            # Приглашение, по которому пришла анкета другого клиента, принадлежит ему.
            BriefInvite.id.not_in(
                select(Brief.invite_id).where(
                    Brief.account_id == account_id, Brief.invite_id.is_not(None)
                )
            ),
        )
        .execution_options(synchronize_session=False)
    )
