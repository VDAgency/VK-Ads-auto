"""Приём брифа: валидация → привязка к клиенту → запись в БД.

Бизнес-логика приёма живёт здесь (headless-ядро), а не в роутере/боте. Источник
(`web` — наша форма, `bot` — пересылка из бота) на логику не влияет.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

from config.settings import get_settings
from db.clients import find_client_by_phone_or_telegram, lock_client
from db.contacts import normalize_email
from db.models import Brief, BriefInvite, Client
from db.repositories import (
    create_client,
    find_brief_invite_by_token,
    find_client_by_email,
    get_client,
    mark_invite_received_if_sent,
)
from sqlalchemy.exc import IntegrityError, InvalidRequestError
from sqlalchemy.ext.asyncio import AsyncSession

from services.brief_parser import (
    BriefValidationError,
    BriefVariant,
    ParsedBrief,
    parse_brief,
)
from services.client_access import can_log_in, reset_unconfirmed_access
from services.client_errors import ClientError
from services.client_notify import BRIEF_RECEIVED, record
from services.clients import normalize_tax_id
from services.daily_digest import MOSCOW_TZ
from services.notifier import NotifyButton, notify_operator, notify_operator_brief_received
from services.referral import referral_notification, register_referral, resolve_ref_code

# Анкету заполнил сам оператор.
OPERATOR_SOURCE = "operator"


class InviteTokenError(Exception):
    """Токен инвайта не найден или инвайт неактивен.

    `code`: `not_found` (нет такого токена) | `inactive` (инвайт не в статусе,
    допускающем приём — например, уже received или superseded).
    """

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


async def _maybe_register_referral(
    session: AsyncSession, account_id: int, ref_code: str, referred: Client
) -> tuple[str, str, int] | None:
    """Если реф-код валиден и реферер существует — зафиксировать реферал + скидку.

    Возвращает `(имя реферера, имя приведённого, %)` для уведомления оператору
    (шлётся после commit), либо None, если реферал не зарегистрирован.
    """
    referrer_id = resolve_ref_code(ref_code, get_settings().secret_key.get_secret_value())
    if referrer_id is None or referrer_id == referred.id:
        return None
    referrer = await get_client(session, account_id, referrer_id)
    if referrer is None:
        return None
    # Месяц скидки видит клиент: считаем по Москве, сервер живёт по UTC.
    month = datetime.now(UTC).astimezone(MOSCOW_TZ).strftime("%Y-%m")
    discount = await register_referral(session, account_id, referrer_id, referred.id, month=month)
    if discount is None:
        return None
    return (referrer.full_name or "клиент", referred.full_name or "клиент", discount.percent)


@dataclass(slots=True)
class _Owner:
    """Чья это анкета и что из этого следует."""

    client: Client
    is_new: bool = False
    # Можно ли отдать ссылку на вход прямо в ответе (spec §5).
    link_in_response: bool = False
    # Существующий клиент, с которым совпали контакты.
    duplicate: Client | None = None


async def _attach_to_known(
    session: AsyncSession,
    account_id: int,
    client: Client,
    parsed: ParsedBrief,
    email: str | None,
    email_owner: Client | None,
) -> _Owner:
    """Анкета заранее известного клиента: дополняем пустое в карточке."""
    contact = parsed.contact
    first_contact = not client.email and not client.password_hash
    if not client.email and email and email_owner is None:
        try:
            async with session.begin_nested():
                client.email = email
        except IntegrityError:
            # Параллельная анкета заняла эту почту между поиском и записью.
            await session.refresh(client)
            email_owner = await find_client_by_email(session, account_id, email)
    owner = _Owner(client, link_in_response=first_contact)
    client.full_name = client.full_name or parsed.full_name
    client.tax_id = client.tax_id or _tax_id(parsed)
    if not client.email:
        # Почта чужая (У12): анкету берём, адрес не сохраняем, решает оператор.
        owner.duplicate = email_owner
    new_phone = contact.phone if not client.phone else None
    new_telegram = contact.telegram if not client.telegram else None
    client.phone = client.phone or contact.phone
    client.telegram = client.telegram or contact.telegram
    if owner.duplicate is None:
        owner.duplicate = await find_client_by_phone_or_telegram(
            session, account_id, new_phone, new_telegram, exclude_id=client.id
        )
    return owner


def _tax_id(parsed: ParsedBrief) -> str | None:
    """ИНН для карточки. Непохожее на ИНН остаётся только в самой анкете."""
    try:
        return normalize_tax_id(parsed.tax_id)
    except ClientError:
        return None


async def _resolve_owner(
    session: AsyncSession,
    account_id: int,
    parsed: ParsedBrief,
    email: str | None,
    known: Client | None,
) -> _Owner:
    """Порядок из spec §5: известный клиент → совпала почта → новый (возможный дубль)."""
    email_owner = await find_client_by_email(session, account_id, email) if email else None
    if known is not None:
        return await _attach_to_known(session, account_id, known, parsed, email, email_owner)
    if email_owner is not None:
        return _Owner(email_owner)
    contact = parsed.contact
    # Телефон и Telegram в анкету может вписать кто угодно, поэтому по ним чужую
    # карточку не открываем, а только подсказываем оператору.
    duplicate = await find_client_by_phone_or_telegram(
        session, account_id, contact.phone, contact.telegram
    )
    try:
        async with session.begin_nested():
            client = await create_client(
                session,
                account_id,
                full_name=parsed.full_name,
                email=email,
                phone=contact.phone,
                telegram=contact.telegram,
            )
    except IntegrityError:
        # Параллельная анкета с той же почтой успела раньше: это тот же клиент.
        email_owner = await find_client_by_email(session, account_id, email) if email else None
        if email_owner is None:
            raise
        return _Owner(email_owner)
    client.tax_id = _tax_id(parsed)
    return _Owner(client, is_new=True, link_in_response=True, duplicate=duplicate)


def _ensure_fits_card(parsed: ParsedBrief) -> None:
    """Контакты должны поместиться в колонки карточки, иначе PostgreSQL ответит ошибкой."""
    values = {
        "full_name": (parsed.full_name, Client.full_name),
        "email": (parsed.contact.email, Client.email),
        "telegram": (parsed.contact.telegram, Client.telegram),
    }
    too_long = [
        name
        for name, (value, column) in values.items()
        if len(value or "") > column.property.columns[0].type.length
    ]
    if too_long:
        raise BriefValidationError(too_long, too_long=too_long)


async def _find_invite(session: AsyncSession, account_id: int, token: str) -> BriefInvite:
    invite = await find_brief_invite_by_token(session, account_id, token)
    if invite is None:
        raise InviteTokenError("not_found")
    if invite.status not in ("sent", "failed"):
        # received (двойной сабмит) / superseded / pending (не доставлялся) — не принимаем.
        raise InviteTokenError("inactive")
    return invite


async def _lock_people(
    session: AsyncSession,
    account_id: int,
    parsed: ParsedBrief,
    email: str | None,
    invite: BriefInvite | None,
    client_id: int | None,
) -> tuple[Client | None, set[int]]:
    """Заблокировать всех, кого анкета может задеть: владельца, хозяина почты, дубль.

    Ответ: заранее известный клиент (`client_id` либо из приглашения) и id всех
    заблокированных. Берём их по возрастанию id и раньше приглашения, как и объединение.
    Кому достанется анкета, решает `_resolve_owner`: он ищет заново, уже под блокировкой.
    """
    contact = parsed.contact
    while True:
        known_id = client_id
        if known_id is None and invite is not None:
            known_id = invite.client_id
        known = await get_client(session, account_id, known_id) if known_id is not None else None
        email_owner = await find_client_by_email(session, account_id, email) if email else None
        duplicate = await find_client_by_phone_or_telegram(
            session,
            account_id,
            contact.phone if known is None or not known.phone else None,
            contact.telegram if known is None or not known.telegram else None,
            exclude_id=known_id,
        )
        wanted = {person.id for person in (email_owner, duplicate) if person is not None}
        if known_id is not None:
            wanted.add(known_id)
        locked: dict[int, Client] = {}
        for person_id in sorted(wanted):
            person = await lock_client(session, account_id, person_id)
            if person is not None:
                locked[person_id] = person
        if known_id is None or known_id in locked:
            return (locked[known_id] if known_id is not None else None), set(locked)
        if client_id is not None or invite is None:
            raise ClientError("client_not_found")
        # Клиента приглашения объединили с другим или удалили. Отпускаем остальных и
        # начинаем заново: иначе порядок блокировок нарушится. Ничего ещё не записано.
        await session.rollback()
        try:
            await session.refresh(invite)
        except InvalidRequestError as exc:
            # Удалён насовсем вместе с приглашением.
            raise InviteTokenError("not_found") from exc
        if invite.client_id == known_id:
            raise InviteTokenError("not_found")


async def intake_brief(
    session: AsyncSession,
    account_id: int,
    variant: BriefVariant,
    payload: Mapping[str, str],
    source: str = "web",
    ref_code: str | None = None,
    token: str | None = None,
    client_id: int | None = None,
) -> tuple[Brief, bool]:
    """Принять бриф: разобрать, привязать/создать клиента, сохранить. Коммитит сама.

    Второй элемент ответа — можно ли вернуть ссылку на вход прямо в ответе формы. Да,
    только если клиент создан этой анкетой либо приглашён и до неё не имел ни почты, ни
    пароля. Совпавший контакт не доказывает, что анкету прислал сам клиент, поэтому
    остальным ссылка уходит только письмом на почту из карточки, вместе с уведомлением
    «анкета получена». Здесь оно лишь записывается, отправка после ответа
    (`services/client_notify.py`).

    `client_id` — анкету заполняет оператор или вошедший клиент: владелец известен, пароль
    не сбрасывается. `source="operator"` ещё и никого не уведомляет: анкету заполнил сам
    оператор. Нет такого клиента или он в архиве — `ClientError`.

    Бросает `BriefValidationError`, если не хватает обязательных полей — включая
    ИНН (`require_tax_id=True`, решение 2026-08-25): без него клиенту не завести
    рекламный кабинет. Это касается только приёма НОВОГО брифа; уже сохранённые
    брифы без ИНН по-прежнему разбираются при запуске кампании
    (`services/launch_service.py` зовёт `parse_brief` без этого флага).
    Если клиент новый и пришёл по реф-коду — фиксируем реферал и скидку рефереру.

    Если передан `token` — форма пришла по нашему инвайту: находим инвайт, проверяем
    активность (бросаем `InviteTokenError` при not_found/inactive), связываем бриф с
    инвайтом, атомарно метим инвайт `received` и уведомляем оператора.
    """
    invite = await _find_invite(session, account_id, token) if token is not None else None
    parsed = parse_brief(payload, variant, require_tax_id=True)
    email = normalize_email(parsed.contact.email or "") or None
    _ensure_fits_card(parsed)
    known, locked = await _lock_people(session, account_id, parsed, email, invite, client_id)
    if client_id is not None and known is not None and known.archived_at is not None:
        raise ClientError("client_archived")
    if invite is not None and not await mark_invite_received_if_sent(
        session, account_id, invite.id, contact_name=parsed.full_name
    ):
        # Одна ссылка — одна анкета: параллельная отправка успела раньше.
        raise InviteTokenError("inactive")

    is_public = client_id is None
    email_before = normalize_email(known.email or "") if known is not None else None
    owner = await _resolve_owner(session, account_id, parsed, email, known)
    client = owner.client
    duplicate = owner.duplicate
    # Совпавшего в последний момент ещё не блокировали, и ждать его уже нельзя: нарушится
    # порядок. Занят, значит его как раз объединяют: оператору сообщим, пометки не будет.
    if duplicate is not None and (
        duplicate.id in locked
        or await lock_client(session, account_id, duplicate.id, skip_locked=True) is not None
    ):
        client.possible_duplicate_of_id = duplicate.id
    used_own_email = not owner.is_new and email is not None and email_before in (None, email)
    if is_public and used_own_email:
        # Перечитываем под блокировкой: `None` поверх устаревшего `None` SQLAlchemy не
        # запишет, и только что привязанный Telegram остался бы.
        await session.flush()
        client = await lock_client(session, account_id, client.id) or client
        if client.email_confirmed_at is None:
            reset_unconfirmed_access(client, datetime.now(UTC))

    referral_info: tuple[str, str, int] | None = None
    # Совпал телефон или Telegram — скорее всего это уже известный человек: скидку за
    # него не начисляем, иначе её можно получить, приведя самого себя с другой почтой.
    if ref_code and owner.is_new and owner.duplicate is None:
        referral_info = await _maybe_register_referral(session, account_id, ref_code, client)

    brief = Brief(
        account_id=account_id,
        client_id=client.id,
        variant=variant.value,
        status="received",
        source=source,
        payload=dict(payload),
        invite_id=invite.id if invite is not None else None,
    )
    session.add(brief)
    await session.flush()
    if source != OPERATOR_SOURCE:
        await record(session, client, BRIEF_RECEIVED, brief.id, letter=is_public)

    await session.commit()
    await session.refresh(brief)

    # Уведомления оператору — после commit (внешние side-effects, не в транзакции).
    if source != OPERATOR_SOURCE:
        await _notify_operator(parsed, variant, owner, brief.id)
    # Реферал — отдельное уведомление «X привёл Y, скидка Z%» (Фаза 10).
    if referral_info is not None:
        referrer_name, referred_name, percent = referral_info
        await notify_operator(
            referral_notification(referrer_name, referred_name, percent),
            [_client_button(client)],
        )

    link_in_response = is_public and owner.link_in_response and can_log_in(client)
    return brief, link_in_response


def _client_button(client: Client) -> NotifyButton:
    return NotifyButton("👤 Открыть клиента", "client", client.id)


async def _notify_operator(
    parsed: ParsedBrief, variant: BriefVariant, owner: _Owner, brief_id: int
) -> None:
    """Новая анкета и то, что по ней должен решить оператор."""
    contact = parsed.contact
    name = parsed.full_name or contact.telegram or "клиент"
    await notify_operator_brief_received(
        client_name=name,
        variant=variant.value,
        contact_value=contact.email or contact.phone or contact.telegram,
        brief_id=brief_id,
    )
    if owner.duplicate is not None:
        other = owner.duplicate.full_name or "без имени"
        await notify_operator(
            f"⚠️ Возможный дубль: контакты из анкеты клиента «{name}» совпали с карточкой "
            f"«{other}». Проверьте в разделе «Клиенты»: объедините карточки или отметьте, "
            "что это разные люди.",
            [_client_button(owner.client)],
        )
    if owner.client.archived_at is not None:
        await notify_operator(
            f"📦 Анкету прислал клиент из архива: «{name}». Чтобы продолжить работу, "
            "верните его из архива в разделе «Клиенты».",
            [_client_button(owner.client)],
        )
