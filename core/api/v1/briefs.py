"""Внутренний API приёма брифа (`POST /api/v1/briefs`).

Тонкий роутер: валидирует вход, зовёт сервис, рендерит результат. SQL и бизнес-логики
здесь нет (headless-инвариант).
"""

from __future__ import annotations

from typing import Annotated, Literal, Self

from db.session import get_session
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator
from services.ad_accounts import (
    AccountNotFoundError,
    AmbiguousAdAccountError,
    NoAdAccountError,
    TokenUnavailableError,
)
from services.brief_parser import BriefValidationError, BriefVariant
from services.brief_view import BriefCardView, apply_brief_edits, get_brief_card
from services.briefs import InviteTokenError, intake_brief
from services.client_access import response_login_link
from services.creative_intake import (
    CreativeError,
    intake_creative,
    launch_without_creative,
)
from services.hashtags import HashtagError
from services.launch_service import (
    AdAccountClientMismatchError,
    AdvertiserMismatchError,
    BriefNotFoundError,
    BudgetBelowMinimumError,
    CampaignAlreadyExistsError,
    SenlerNotConnectedError,
    TermNotSetError,
    UnsupportedGoalError,
)
from services.materials import upload_token_for
from services.secret_box import NotConfiguredError
from sqlalchemy.ext.asyncio import AsyncSession

from core.api.rate_limit import brief_rate_limit

router = APIRouter(prefix="/briefs", tags=["briefs"])

# Единственный тенант на текущем этапе (швы мульти-тенанта заложены, см. PROJECT.md §6).
DEFAULT_ACCOUNT_ID = 1

# Номер строки: больше столбец INTEGER не вмещает, и PostgreSQL ответил бы ошибкой.
Id = Annotated[int, Field(ge=1, le=2**31 - 1)]


class BriefIn(BaseModel):
    """Входящий бриф: вариант (физлицо/сообщество) + сырые поля формы.

    `token` — из ссылки-инвайта (`?t=`), если бриф пришёл по нашему приглашению.
    `ref_code` — из реферальной ссылки (Блок 2).
    """

    variant: Literal["individual", "community"]
    payload: dict[str, str]
    ref_code: str | None = None
    token: str | None = None


class BriefOut(BaseModel):
    """Результат приёма брифа.

    `cabinet_url` — авто-переброс в кабинет (magic-link). `None` — ссылка на вход
    отправлена письмом (`services/briefs.py::intake_brief`).
    `upload_token` — пропуск на час для `POST /briefs/materials`: до 10 файлов к этой
    анкете. `None` — анкета совпала с существующим клиентом по почте.
    """

    brief_id: int
    client_id: int
    status: str
    cabinet_url: str | None
    upload_token: str | None = None


class BriefClientOut(BaseModel):
    """Контакты клиента в карточке брифа (операторский просмотр).

    `id` — числовой `Client.id` брифа (spec 2026-08-25-cabinet-client-binding-design
    §Т3): бот использует его, чтобы запросить у `GET /ad-accounts` кабинеты,
    пригодные именно этому клиенту (`?client_id=`), а не весь пул. В хвосте, с
    дефолтом `None`, — тот же приём, что `AdAccountOut.client_id` в Т1, чтобы не
    задеть остальные конструкторы `BriefClientOut`.
    """

    full_name: str | None
    email: str | None
    phone: str | None
    telegram: str | None
    id: int | None = None


class BriefFieldOut(BaseModel):
    """Одно нумерованное поле карточки брифа."""

    n: int
    label: str
    value: str


class BriefCardOut(BaseModel):
    """Карточка брифа для оператора: нумерованные поля + клиент + статусы."""

    brief_id: int
    variant: str
    status: str
    client: BriefClientOut
    fields: list[BriefFieldOut]
    has_creative: bool
    campaign_status: str | None = None
    # Распознанная площадка подписки — считает ядро, интерфейсы только показывают.
    surface_title: str = ""
    # Нужен ли креатив: у продвижения готового поста его не спрашивают.
    surface_needs_creative: bool = True
    # Минимальный дневной бюджет площадки (spec 2026-09-19-block1-remaining-gaps §C) —
    # карточка подтверждения запуска предупреждает заранее, если бюджет ниже него.
    surface_min_daily_budget_rub: int = 100
    # Название цели запуска без креатива (`services.goals.NO_CREATIVE_GOAL`) —
    # каналы больше не решают это правило сами (CLAUDE.md §1.3), а показывают то,
    # что уже посчитало ядро.
    launch_goal_title: str = ""
    # Состояние шага C1 «завести клиенту кабинет автоматически»
    # (`services.agency_cabinets.cabinet_step_state`) — каналы не читают
    # `vk_agency_confirmed` и не разбирают бриф сами.
    cabinet_step_available: bool = False
    cabinet_step_own_cabinet_exists: bool = False
    cabinet_step_blocked_reason: str | None = None
    # `False` при `campaign_status="prepared"`: в VK кампании нет, её нужно создать заново.
    campaign_in_vk: bool = False


