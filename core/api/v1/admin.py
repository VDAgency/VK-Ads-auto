"""Веб-админка оператора: авторизация + защита эндпоинтов `require_admin`.

Вход выдаёт бот (magic-link, `services/admin_auth`): оператор открывает `admin.html?token=`
→ `POST /admin/authenticate` проверяет токен и выставляет session-cookie. Публичного
эндпоинта «выдать ссылку» нет (минтить может только процесс с секретом — бот). Данные
админки (клиенты/брифы/кампании) — в отдельных роутерах под `require_admin` (Фаза 8а W3).

С spec 2026-08-31 добавлен возвратный вход паролем (`POST /admin/login`) и смена пароля
(`POST /admin/password`, `services/operator_auth.py`) — по образцу клиентского кабинета
(`core/api/v1/cabinet.py`). Важно: identity здесь — Telegram ID оператора (то же, что несёт
admin-сессия), а не `Operator.id` из БД — не перепутать при обращении к сервису.
"""

from __future__ import annotations

from typing import Annotated, NoReturn, Self

from config.settings import get_settings
from db.repositories import (
    find_operator_by_telegram_id,
    get_operator_sessions_valid_from,
    get_or_create_operator,
    revoke_operator_sessions,
)
from db.session import get_session
from fastapi import APIRouter, BackgroundTasks, Cookie, Depends, HTTPException, Response
from pydantic import BaseModel, Field, model_validator
from services.admin_auth import (
    SESSION_TTL_SECONDS,
    generate_admin_session,
    verify_admin_link,
    verify_admin_session,
)
from services.cabinet_email import send_password_reset_link
from services.operator_auth import (
    OperatorAuthError,
    WeakPasswordError,
    change_operator_email,
    change_operator_password,
    confirm_operator_email,
    issue_reset_link,
    notify_email_changed,
    notify_password_changed,
    request_operator_email,
    reset_password,
    set_operator_password,
    sign_in_operator,
)
from sqlalchemy.ext.asyncio import AsyncSession

from core.api.plain_text import PlainText
from core.api.rate_limit import cabinet_auth_rate_limit, password_recovery_rate_limit

router = APIRouter(prefix="/admin", tags=["admin"])
# Маршруты бота: своей авторизации нет, наружу закрыты белым списком `infra/Caddyfile`.
internal_router = APIRouter(prefix="/operator", tags=["operator"])

_SESSION_COOKIE = "admin_session"
DEFAULT_ACCOUNT_ID = 1
_WEAK_PASSWORD = "Пароль короче десяти символов — так его слишком просто подобрать"
# `wrong_password` — 403, а не 401: на 401 панель решила бы, что сессия кончилась.
_OPERATOR_ERRORS = {
    "invalid_email": 422,
    "email_taken": 409,
    "email_not_pending": 409,
    "password_not_set": 409,
    "wrong_password": 403,
    "reset_link_invalid": 401,
}


def _raise_operator_error(exc: OperatorAuthError) -> NoReturn:
    raise HTTPException(_OPERATOR_ERRORS[exc.code], exc.code) from exc


class AdminAuthIn(BaseModel):
    token: str


class AdminLoginIn(BaseModel):
    """Вход в панель: почта или Telegram ID + пароль. `telegram_id` — прежнее поле."""

    login: PlainText | None = Field(default=None, max_length=255)
    telegram_id: int | None = None
    password: str

    @model_validator(mode="after")
    def _require_login(self) -> Self:
        if self.login is None and self.telegram_id is None:
            raise ValueError("login_required")
        return self


class AdminRequestLinkIn(BaseModel):
    email: PlainText = Field(max_length=255)


class AdminResetPasswordIn(BaseModel):
    """Новый пароль по ссылке из письма (`/admin.html#reset=<token>`)."""

    token: str = Field(max_length=255)
    password: str


class AdminEmailIn(BaseModel):
    """Смена почты из панели: подтверждается текущим паролем."""

    email: PlainText = Field(max_length=1000)
    password: str


