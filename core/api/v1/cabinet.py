"""Клиентский мини-кабинет: magic-link, установка пароля, вход email+паролем, просмотр.

Клиент видит свои анкеты, ход работы и результаты рекламы, но управлять ей не может
(D016). Расход, остаток и скидки отдаёт `cabinet_analytics`. Тонкий роутер — логика в
сервисах/репозиториях.

Первый вход — по magic-link (`?token=`) → обязательная установка пароля. Возвратный
вход — email + пароль. Сессия — подписанный токен в HttpOnly-cookie (spec §5).
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from config.settings import get_settings
from db.models import Client, ClientBankDetails
from db.repositories import (
    find_client_by_email,
    get_client,
    list_client_briefs,
    revoke_client_sessions,
    set_client_password,
)
from db.session import get_session
from fastapi import APIRouter, BackgroundTasks, Cookie, Depends, HTTPException, Query, Response
from pydantic import BaseModel
from services.auth_magiclink import verify_token
from services.bank_details import (
    BankDetailsInput,
    BankDetailsValidationError,
    get_client_bank_details,
    latest_brief_bank_hint,
    save_client_bank_details,
)
from services.client_access import (
    CLOSED_MESSAGE,
    can_log_in,
    confirm_email_by_link,
    link_opens,
    send_client_login_link,
)
from services.client_report import brief_stages, build_client_report
from services.password import DECOY_HASH, hash_password, verify_password
from services.referral import generate_ref_code
from services.session_token import DEFAULT_TTL_SECONDS, generate_session, verify_session
from services.tours import InvalidTourKeyError, mark_tour_seen
from sqlalchemy.ext.asyncio import AsyncSession

from core.api.plain_text import PlainText
from core.api.rate_limit import cabinet_auth_rate_limit

router = APIRouter(prefix="/cabinet", tags=["cabinet"])

DEFAULT_ACCOUNT_ID = 1
_SESSION_COOKIE = "cabinet_session"
_MIN_PASSWORD_LEN = 8


class LinkRequest(BaseModel):
    """Запрос ссылки для входа. Ищем только по почте (У13): телефон и Telegram в
    карточке мог указать кто угодно."""

    email: PlainText | None = None


class LinkResponse(BaseModel):
    # Ответ одинаков независимо от наличия клиента — не раскрываем существование (C5).
    ok: bool = True


class SetPasswordRequest(BaseModel):
    token: str
    password: str


class LoginRequest(BaseModel):
    email: PlainText
    password: str


class OkResponse(BaseModel):
    ok: bool = True


class BriefStatus(BaseModel):
    id: int
    variant: str
    status: str


class ClientCampaignItem(BaseModel):
    """Одна кампания клиента в кратком отчёте. Расход смотрите в `/cabinet/analytics`."""

    external_id: str
    goal: str
    status: str
    shows: float
    clicks: float
    results: float
    ctr: float
    has_data: bool = True
    incomplete: bool = False


class ClientReportView(BaseModel):
    """Краткий отчёт клиента: его кампании и их результаты."""

    campaigns: list[ClientCampaignItem]


class CabinetView(BaseModel):
    client_id: int
    full_name: str | None
    email: str | None
    phone: str | None
    telegram: str | None
    password_set: bool
    briefs: list[BriefStatus]
    referral_url: str
    report: ClientReportView
    email_confirmed: bool = False
    tours_seen: list[str] = []
    # Присланная ссылка рабочая и принадлежит этому клиенту: по ней можно задать пароль.
    link_valid: bool = False


class BankDetailsIn(BaseModel):
    """Тело `PUT /bank-details` — поля `BankDetailsInput` (spec §E)."""

    payer_name: str
    bank_name: str
    bik: str
    settlement_account: str
    correspondent_account: str


class BankDetailsOut(BaseModel):
    payer_name: str
    bank_name: str
    bik: str
    settlement_account: str
    correspondent_account: str


class BankDetailsView(BaseModel):
    """Ответ `GET /bank-details`: сохранённые реквизиты (или `null`) + подсказка из брифа."""

    bank_details: BankDetailsOut | None
    brief_hint: str | None


class BankDetailsSaveOut(BaseModel):
    bank_details: BankDetailsOut


def bank_details_out(row: ClientBankDetails) -> BankDetailsOut:
    """Собрать API-модель реквизитов из строки БД (переиспользует admin-карточка)."""
    return BankDetailsOut(
        payer_name=row.payer_name,
        bank_name=row.bank_name,
        bik=row.bik,
        settlement_account=row.settlement_account,
        correspondent_account=row.correspondent_account,
    )


async def _authenticated_client(
    session: AsyncSession,
    secret: str,
    session_cookie: str | None,
    token: str | None,
) -> Client:
    """Клиент по cookie или по magic-ссылке. 401/403/404, если не годится ни то, ни другое.

    Рабочая ссылка другого клиента важнее cookie: человек открыл письмо, и показать надо
    тот личный кабинет, которому эта же ссылка сменит пароль. Негодная ссылка вошедшему не
    мешает.

    Каждый пропуск проверяется целиком сам по себе: кто это и не отозван ли доступ
    именно у него. Границу отзыва неоткуда взять, пока не известен client_id, поэтому
    проверка двойная. Смешивать пропуска нельзя: отозванная cookie одного клиента
    вместе с рабочей ссылкой другого открывала чужой кабинет.
    """
    error = HTTPException(status_code=401, detail="Ссылка недействительна или истекла")
    by_cookie: Client | None = None
    by_link: Client | None = None
    for credential, verify in ((session_cookie, verify_session), (token, verify_token)):
        client_id = verify(credential, secret) if credential else None
        if credential is None or client_id is None:
            continue
        client = await get_client(session, DEFAULT_ACCOUNT_ID, client_id)
        by_session = verify is verify_session
        if client is None:
            error = HTTPException(status_code=404, detail="Клиент не найден")
        elif not can_log_in(client):
            error = HTTPException(status_code=403, detail=CLOSED_MESSAGE)
        elif by_session and (
            verify_session(credential, secret, valid_from=client.sessions_valid_from) == client_id
        ):
            by_cookie = client
        elif not by_session and link_opens(client, credential, secret):
            by_link = client
        else:
            error = HTTPException(status_code=401, detail="Доступ отозван")
    found = by_link or by_cookie
    if found is None:
        raise error
    has_session = by_cookie is not None and by_cookie.id == found.id
    await confirm_email_by_link(session, found, token, has_session=has_session)
    return found


def _ensure_open(client: Client) -> None:
    """Архивному клиенту вход закрыт (У11). Звать только после проверки ссылки, сессии
    или пароля: постороннему незачем знать, что такой клиент есть."""
    if not can_log_in(client):
        raise HTTPException(status_code=403, detail=CLOSED_MESSAGE)


def _set_session_cookie(
    response: Response, client_id: int, *, issued_at: datetime | None = None
) -> None:
    """Выдать HttpOnly-cookie с подписанным session-токеном."""
    settings = get_settings()
    token = generate_session(client_id, settings.secret_key.get_secret_value(), issued_at=issued_at)
    response.set_cookie(
        _SESSION_COOKIE,
        token,
        max_age=DEFAULT_TTL_SECONDS,
        httponly=True,
        secure=settings.app_env == "production",
        samesite="lax",
        path="/",
    )


@router.post("/set-password", dependencies=[Depends(cabinet_auth_rate_limit)])
async def set_password(
    data: SetPasswordRequest,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> OkResponse:
    """Установить пароль по magic-link токену (первый вход / сброс) и войти в кабинет.

    Токен проверяется дважды — тот же приём, что в `_authenticated_client`.
    Первый раз БЕЗ границы отзыва: запрос приходит по той самой ссылке, которую
    отзыв мог погасить, и границу неоткуда взять, пока не известен client_id, —
    подняв её раньше этой проверки, мы бы отвергли собственный запрос (spec §6.3).
    Но на этом нельзя останавливаться: без второй проверки, уже с границей
    `sessions_valid_from` клиента, отозванная ссылка продолжала бы работать именно
    здесь, хотя `GET /cabinet` по ней уже отдаёт 401 (аудит 2026-09-01, находка 1) —
    держатель утёкшей ссылки мог бы задать клиенту новый пароль и получить
    постоянную сессию уже после отзыва. После установки пароля границу поднимаем
    заново — прежние сессии/ссылки этого клиента гаснут, а cookie этого устройства
    выставляется уже после, так что клиент остаётся в кабинете.
    """
    if len(data.password) < _MIN_PASSWORD_LEN:
        raise HTTPException(status_code=422, detail="password_too_short")
    secret = get_settings().secret_key.get_secret_value()
    client_id = verify_token(data.token, secret)
    if client_id is None:
        raise HTTPException(status_code=401, detail="Ссылка недействительна или истекла")
    existing = await get_client(session, DEFAULT_ACCOUNT_ID, client_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="Клиент не найден")
    _ensure_open(existing)
    if not link_opens(existing, data.token, secret):
        raise HTTPException(status_code=401, detail="Доступ отозван")
    await confirm_email_by_link(session, existing, data.token, has_session=False)
    client = await set_client_password(
        session, DEFAULT_ACCOUNT_ID, client_id, hash_password(data.password)
    )
    if client is None:
        raise HTTPException(status_code=404, detail="Клиент не найден")
    await revoke_client_sessions(session, DEFAULT_ACCOUNT_ID, client_id)
    await session.commit()
    _set_session_cookie(response, client_id)
    return OkResponse()


@router.post("/login", dependencies=[Depends(cabinet_auth_rate_limit)])
async def login(
    data: LoginRequest,
    response: Response,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> OkResponse:
    """Возвратный вход по email + паролю → выдать session-cookie."""
    client = await find_client_by_email(session, DEFAULT_ACCOUNT_ID, data.email)
    # Одинаковый ответ при неверном email/пароле/непоставленном пароле — не раскрываем детали.
    if client is None or client.password_hash is None:
        # Считаем хеш и здесь: иначе время ответа выдало бы, есть ли такой клиент.
        verify_password(data.password, DECOY_HASH)
        raise HTTPException(status_code=401, detail="Неверный email или пароль")
    if not verify_password(data.password, client.password_hash):
        raise HTTPException(status_code=401, detail="Неверный email или пароль")
    _ensure_open(client)
    _set_session_cookie(response, client.id)
    return OkResponse()


@router.post("/logout")
async def logout(response: Response) -> OkResponse:
    """Выход из кабинета — очистить session-cookie."""
    response.delete_cookie(_SESSION_COOKIE, path="/")
    return OkResponse()


async def _send_link_to(session: AsyncSession, email: str) -> None:
    client = await find_client_by_email(session, DEFAULT_ACCOUNT_ID, email)
    if client is not None:
        await send_client_login_link(session, DEFAULT_ACCOUNT_ID, client)


@router.post("/request-link", dependencies=[Depends(cabinet_auth_rate_limit)])
async def request_link(
    data: LinkRequest,
    background: BackgroundTasks,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> LinkResponse:
    """Прислать ссылку для входа на email. Ответ одинаков, есть клиент или нет (не раскрываем).

    Если клиент найден и у него есть email — отправляем письмо со ссылкой (support@).
    Поиск и отправка идут после ответа: его время одинаково для любой почты. Сессия базы
    к этому моменту ещё открыта, FastAPI закрывает её после фоновых задач.
    """
    if data.email and data.email.strip():
        background.add_task(_send_link_to, session, data.email)
    return LinkResponse()


@router.get("")
async def view_cabinet(
    response: Response,
    session: Annotated[AsyncSession, Depends(get_session)],
    token: Annotated[str | None, Query()] = None,
    session_cookie: Annotated[str | None, Cookie(alias=_SESSION_COOKIE)] = None,
) -> CabinetView:
    """Показать кабинет: по session-cookie или по magic-link токену (`?token=`).

    Проверка подписи идёт дважды: первый раз без границы отзыва — только чтобы
    узнать, о каком клиенте речь, и прочитать его `sessions_valid_from`; второй —
    уже с границей, чтобы решить, пускать ли. Иначе границу неоткуда взять до того,
    как известен client_id.
    """
    secret = get_settings().secret_key.get_secret_value()
    client = await _authenticated_client(session, secret, session_cookie, token)
    client_id = client.id
    link_valid = token is not None and link_opens(client, token, secret)
    if link_valid and session_cookie and verify_session(session_cookie, secret) != client_id:
        # Открыли ссылку другого клиента: прежний вход в этом браузере закончен.
        response.delete_cookie(_SESSION_COOKIE, path="/")

    briefs = await list_client_briefs(session, DEFAULT_ACCOUNT_ID, client_id)
    # Скоуп строго по client_id из сессии/токена, никогда из параметра запроса —
    # иначе один клиент мог бы подставить чужой id и увидеть чужую статистику.
    report = await build_client_report(session, DEFAULT_ACCOUNT_ID, client_id)
    stages = await brief_stages(session, DEFAULT_ACCOUNT_ID, client_id)
    settings = get_settings()
    ref_code = generate_ref_code(client.id, settings.secret_key.get_secret_value())
    return CabinetView(
        client_id=client.id,
        full_name=client.full_name,
        email=client.email,
        phone=client.phone,
        telegram=client.telegram,
        password_set=client.password_hash is not None,
        briefs=[
            BriefStatus(id=b.id, variant=b.variant, status=stages.get(b.id, b.status))
            for b in briefs
        ],
        referral_url=f"{settings.public_base_url}/?ref={ref_code}",
        report=ClientReportView(
            campaigns=[
                ClientCampaignItem(
                    external_id=row.external_id,
                    goal=row.goal,
                    status=row.status,
                    shows=row.shows,
                    clicks=row.clicks,
                    results=row.results,
                    ctr=row.ctr,
                    has_data=row.has_data,
                    incomplete=row.incomplete,
                )
                for row in report.campaigns
            ]
        ),
        email_confirmed=client.email_confirmed_at is not None,
        tours_seen=client.tours_seen,
        link_valid=link_valid,
    )


class ToursOut(BaseModel):
    """Какие наборы подсказок пользователь уже видел."""

    tours_seen: list[str]


@router.post("/tours/{key}")
async def mark_client_tour(
    key: str,
    session: Annotated[AsyncSession, Depends(get_session)],
    session_cookie: Annotated[str | None, Cookie(alias=_SESSION_COOKIE)] = None,
    token: Annotated[str | None, Query()] = None,
) -> ToursOut:
    """Отметить набор подсказок личного кабинета просмотренным."""
    secret = get_settings().secret_key.get_secret_value()
    client = await _authenticated_client(session, secret, session_cookie, token)
    try:
        seen = await mark_tour_seen(session, client, key)
    except InvalidTourKeyError as exc:
        raise HTTPException(status_code=422, detail="invalid_tour_key") from exc
    await session.commit()
    return ToursOut(tours_seen=seen)


@router.get("/bank-details")
async def get_bank_details_view(
    session: Annotated[AsyncSession, Depends(get_session)],
    token: Annotated[str | None, Query()] = None,
    session_cookie: Annotated[str | None, Cookie(alias=_SESSION_COOKIE)] = None,
) -> BankDetailsView:
    """Сохранённые реквизиты клиента + подсказка из последнего брифа (без автопереноса)."""
    secret = get_settings().secret_key.get_secret_value()
    client = await _authenticated_client(session, secret, session_cookie, token)
    row = await get_client_bank_details(session, DEFAULT_ACCOUNT_ID, client.id)
    hint = await latest_brief_bank_hint(session, DEFAULT_ACCOUNT_ID, client.id)
    return BankDetailsView(
        bank_details=bank_details_out(row) if row is not None else None,
        brief_hint=hint,
    )


@router.put("/bank-details")
async def put_bank_details(
    data: BankDetailsIn,
    session: Annotated[AsyncSession, Depends(get_session)],
    token: Annotated[str | None, Query()] = None,
    session_cookie: Annotated[str | None, Cookie(alias=_SESSION_COOKIE)] = None,
) -> BankDetailsSaveOut:
    """Сохранить реквизиты (создать или заменить). 422 с ошибками по полям при неверном формате."""
    secret = get_settings().secret_key.get_secret_value()
    client = await _authenticated_client(session, secret, session_cookie, token)
    try:
        row = await save_client_bank_details(
            session,
            DEFAULT_ACCOUNT_ID,
            client.id,
            BankDetailsInput(
                payer_name=data.payer_name,
                bank_name=data.bank_name,
                bik=data.bik,
                settlement_account=data.settlement_account,
                correspondent_account=data.correspondent_account,
            ),
        )
    except BankDetailsValidationError as exc:
        raise HTTPException(status_code=422, detail={"errors": exc.errors}) from exc
    await session.commit()
    return BankDetailsSaveOut(bank_details=bank_details_out(row))
