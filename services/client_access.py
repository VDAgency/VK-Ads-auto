"""Вход клиента в личный кабинет: ссылки, подтверждение почты, закрытый доступ.

Две разные ссылки (spec 2027-01-02 У2). Из письма: доказывает, что почта принадлежит
вошедшему. Из ответа анкеты: пускает, но почту не подтверждает, ведь в анкету можно
вписать чужой адрес.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from config.settings import get_settings
from db.clients import claim_login_link, lock_client
from db.models import Client
from sqlalchemy.ext.asyncio import AsyncSession

from services.auth_magiclink import (
    email_token_issued_at,
    generate_email_token,
    generate_token,
    verify_token,
)
from services.cabinet_email import send_login_link

LOGIN_LINK_TTL_SECONDS = 24 * 3600
LOGIN_LINK_INTERVAL = timedelta(minutes=10)
# Время выпуска в токенах хранится в секундах: граница со следующей секунды гасит и
# сессию, открытую в ту же секунду.
_TOKEN_PRECISION = timedelta(seconds=1)

CLOSED_MESSAGE = "Личный кабинет закрыт, напишите специалисту"


def can_log_in(client: Client) -> bool:
    """Архивный клиент не входит ни одним способом (У11). Зовёт каждый путь входа."""
    return client.archived_at is None


def _cabinet_url(token: str) -> str:
    return f"{get_settings().public_base_url}/cabinet.html?token={token}"


def response_login_link(client_id: int) -> str:
    """Ссылка для ответа анкеты. Почту не подтверждает."""
    secret = get_settings().secret_key.get_secret_value()
    return _cabinet_url(generate_token(client_id, secret, ttl_seconds=LOGIN_LINK_TTL_SECONDS))


async def send_client_login_link(session: AsyncSession, account_id: int, client: Client) -> bool:
    """Отправить ссылку на почту из карточки, не чаще раза в 10 минут. Коммитит сама.

    False — письмо не ушло: нет почты, клиент в архиве, недавно уже писали или почта
    не сработала. Вызывающий наружу эту разницу не показывает.
    """
    if not client.email or not can_log_in(client):
        return False
    now = datetime.now(UTC)
    if not await claim_login_link(session, account_id, client.id, now, now - LOGIN_LINK_INTERVAL):
        return False
    await session.commit()
    await session.refresh(client)
    secret = get_settings().secret_key.get_secret_value()
    token = generate_email_token(client.id, secret, ttl_seconds=LOGIN_LINK_TTL_SECONDS)
    sent = await send_login_link(client.email, _cabinet_url(token))
    if not sent:
        # Не ушло — не заставляем ждать десять минут до следующей попытки.
        client.login_link_sent_at = None
        await session.commit()
    return sent


def link_opens(client: Client, token: str, secret: str) -> bool:
    """Действует ли ссылка сейчас. У письма и у ссылки из ответа анкеты границы разные."""
    from_email = email_token_issued_at(token, secret, client.id) is not None
    boundary = client.links_valid_from if from_email else client.sessions_valid_from
    return verify_token(token, secret, valid_from=boundary) == client.id


def revoke_access(client: Client, now: datetime) -> None:
    """Погасить сессии, все ссылки и Telegram: через него вошли бы снова.

    Новое письмо после этого можно отправить сразу.
    """
    _forget_telegram(client)
    client.sessions_valid_from = now
    client.links_valid_from = now
    client.login_link_sent_at = None


def reset_unconfirmed_access(client: Client, now: datetime) -> None:
    """Пришла анкета с неподтверждённой почтой клиента: закрыть всё, что открыли до неё.

    Почту мог заранее вписать посторонний. Его пароль, Telegram, сессии и ссылка из
    ответа анкеты гаснут, дальше вход только по письму. Уже отправленное письмо
    продолжает работать: его мог получить только владелец почты. Иначе чужие анкеты
    гасили бы ссылку, по которой он ещё не успел войти.
    """
    _forget_password_and_telegram(client)
    client.sessions_valid_from = now + _TOKEN_PRECISION


def _forget_password_and_telegram(client: Client) -> None:
    client.password_hash = None
    client.password_set_at = None
    _forget_telegram(client)


def _forget_telegram(client: Client) -> None:
    client.telegram_user_id = None
    client.telegram_link_hash = None
    client.telegram_link_expires_at = None


async def confirm_email_by_link(
    session: AsyncSession, client: Client, token: str | None, *, has_session: bool
) -> None:
    """Отметить почту подтверждённой, если вошли по ссылке из письма. Коммитит сама.

    `has_session` — у вошедшего уже есть действующая сессия этого клиента, то есть пароль
    ставил он сам. Без неё пароль и Telegram мог привязать посторонний, вписавший чужую
    почту раньше владельца: они стираются. Сессии гаснут на момент подтверждения (в них
    могли войти и после отправки письма), ссылки — на момент выпуска этой ссылки, чтобы
    она сама осталась рабочей.
    """
    if token is None or client.email_confirmed_at is not None or not client.email:
        return
    # Строку прочитали раньше: пароль, Telegram или почта могли с тех пор измениться.
    locked = await lock_client(session, client.account_id, client.id)
    if locked is None or locked.email_confirmed_at is not None or not locked.email:
        return
    client = locked
    secret = get_settings().secret_key.get_secret_value()
    issued_at = email_token_issued_at(token, secret, client.id, valid_from=client.links_valid_from)
    if issued_at is None:
        return
    now = datetime.now(UTC)
    client.email_confirmed_at = now
    if not has_session:
        _forget_password_and_telegram(client)
        client.sessions_valid_from = now + _TOKEN_PRECISION
        client.links_valid_from = issued_at
    await session.commit()


def change_email(client: Client, email: str | None, now: datetime) -> None:
    """Сменить почту в карточке. Ссылки, ушедшие на прежний адрес, перестают работать."""
    client.email = email
    client.email_confirmed_at = None
    revoke_access(client, now)