class OperatorEmailIn(BaseModel):
    operator_telegram_id: int
    email: PlainText = Field(max_length=1000)


class OperatorPasswordIn(BaseModel):
    operator_telegram_id: int
    password: str


class OperatorEmailPendingOut(BaseModel):
    email_pending: str


class AdminPasswordIn(BaseModel):
    """Смена пароля из панели: подтверждается текущим."""

    password: str
    current_password: str = ""


class OkResponse(BaseModel):
    ok: bool = True


class AdminMe(BaseModel):
    operator_id: int
    tours_seen: list[str] = []
    email: str | None = None
    password_set: bool = False


def _set_admin_cookie(response: Response, operator_id: int) -> None:
    settings = get_settings()
    token = generate_admin_session(operator_id, settings.secret_key.get_secret_value())
    response.set_cookie(
        _SESSION_COOKIE,
        token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        secure=settings.app_env == "production",
        samesite="lax",
        path="/",
    )


async def require_admin(
    session: Annotated[AsyncSession, Depends(get_session)],
    admin_session: Annotated[str | None, Cookie(alias=_SESSION_COOKIE)] = None,
) -> int:
    """FastAPI-зависимость: вернуть operator_id из admin-сессии или 401.

    Подпись валидна — не значит «доступ есть навсегда»: отдельно перепроверяем
    `is_operator` (config/settings.py), чтобы убранный из списка операторов ID
    не мог продолжать ходить по старой, ещё не истёкшей сессии (spec 2026-08-31,
    см. докстринг модуля `services/admin_auth`). Проверка по списку в памяти,
    в БД не ходит.

    С аудита 2026-09-01 проверяется ещё и граница отзыва (`sessions_valid_from`).
    Из-за неё зависимость ходит в БД — раньше не ходила принципиально. Обмен
    осознанный: без чтения границы отзыв сессий невозможен в принципе, а операторов
    в системе единицы.
    """
    if not admin_session:
        raise HTTPException(status_code=401, detail="admin_auth_required")
    settings = get_settings()
    operator_id = verify_admin_session(admin_session, settings.secret_key.get_secret_value())
    if operator_id is None or not settings.is_operator(operator_id):
        raise HTTPException(status_code=401, detail="admin_auth_required")
    valid_from = await get_operator_sessions_valid_from(session, DEFAULT_ACCOUNT_ID, operator_id)
    if valid_from is not None and (
        verify_admin_session(
            admin_session, settings.secret_key.get_secret_value(), valid_from=valid_from
        )
        is None
    ):
        raise HTTPException(status_code=401, detail="admin_auth_required")
    return operator_id


