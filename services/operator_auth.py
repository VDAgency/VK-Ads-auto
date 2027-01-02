"""Вход оператора в веб-админку по паролю (в дополнение к magic-link из бота).

Схема — зеркало клиентского кабинета (`services/password.py`, C2 spec
2026-07-17): пароль хранится только как PBKDF2-хеш (`Operator.password_hash`).
Идентификатор оператора здесь — Telegram ID, а не `Operator.id` из БД: именно
Telegram ID подписан в admin-сессии (`core/api/v1/admin.py::require_admin`,
`bot/handlers/admin.py`), значит и пароль привязывается к нему же.

Установка пароля материализует строку оператора лениво через
`get_or_create_operator` — оператор мог до этого входить только по ссылке из
бота и ещё не иметь строки в БД. Проверка пароля, наоборот, ничего не создаёт
(`find_operator_by_telegram_id`): иначе перебор произвольных Telegram ID на
`/admin/login` заводил бы в базе мусорные записи операторов.

Со spec 2027-01-02 логином служит и почта, пароль восстанавливается письмом. Сессия
по-прежнему несёт Telegram ID, почта только помогает его найти.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime, timedelta

from config.settings import get_settings
from db.contacts import normalize_email
from db.models import Operator
from db.repositories import (
    find_operator_by_telegram_id,
    get_or_create_operator,
    revoke_operator_sessions,
    set_operator_password_hash,
)
from db.sign_in import (
    claim_password_reset,
    find_operator_by_email,
    lock_operator,
    lock_operator_by_reset_hash,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from services.contact import ContactParseError, ContactType, detect_contact
from services.notifier import NotifyButton, mask_pii, notify_operator
from services.password import DECOY_HASH, hash_password, verify_password

_MIN_PASSWORD_LEN = 10
_MAX_EMAIL_LEN = 255
RESET_LINK_TTL = timedelta(minutes=15)
# Новое письмо гасит прошлую ссылку: без паузы посторонний, знающий почту, не давал бы
# оператору успеть по ней перейти.
RESET_LINK_INTERVAL = timedelta(minutes=5)


class WeakPasswordError(ValueError):
    """Пароль короче минимальной длины."""


class OperatorAuthError(ValueError):
    """`code`: `invalid_email` | `email_taken` | `email_not_pending` | `wrong_password` |
    `password_not_set` | `reset_link_invalid`."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


async def set_operator_password(
    session: AsyncSession, account_id: int, telegram_id: int, password: str
) -> Operator:
    """Поставить (или сменить) пароль оператора. Короткий пароль — `WeakPasswordError`."""
    if len(password) < _MIN_PASSWORD_LEN:
        raise WeakPasswordError("password_too_short")
    operator = await get_or_create_operator(session, account_id, telegram_id)
    password_hash = hash_password(password)
    # Ссылка восстановления из старого письма не должна пережить смену пароля. Её могли
    # выдать уже после чтения строки, поэтому перечитываем под блокировкой.
    await lock_operator(session, account_id, telegram_id)
    _drop_reset_link(operator)
    await set_operator_password_hash(session, operator, password_hash)
    # Смена пароля обязана отозвать прежние сессии этого оператора — иначе
    # похищенная cookie переживает смену пароля (аудит 2026-09-01, задача 2).
    await revoke_operator_sessions(session, account_id, telegram_id)
    return operator


async def _lock_by_password(
    session: AsyncSession, account_id: int, telegram_id: int, password: str
) -> Operator:
    """Оператор, подтвердивший действие текущим паролем: одной сессии мало."""
    operator = await lock_operator(session, account_id, telegram_id)
    if operator is None or operator.password_hash is None:
        raise OperatorAuthError("password_not_set")
    if not verify_password(password, operator.password_hash):
        raise OperatorAuthError("wrong_password")
    return operator


async def change_operator_password(
    session: AsyncSession, account_id: int, telegram_id: int, password: str, current: str
) -> Operator:
    """Сменить пароль из панели. Первый пароль ставится в боте или по письму."""
    await _lock_by_password(session, account_id, telegram_id, current)
    return await set_operator_password(session, account_id, telegram_id, password)


async def authenticate_operator(
    session: AsyncSession, account_id: int, telegram_id: int, password: str
) -> bool:
    """Проверить пару telegram_id + пароль.

    `False` — и для неизвестного оператора, и для оператора без установленного
    пароля: ответ одинаков, чтобы не раскрывать, какой из вариантов имел место.
    """
    operator = await find_operator_by_telegram_id(session, account_id, telegram_id)
    if operator is None or operator.password_hash is None:
        verify_password(password, DECOY_HASH)
        return False
    return verify_password(password, operator.password_hash)


async def sign_in_operator(
    session: AsyncSession, account_id: int, login: str, password: str
) -> int | None:
    """Вход по почте или Telegram ID. Возвращает Telegram ID или `None` без причины.

    Пароль проверяется и для неизвестного логина: иначе по времени ответа было бы видно,
    какая почта принадлежит оператору.
    """
    telegram_id = await _telegram_id_by_login(session, account_id, login)
    # 0 — заведомо ничей ID: проверка пройдёт по подставному хешу.
    ok = await authenticate_operator(session, account_id, telegram_id or 0, password)
    return telegram_id if ok else None


async def _telegram_id_by_login(session: AsyncSession, account_id: int, login: str) -> int | None:
    value = normalize_email(login)
    if value.isascii() and value.isdigit():
        telegram_id = int(value)
    else:
        operator = await find_operator_by_email(session, account_id, value)
        if operator is None:
            return None
        telegram_id = operator.telegram_id
    return telegram_id if get_settings().is_operator(telegram_id) else None