class BriefEditIn(BaseModel):
    """Правки формата `номер → значение` (парсинг `номер.значение` — на стороне бота)."""

    edits: dict[int, str]


class BriefEditOut(BriefCardOut):
    """Обновлённая карточка + номера правок вне диапазона полей варианта."""

    unknown: list[int] = []


class LaunchIn(BaseModel):
    """Тело запуска без креатива: кабинет, если оператор его уже выбрал в боте.

    Поле необязательное; без него (тело `{}` или отсутствует вовсе — так бот
    ходил сюда раньше) ядро само берёт кабинет по умолчанию — единственный
    активный, а при нуле/нескольких кабинетах отвечает 409.

    `allow_relaunch` — оператор явно подтвердил повторный запуск по брифу, у
    которого уже есть незавершённая кампания на боевом канале (задача 6, spec §F).
    Без него такой повтор отклоняется 409 `campaign_already_exists`.
    """

    ad_account_id: int | None = None
    allow_relaunch: bool = False


class CreativeIn(BaseModel):
    """Загрузка креатива под бриф: медиа (base64) + тип + метаданные + текст.

    `width`/`height` — для валидации изображения (у бота они из Telegram; для видео
    не используются). `media_b64` декодируется, размер берётся по факту байтов.

    Вместо файла можно передать `material_id` — материал клиента этой анкеты; тогда
    `media_b64`, `media_type` и размеры не нужны.
    """

    media_b64: str | None = None
    media_type: Literal["photo", "video"] | None = None
    material_id: Id | None = None
    width: int = 0
    height: int = 0
    title: str = ""
    body: str = ""
    # Хэштеги оператора (строкой, как есть с формы/бота) — необязательное поле;
    # ядро нормализует и дописывает в конец текста (`services/hashtags.py`).
    hashtags: str | None = None
    # Выбор оператора. Необязательные: без кабинета ядро берёт единственный
    # активный (иначе честный 409), цель — из раскладки брифа.
    ad_account_id: int | None = None
    goal: str | None = None
    # См. `LaunchIn.allow_relaunch` — то же поле, тот же смысл, для пути с креативом.
    allow_relaunch: bool = False

    @model_validator(mode="after")
    def _one_source(self) -> Self:
        if (self.media_b64 is None) == (self.material_id is None):
            raise ValueError("either media_b64 or material_id is required")
        if self.media_b64 is not None and self.media_type is None:
            raise ValueError("media_type is required")
        return self


class CreativeLaunchOut(BaseModel):
    """Итог приёма креатива и подготовки/запуска кампании."""

    campaign_status: str  # prepared | launched
    campaign_id: int
    message: str
    in_vk: bool


def creative_http_error(exc: CreativeError) -> HTTPException:
    """Маппинг `CreativeError` в HTTP-ответ (общий для бота и админки)."""
    if exc.code == "media_too_large":
        return HTTPException(status_code=413, detail="media_too_large")
    if exc.code == "material_not_found":
        return HTTPException(status_code=404, detail=exc.code)
    if exc.code == "invalid":
        return HTTPException(status_code=422, detail={"issues": exc.issues})
    return HTTPException(status_code=422, detail=exc.code)


def hashtag_http_error(exc: HashtagError) -> HTTPException:
    """Маппинг `HashtagError` в HTTP-ответ (общий для бота и админки).

    Машинный код — с префиксом `hashtags_`, чтобы бот/веб отличали его от кодов
    `creative_http_error` при переводе в человеческий текст (общий список
    маппинга — `docs/superpowers/.../global-constraints.md`).
    """
    return HTTPException(status_code=422, detail=f"hashtags_{exc.code}")