@router.post("/authenticate", dependencies=[Depends(cabinet_auth_rate_limit)])
async def authenticate(
    data: AdminAuthIn,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> OkResponse:
    """Обменять admin magic-link токен (из бота) на session-cookie.

    Граница отзыва проверяется здесь тоже (аудит 2026-09-01, находка 2) — тем же
    двухфазным приёмом, что и в `require_admin`: без него «выйти на всех
    устройствах» не мешает ещё не истёкшей admin-ссылке (живёт 15 минут) выдать
    новую полноценную сессию в обход отзыва. Сначала `verify_admin_link` без
    границы — узнать operator_id; затем читаем его `sessions_valid_from` и
    перепроверяем ТОТ ЖЕ токен уже с границей.
    """
    secret = get_settings().secret_key.get_secret_value()
    operator_id = verify_admin_link(data.token, secret)
    if operator_id is None:
        raise HTTPException(status_code=401, detail="Ссылка недействительна или истекла")
    valid_from = await get_operator_sessions_valid_from(session, DEFAULT_ACCOUNT_ID, operator_id)
    if valid_from is not None and (
        verify_admin_link(data.token, secret, valid_from=valid_from) is None
    ):
        raise HTTPException(status_code=401, detail="Ссылка недействительна или истекла")
    _set_admin_cookie(response, operator_id)
    return OkResponse()


@router.post("/login", dependencies=[Depends(cabinet_auth_rate_limit)])
async def login(
    data: AdminLoginIn,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> OkResponse:
    """Возвратный вход в админку: почта или Telegram ID + пароль → session-cookie.

    `is_operator` проверяется в `sign_in_operator` наравне с паролем: пароль в БД мог
    пережить исключение оператора из `OPERATOR_TELEGRAM_IDS` (уволили — строку
    никто не чистит). Отказ по любой из двух причин выглядит одинаково —
    снаружи не должно быть видно, чем вызван 401.
    """
    login = data.login if data.login is not None else str(data.telegram_id)
    operator_id = await sign_in_operator(session, DEFAULT_ACCOUNT_ID, login, data.password)
    if operator_id is None:
        raise HTTPException(status_code=401, detail="Не подходит логин или пароль")
    _set_admin_cookie(response, operator_id)
    return OkResponse()


async def _send_reset_link(session: AsyncSession, email: str) -> None:
    letter = await issue_reset_link(session, DEFAULT_ACCOUNT_ID, email)
    if letter is not None:
        await session.commit()
        await send_password_reset_link(*letter)


@router.post("/request-link", dependencies=[Depends(password_recovery_rate_limit)])
async def request_link(
    data: AdminRequestLinkIn,
    background: BackgroundTasks,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> OkResponse:
    """Письмо со ссылкой на новый пароль. Ответ одинаков, есть такой оператор или нет.

    Поиск и отправка идут после ответа: иначе почту оператора выдавало бы его время.
    Сессия базы к этому моменту ещё открыта, FastAPI закрывает её после фоновых задач.
    """
    background.add_task(_send_reset_link, session, data.email)
    return OkResponse()


@router.post("/reset-password", dependencies=[Depends(cabinet_auth_rate_limit)])
async def reset_operator_password(
    data: AdminResetPasswordIn,
    background: BackgroundTasks,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> OkResponse:
    """Задать пароль по ссылке из письма. Сессию не выдаёт: дальше обычный вход (У17)."""
    try:
        operator = await reset_password(session, DEFAULT_ACCOUNT_ID, data.token, data.password)
    except WeakPasswordError as exc:
        raise HTTPException(status_code=422, detail=_WEAK_PASSWORD) from exc
    except OperatorAuthError as exc:
        _raise_operator_error(exc)
    await session.commit()
    background.add_task(notify_password_changed, operator)
    return OkResponse()


@router.post("/logout")
async def logout(response: Response) -> OkResponse:
    """Выход из админки — очистить session-cookie."""
    response.delete_cookie(_SESSION_COOKIE, path="/")
    return OkResponse()


@router.post("/logout-all")
async def logout_all(
    operator_id: Annotated[int, Depends(require_admin)],
    response: Response,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> OkResponse:
    """Отозвать все сессии оператора, включая текущую.

    Новую cookie НЕ выдаём: оператор просил выйти везде, а «везде» включает
    устройство, с которого он нажал кнопку.

    Строку оператора материализуем лениво (`get_or_create_operator`) перед отзывом:
    оператор мог до этого входить только по magic-link из бота и ещё не иметь
    строки в БД — без неё `revoke_operator_sessions` обновит 0 строк, граница
    останется `None`, и "выйти на всех устройствах" молча ничего не отзовёт.
    """
    await get_or_create_operator(session, DEFAULT_ACCOUNT_ID, operator_id)
    await revoke_operator_sessions(session, DEFAULT_ACCOUNT_ID, operator_id)
    await session.commit()
    response.delete_cookie(_SESSION_COOKIE, path="/")
    return OkResponse()


@router.get("/me")
async def me(
    operator_id: Annotated[int, Depends(require_admin)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> AdminMe:
    """Проверка сессии: operator_id и просмотренные наборы подсказок."""
    operator = await find_operator_by_telegram_id(session, DEFAULT_ACCOUNT_ID, operator_id)
    if operator is None:
        return AdminMe(operator_id=operator_id)
    return AdminMe(
        operator_id=operator_id,
        tours_seen=operator.tours_seen,
        email=operator.email,
        password_set=operator.password_hash is not None,
    )


@router.post("/password", dependencies=[Depends(cabinet_auth_rate_limit)])
async def set_password(
    data: AdminPasswordIn,
    background: BackgroundTasks,
    operator_id: Annotated[int, Depends(require_admin)],
    session: Annotated[AsyncSession, Depends(get_session)],
    response: Response,
) -> OkResponse:
    """Сменить пароль. 403 `wrong_password`, 409 `password_not_set` (первый ставит бот)."""
    try:
        operator = await change_operator_password(
            session, DEFAULT_ACCOUNT_ID, operator_id, data.password, data.current_password
        )
    except WeakPasswordError as exc:
        raise HTTPException(status_code=422, detail=_WEAK_PASSWORD) from exc
    except OperatorAuthError as exc:
        _raise_operator_error(exc)
    await session.commit()
    background.add_task(notify_password_changed, operator)
    # Граница поднята — прежние сессии мертвы, включая ту, из которой пришёл запрос.
    # Поэтому сразу выдаём новую: сменивший пароль остаётся в системе на этом
    # устройстве, а все остальные выпадают.
    _set_admin_cookie(response, operator_id)
    return OkResponse()


@router.put("/email", dependencies=[Depends(cabinet_auth_rate_limit)])
async def change_email(
    data: AdminEmailIn,
    background: BackgroundTasks,
    operator_id: Annotated[int, Depends(require_admin)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> OkResponse:
    """Задать или сменить почту входа. Ошибки: коды из `_OPERATOR_ERRORS`."""
    try:
        operator = await change_operator_email(
            session, DEFAULT_ACCOUNT_ID, operator_id, data.email, data.password
        )
    except OperatorAuthError as exc:
        _raise_operator_error(exc)
    await session.commit()
    background.add_task(notify_email_changed, operator)
    return OkResponse()


# --- маршруты бота ------------------------------------------------------------


def _ensure_operator(telegram_id: int) -> None:
    if not get_settings().is_operator(telegram_id):
        raise HTTPException(403, "not_operator")


@internal_router.post("/password")
async def set_password_from_bot(
    data: OperatorPasswordIn,
    background: BackgroundTasks,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> OkResponse:
    """Задать пароль из бота: текущий не нужен, оператора подтверждает его Telegram."""
    _ensure_operator(data.operator_telegram_id)
    try:
        operator = await set_operator_password(
            session, DEFAULT_ACCOUNT_ID, data.operator_telegram_id, data.password
        )
    except WeakPasswordError as exc:
        raise HTTPException(status_code=422, detail=_WEAK_PASSWORD) from exc
    await session.commit()
    background.add_task(notify_password_changed, operator)
    return OkResponse()


@internal_router.post("/email")
async def request_email(
    data: OperatorEmailIn, session: Annotated[AsyncSession, Depends(get_session)]
) -> OperatorEmailPendingOut:
    """Новая почта из бота: действует только после `/operator/email/confirm`."""
    _ensure_operator(data.operator_telegram_id)
    try:
        pending = await request_operator_email(
            session, DEFAULT_ACCOUNT_ID, data.operator_telegram_id, data.email
        )
    except OperatorAuthError as exc:
        _raise_operator_error(exc)
    await session.commit()
    return OperatorEmailPendingOut(email_pending=pending)


@internal_router.post("/email/confirm")
async def confirm_email(
    data: OperatorEmailIn,
    background: BackgroundTasks,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> OkResponse:
    """Кнопка подтверждения в боте. `email` — значение `email_pending` с экрана."""
    _ensure_operator(data.operator_telegram_id)
    try:
        operator = await confirm_operator_email(
            session, DEFAULT_ACCOUNT_ID, data.operator_telegram_id, data.email
        )
    except OperatorAuthError as exc:
        _raise_operator_error(exc)
    await session.commit()
    background.add_task(notify_email_changed, operator)
    return OkResponse()