# --- восстановление пароля ----------------------------------------------------


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _drop_reset_link(operator: Operator) -> None:
    operator.password_reset_hash = None
    operator.password_reset_expires_at = None


async def issue_reset_link(
    session: AsyncSession, account_id: int, email: str
) -> tuple[str, str] | None:
    """Почта и ссылка для письма или `None`, если писать некому или недавно писали.

    Ссылка только задаёт новый пароль, войти по ней нельзя. Токен в `#`, чтобы он не
    попадал на сервер и в журналы. Наружу разницу показывать нельзя.
    """
    operator = await find_operator_by_email(session, account_id, normalize_email(email))
    if operator is None or not operator.email:
        return None
    if not get_settings().is_operator(operator.telegram_id):
        return None
    token = secrets.token_urlsafe(32)
    expires_at = datetime.now(UTC) + RESET_LINK_TTL
    claimed = await claim_password_reset(
        session,
        account_id,
        operator.id,
        email=operator.email,
        token_hash=_hash_token(token),
        expires_at=expires_at,
        not_after=expires_at - RESET_LINK_INTERVAL,
    )
    if not claimed:
        return None
    return operator.email, f"{get_settings().public_base_url}/admin.html#reset={token}"


async def reset_password(
    session: AsyncSession, account_id: int, token: str, password: str
) -> Operator:
    """Задать пароль по ссылке из письма. Ссылка тратится, прежние сессии гаснут."""
    # До проверки ссылки: слабый пароль не должен её потратить.
    if len(password) < _MIN_PASSWORD_LEN:
        raise WeakPasswordError("password_too_short")
    operator = await lock_operator_by_reset_hash(
        session, account_id, _hash_token(token), datetime.now(UTC)
    )
    if operator is None or not get_settings().is_operator(operator.telegram_id):
        raise OperatorAuthError("reset_link_invalid")
    await set_operator_password(session, account_id, operator.telegram_id, password)
    return operator


# --- почта --------------------------------------------------------------------


async def _free_email(session: AsyncSession, operator: Operator, raw: str) -> str:
    try:
        contact = detect_contact(raw)
    except ContactParseError as exc:
        raise OperatorAuthError("invalid_email") from exc
    if contact.type is not ContactType.EMAIL or len(contact.value) > _MAX_EMAIL_LEN:
        raise OperatorAuthError("invalid_email")
    owner = await find_operator_by_email(session, operator.account_id, contact.value)
    if owner is not None and owner.id != operator.id:
        raise OperatorAuthError("email_taken")
    return contact.value


async def _save_email(session: AsyncSession, operator: Operator, email: str) -> None:
    # Ссылку восстановления могли выдать после чтения строки: без перечитывания
    # её стирание не попало бы в UPDATE.
    await lock_operator(session, operator.account_id, operator.telegram_id)
    try:
        async with session.begin_nested():
            operator.email = email
            operator.email_pending = None
            # Ссылка восстановления ушла на прежнюю почту.
            _drop_reset_link(operator)
    except IntegrityError:
        # Ту же почту записал параллельный запрос.
        raise OperatorAuthError("email_taken") from None


async def change_operator_email(
    session: AsyncSession, account_id: int, telegram_id: int, email: str, password: str
) -> Operator:
    """Сменить почту из панели: нужен текущий пароль, одной сессии мало (У17)."""
    operator = await _lock_by_password(session, account_id, telegram_id, password)
    await _save_email(session, operator, await _free_email(session, operator, email))
    return operator


async def request_operator_email(
    session: AsyncSession, account_id: int, telegram_id: int, email: str
) -> str:
    """Запомнить новую почту до подтверждения кнопкой в боте. Возвращает её в общем виде."""
    operator = await get_or_create_operator(session, account_id, telegram_id)
    operator.email_pending = await _free_email(session, operator, email)
    await session.flush()
    return operator.email_pending


async def confirm_operator_email(
    session: AsyncSession, account_id: int, telegram_id: int, email: str
) -> Operator:
    """Подтвердить почту кнопкой в боте.

    `email` — та, что была на экране: кнопка старого сообщения не должна подтвердить
    другую, введённую позже.
    """
    operator = await lock_operator(session, account_id, telegram_id)
    pending = operator.email_pending if operator is not None else None
    if operator is None or pending is None or pending != normalize_email(email):
        raise OperatorAuthError("email_not_pending")
    await _save_email(session, operator, pending)
    return operator


# --- уведомления --------------------------------------------------------------


def _who(operator: Operator) -> str:
    return operator.full_name or f"Telegram ID {operator.telegram_id}"


async def notify_password_changed(operator: Operator) -> None:
    """Звать после коммита."""
    await notify_operator(
        f"🔐 Задан новый пароль для входа в панель управления ({_who(operator)}). "
        "Прежние входы завершены.\n\n"
        "Если это были не вы, задайте другой пароль командой /set_password.",
        [NotifyButton("🔐 Задать новый пароль", "set_password")],
    )


async def notify_email_changed(operator: Operator) -> None:
    """Звать после коммита."""
    await notify_operator(
        f"📧 Почта для входа в панель управления изменена ({_who(operator)}): "
        f"{mask_pii(operator.email or '')}.\n\n"
        "Если это были не вы, задайте новый пароль командой /set_password и верните свою почту.",
        [NotifyButton("🔐 Задать новый пароль", "set_password")],
    )