def to_card_out(view: BriefCardView) -> BriefCardOut:
    return BriefCardOut(
        brief_id=view.brief_id,
        variant=view.variant,
        status=view.status,
        client=BriefClientOut(
            full_name=view.client_name,
            email=view.client_email,
            phone=view.client_phone,
            telegram=view.client_telegram,
            id=view.client_id,
        ),
        fields=[BriefFieldOut(n=f.number, label=f.label, value=f.value) for f in view.fields],
        has_creative=view.has_creative,
        campaign_status=view.campaign_status,
        surface_title=view.surface_title,
        surface_needs_creative=view.surface_needs_creative,
        surface_min_daily_budget_rub=view.surface_min_daily_budget_rub,
        launch_goal_title=view.launch_goal_title,
        cabinet_step_available=view.cabinet_step_available,
        cabinet_step_own_cabinet_exists=view.cabinet_step_own_cabinet_exists,
        cabinet_step_blocked_reason=view.cabinet_step_blocked_reason,
        campaign_in_vk=view.campaign_in_vk,
    )


def brief_validation_error(exc: BriefValidationError) -> HTTPException:
    """422 со списком полей: `missing` подсвечивает форма, `too_long` уточняет причину."""
    detail = {"missing": exc.missing}
    if exc.too_long:
        detail["too_long"] = exc.too_long
    return HTTPException(status_code=422, detail=detail)


@router.post("", status_code=201, dependencies=[Depends(brief_rate_limit)])
async def submit_brief(
    data: BriefIn,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> BriefOut:
    """Принять бриф с веб-формы и сохранить в БД."""
    try:
        brief, link_allowed = await intake_brief(
            session,
            DEFAULT_ACCOUNT_ID,
            BriefVariant(data.variant),
            data.payload,
            source="web",
            ref_code=data.ref_code,
            token=data.token,
        )
    except BriefValidationError as exc:
        raise brief_validation_error(exc) from exc
    except InviteTokenError as exc:
        # not_found → 404 (нет такого инвайта); inactive → 409 (уже принят/заменён).
        status_code = 404 if exc.code == "not_found" else 409
        raise HTTPException(status_code=status_code, detail=f"invite_{exc.code}") from exc

    assert brief.client_id is not None  # сервис всегда привязывает клиента
    return BriefOut(
        brief_id=brief.id,
        client_id=brief.client_id,
        status=brief.status,
        cabinet_url=response_login_link(brief.client_id) if link_allowed else None,
        upload_token=await upload_token_for(session, brief, is_new=link_allowed),
    )


@router.get("/{brief_id}")
async def get_brief_detail(
    brief_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> BriefCardOut:
    """Операторская карточка брифа: все поля (нумерованные) + контакты клиента + статусы."""
    view = await get_brief_card(session, DEFAULT_ACCOUNT_ID, brief_id)
    if view is None:
        raise HTTPException(status_code=404, detail="brief_not_found")
    return to_card_out(view)


@router.patch("/{brief_id}")
async def edit_brief(
    brief_id: int,
    data: BriefEditIn,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> BriefEditOut:
    """Применить правки `номер → значение` к брифу и вернуть обновлённую карточку."""
    view, unknown = await apply_brief_edits(session, DEFAULT_ACCOUNT_ID, brief_id, data.edits)
    if view is None:
        raise HTTPException(status_code=404, detail="brief_not_found")
    await session.commit()
    card = to_card_out(view)
    return BriefEditOut(**card.model_dump(), unknown=unknown)


async def launch_brief_response(
    session: AsyncSession,
    brief_id: int,
    ad_account_id: int | None,
    *,
    allow_relaunch: bool = False,
) -> CreativeLaunchOut:
    """Запустить кампанию без креатива — общая часть для бота и веб-админки.

    Продвижение готового поста, клипа или трека: объявлением служит сам объект.
    Требовать при этом картинку было бы выдумкой, поэтому у таких брифов запуск
    отдельным действием.

    `ad_account_id` — кабинет, выбранный оператором. Не передан — ядро берёт
    кабинет по умолчанию и, если это невозможно (кабинетов нет или их
    несколько), отвечает 409 вместо угадывания. `allow_relaunch` — см.
    `LaunchIn.allow_relaunch`.
    """
    try:
        outcome = await launch_without_creative(
            session,
            DEFAULT_ACCOUNT_ID,
            brief_id,
            ad_account_id=ad_account_id,
            allow_relaunch=allow_relaunch,
        )
    except BriefNotFoundError as exc:
        raise HTTPException(status_code=404, detail="brief_not_found") from exc
    except BriefValidationError as exc:
        raise HTTPException(status_code=422, detail={"missing": exc.missing}) from exc
    except UnsupportedGoalError as exc:
        raise HTTPException(status_code=422, detail="goal_not_supported") from exc
    except SenlerNotConnectedError as exc:
        raise HTTPException(status_code=422, detail="senler_not_connected") from exc
    except TermNotSetError as exc:
        raise HTTPException(status_code=422, detail="term_not_set") from exc
    except BudgetBelowMinimumError as exc:
        raise HTTPException(status_code=422, detail="budget_below_minimum") from exc
    except AdAccountClientMismatchError as exc:
        raise HTTPException(status_code=409, detail="ad_account_client_mismatch") from exc
    except AdvertiserMismatchError as exc:
        raise HTTPException(status_code=409, detail="advertiser_mismatch") from exc
    except CampaignAlreadyExistsError as exc:
        raise HTTPException(status_code=409, detail="campaign_already_exists") from exc
    except NoAdAccountError as exc:
        raise HTTPException(status_code=409, detail="no_ad_account") from exc
    except AmbiguousAdAccountError as exc:
        raise HTTPException(status_code=409, detail="ambiguous_ad_account") from exc
    except AccountNotFoundError as exc:
        raise HTTPException(status_code=404, detail="ad_account_not_found") from exc
    except (TokenUnavailableError, NotConfiguredError) as exc:
        raise HTTPException(status_code=409, detail="ad_account_token_unavailable") from exc
    await session.commit()
    return CreativeLaunchOut(
        campaign_status=outcome.campaign_status,
        campaign_id=outcome.campaign_id,
        message=outcome.message,
        in_vk=outcome.in_vk,
    )


@router.post("/{brief_id}/launch", status_code=201)
async def launch_brief(
    brief_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    data: LaunchIn | None = None,
) -> CreativeLaunchOut:
    """Запустить кампанию без креатива — для площадок, которым он не нужен."""
    ad_account_id = data.ad_account_id if data is not None else None
    allow_relaunch = data.allow_relaunch if data is not None else False
    return await launch_brief_response(
        session, brief_id, ad_account_id, allow_relaunch=allow_relaunch
    )


@router.post("/{brief_id}/creative", status_code=201)
async def upload_creative(
    brief_id: Id,
    data: CreativeIn,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> CreativeLaunchOut:
    """Принять креатив (триггер запуска РК): валидировать, сохранить, создать кампанию."""
    try:
        outcome = await intake_creative(
            session,
            DEFAULT_ACCOUNT_ID,
            brief_id,
            media_b64=data.media_b64,
            media_type=data.media_type,
            width=data.width,
            height=data.height,
            material_id=data.material_id,
            title=data.title,
            body=data.body,
            hashtags=data.hashtags,
            ad_account_id=data.ad_account_id,
            goal=data.goal,
            allow_relaunch=data.allow_relaunch,
        )
    except CreativeError as exc:
        raise creative_http_error(exc) from exc
    except HashtagError as exc:
        raise hashtag_http_error(exc) from exc
    except BriefNotFoundError as exc:
        raise HTTPException(status_code=404, detail="brief_not_found") from exc
    except BriefValidationError as exc:
        raise HTTPException(status_code=422, detail={"missing": exc.missing}) from exc
    except UnsupportedGoalError as exc:
        raise HTTPException(status_code=422, detail="goal_not_supported") from exc
    except SenlerNotConnectedError as exc:
        raise HTTPException(status_code=422, detail="senler_not_connected") from exc
    except TermNotSetError as exc:
        raise HTTPException(status_code=422, detail="term_not_set") from exc
    except BudgetBelowMinimumError as exc:
        raise HTTPException(status_code=422, detail="budget_below_minimum") from exc
    except AdAccountClientMismatchError as exc:
        raise HTTPException(status_code=409, detail="ad_account_client_mismatch") from exc
    except AdvertiserMismatchError as exc:
        raise HTTPException(status_code=409, detail="advertiser_mismatch") from exc
    except CampaignAlreadyExistsError as exc:
        raise HTTPException(status_code=409, detail="campaign_already_exists") from exc
    except NoAdAccountError as exc:
        raise HTTPException(status_code=409, detail="no_ad_account") from exc
    except AmbiguousAdAccountError as exc:
        raise HTTPException(status_code=409, detail="ambiguous_ad_account") from exc
    except AccountNotFoundError as exc:
        raise HTTPException(status_code=404, detail="ad_account_not_found") from exc
    except (TokenUnavailableError, NotConfiguredError) as exc:
        raise HTTPException(status_code=409, detail="ad_account_token_unavailable") from exc
    await session.commit()
    return CreativeLaunchOut(
        campaign_status=outcome.campaign_status,
        campaign_id=outcome.campaign_id,
        message=outcome.message,
        in_vk=outcome.in_vk,
    )
