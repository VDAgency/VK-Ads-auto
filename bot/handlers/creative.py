"""Загрузка креатива под бриф: медиа → описание → отправка (триггер запуска РК).

Тонкий хендлер: бот принимает фото/видео и описание, скачивает медиа из Telegram,
кодирует base64 и шлёт в ядро (`POST /briefs/{id}/creative`) — вся раскладка/запуск
на стороне ядра (spec 2026-07-17). Боевой запуск VK заблокирован агентским статусом —
ядро возвращает статус `prepared` и честный текст.
"""

from __future__ import annotations

import base64
import contextlib
import logging
from html import escape as _escape
from typing import Any

from aiogram import Bot, F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from services.brief_parser import parse_budget, parse_term
from services.goals import launch_goals
from services.launch import balance_below_daily_budget, daily_budget_rub_from_amount
from services.mapping import campaign_dates

from bot import api_client, screen
from bot.access import OperatorOnly
from bot.api_client import (
    AdAccountItem,
    AgencyCabinetRejected,
    BriefCard,
    BriefNotFound,
    CampaignAlreadyExists,
    CoreUnavailable,
    CreativeRejected,
    CreativeResult,
    HashtagRejected,
)
from bot.handlers.clients import material_label
from bot.keyboards import (
    ad_account_pick_keyboard,
    buttons,
    cabinet_create_confirm_keyboard,
    creative_confirm_keyboard,
    hashtags_choice_keyboard,
    hashtags_skip_keyboard,
    launch_goal_keyboard,
    launch_retry_keyboard,
    relaunch_confirm_keyboard,
    relaunch_confirm_keyboard_no_creative,
)
from bot.states import LaunchCampaign, UploadCreative
from bot.ui import ask, button, keyboard, page_note, page_row, plain

logger = logging.getLogger(__name__)

router = Router(name="creative")
router.message.filter(OperatorOnly())
router.callback_query.filter(OperatorOnly())

_UNAVAILABLE = "Сервис временно недоступен, попробуйте позже."
_NOT_FOUND = "Анкета не найдена."
# Лимит бота на скачивание файла из Telegram (getFile) — 20 МБ.
_MAX_TG_BYTES = 20 * 1024 * 1024
_ASK_MEDIA = (
    "🖼 Пришлите фото или видео для рекламы одним сообщением, не больше 20 МБ. "
    "Или возьмите файл из материалов клиента."
)
_ASK_DESCRIPTION = (
    "✍️ Теперь текст рекламы. Первая строка станет заголовком (до 40 символов), остальное "
    "текстом (до 220). Если текст не нужен, отправьте «-»."
)
# Шаг «хэштеги» (Task 5, spec 2026-09-19-block1-remaining-gaps §B) — между описанием
# и подтверждением запуска: единственный вызов ядра должен нести готовую строку.
_ASK_HASHTAGS_CHOICE = "Добавить хэштеги к тексту объявления?"
_ASK_HASHTAGS_INPUT = (
    "Пришлите хэштеги через пробел или запятую, например: кофе утро. «#» можно не ставить."
)
_IMAGE_AS_FILE = (
    "⚠️ Картинка или видео пришли файлом, так VK их не примет. Отправьте ещё раз как фото или "
    "видео: при отправке включите «Сжать изображение» или выберите снимок из галереи."
)
_LAUNCHING = "⏳ Создаю кампанию. Это может занять несколько минут, дождитесь ответа."
_TOO_BIG = (
    "⚠️ Файл больше 20 МБ, Telegram не даёт боту его скачать. Пришлите файл поменьше или "
    "добавьте его в материалы клиента через панель управления."
)
_ASK_CABINET = "В каком рекламном кабинете создаём кампанию?"
NO_CABINETS = (
    "⚠️ У клиента ещё нет рекламного кабинета, создавать рекламу негде.\n\n"
    "Подключите рекламный кабинет, затем вернитесь к анкете."
)
NO_LIVE_CABINETS = (
    "⚠️ VK сейчас не принимает ключи рекламного кабинета.\n\n"
    "Откройте подключение и введите новые ключи, затем вернитесь к анкете."
)

# Цели рекламы: код, подпись кнопки, реализована ли. Список и названия — из
# services.goals.launch_goals() (единый источник для бота и веб-кабинета,
# CLAUDE.md §1.3: список не должен жить в обработчике канала); эмодзи — уже
# кнопочная разметка, чисто бот-презентация, поэтому остаётся здесь. Нереализованную
# цель показываем «серой» — оператор видит план, но выбрать не может: кнопка ведёт
# на «goal:soon», а не на реальный код цели.
_GOAL_EMOJI: dict[str, str] = {
    "subscribers": "👥 ",
    "messages": "✉️ ",
    "lead_form": "📝 ",
    "senler": "🤖 ",
}
GOALS: list[tuple[str, str, bool]] = [
    (goal.code, _GOAL_EMOJI.get(goal.code, "") + goal.title, goal.implemented)
    for goal in launch_goals()
]

# Те же цели без эмодзи и без разметки кнопок — для карточки подтверждения запуска
# (Т3, spec 2026-08-25-cabinet-client-binding-design §2: «цель по-русски»). Считаем
# из launch_goals(), а не дублируем текстом, чтобы подписи не могли разойтись.
GOAL_LABELS: dict[str, str] = {goal.code: goal.title for goal in launch_goals()}

# Статус кампании (`Campaign.status`, задача 6) по-русски, женский род («кампания
# подготовлена») — отдельно от `_STATUS_RU` статусов брифа в
# `bot/handlers/brief_card.py` и от `_STATUS_HINT` кабинета в
# `bot/handlers/stats.py` (мужской род, «кабинет подготовлен»): разное
# согласование, общий словарь смешал бы формулировки.
_CAMPAIGN_STATUS_RU = {
    "prepared": "готова, показы выключены",
    "launched": "показы идут",
    "moderation": "на модерации",
    "stopped": "остановлена",
    "failed": "не создалась",
}


def connect_keyboard(client_id: int | None) -> InlineKeyboardMarkup:
    """Выход с экрана «рекламного кабинета нет»: подключить его или открыть список."""
    rows = [("🔌 Подключить кабинет клиента", f"go:conn:{client_id}")] if client_id else []
    return buttons(*rows, ("💼 Рекламные кабинеты", "go:cabinets"))


def brief_keyboard(brief_id: int) -> InlineKeyboardMarkup:
    return buttons(("📄 Вернуться к анкете", f"brief:{brief_id}"))


async def show_created(message: Message, result: CreativeResult) -> None:
    """Кампания создана остановленной: показы включает отдельная кнопка (spec §7)."""
    rows = []
    if result.campaign_status == "prepared":
        rows.append(("▶️ Включить показы", f"go:start:{result.campaign_id}"))
    rows.append(("📋 Открыть кампанию", f"go:campaign:{result.campaign_id}"))
    await screen.show(
        message, plain(result.message), buttons(*rows), back="go:campaigns", howto="start_ads"
    )


async def _relaunch_notice_text(brief_id: int) -> str:
    """Текст уведомления 409 `campaign_already_exists` (задача 6) со статусом
    существующей кампании — берём из свежей карточки брифа (`card.campaign_status`),
    409-деталь ядра его не несёт (строковый код, как у прочих отказов запуска).
    """
    status = None
    with contextlib.suppress(BriefNotFound, CoreUnavailable):
        card = await api_client.get_brief(brief_id)
        status = card.campaign_status
    status_ru = _CAMPAIGN_STATUS_RU.get(status or "", status) if status else None
    suffix = f" (статус: {status_ru})" if status_ru else ""
    return f"⚠️ По этой анкете уже есть кампания{suffix}. Создать ещё одну?"


async def _offer_relaunch(message: Message, brief_id: int) -> None:
    """409 `campaign_already_exists` в сценарии с креативом: показать статус
    существующей кампании и явно спросить, запускать ли ещё одну."""
    await screen.show(
        message,
        await _relaunch_notice_text(brief_id),
        reply_markup=relaunch_confirm_keyboard(brief_id),
    )


async def offer_relaunch_without_creative(
    message: Message, brief_id: int, ad_account_id: int
) -> None:
    """То же самое, но для сценария без креатива (`bot/handlers/brief_card.py`):
    нет FSM, оба id уходят в `callback_data` клавиатуры, поэтому используется
    отдельная клавиатура (`relaunch_confirm_keyboard_no_creative`). Публичная —
    вызывается из другого модуля хендлеров, как и
    `create_cabinet_or_report`/`offer_cabinet_creation`.
    """
    await screen.show(
        message,
        await _relaunch_notice_text(brief_id),
        reply_markup=relaunch_confirm_keyboard_no_creative(brief_id, ad_account_id),
    )


# --- C1: предложение завести клиенту кабинет автоматически ---------------------
#
# Шаг общий для обоих сценариев запуска (с креативом — `start_creative` ниже, без
# него — `bot/handlers/brief_card.py:launch_without_creative`), поэтому живёт здесь:
# `brief_card.py` уже зависит от этого модуля (`GOAL_LABELS`, `render_launch_confirmation`).

_CABINET_CREATE_HEADER = "🏢 <b>У клиента ещё нет своего рекламного кабинета</b>"
_CABINET_CREATE_EXPLAIN = (
    "Создадим его в вашем агентстве VK Рекламы, и реклама клиента пойдёт из него, отдельно "
    "от остальных."
)
_CABINET_CREATE_HINT = "Можно создать рекламный кабинет сейчас или выбрать готовый."
# ИНН отсутствует — создание не предлагаем вовсе (прямое требование ревью), но это
# лишь предупреждение: поток продолжается обычным выбором кабинета. Строгий отказ
# здесь заблокировал бы вообще все запуски, пока агентский статус VK не подтверждён
# (общие кабинеты — единственный работающий путь сегодня, `vk_agency_confirmed`
# по умолчанию выключен, docs/superpowers/plans/2026-08-25-agency-cabinets.md).
# Само предупреждение показывается только когда `vk_agency_confirmed` включён —
# `offer_cabinet_creation` ниже выходит раньше, чем добраться сюда, иначе оно
# сыпалось бы на каждом запуске (ревью ветки: сегодня почти все кабинеты общие).
_NO_TAX_ID_FOR_CABINET = (
    "ℹ️ У клиента не указан ИНН, поэтому отдельный рекламный кабинет создать нельзя: так "
    "требует закон о рекламе. Впишите ИНН в анкету. Пока продолжаем с общим кабинетом, если "
    "он есть."
)
_NO_NAME_FOR_CABINET = (
    "ℹ️ У клиента не указано имя или название, поэтому создать рекламный кабинет не получится. "
    "Впишите его в анкету. Пока продолжаем с общим кабинетом, если он есть."
)
_CABINET_CREATED = "✅ Рекламный кабинет создан и подключён."
_CABINET_ALREADY_EXISTS = "ℹ️ У клиента уже есть свой рекламный кабинет, берём его."


def _variant_label(variant: str) -> str:
    """Тип лица рекламодателя для карточки создания кабинета — тот же корень
    формулировки, что `_VARIANT_RU` в `bot/handlers/brief_card.py:_render_card`."""
    return "частное лицо" if variant == "individual" else "бизнес"


def render_cabinet_create_card(card: BriefCard) -> str:
    """Карточка предложения завести клиенту кабинет автоматически (C1): кто
    рекламодатель, какое имя получит кабинет, зачем это вообще делается.

    Экранируем то же самое, что и `render_launch_confirmation` — данные клиента
    приходят из брифа и могут содержать `<`/`&`. Имя кабинета показываем без
    ниши: бот её не вычисляет (см. `services/agency_cabinets.py::_cabinet_name` —
    автоопределение ниши по категории сообщества намеренно не реализовано),
    поэтому превью честно совпадает с тем, что реально уйдёт в VK.
    """
    full_name = _escape(card.client_name or "не указано")
    tax_id = _escape(_tax_id(card) or "не указан")
    variant_label = _variant_label(card.variant)
    lines = [
        _CABINET_CREATE_HEADER,
        "",
        f"👤 Рекламодатель: {full_name} ({variant_label})",
        f"🧾 ИНН: {tax_id}",
        f"🏷 Рекламный кабинет назовём: «{full_name}»",
        "",
        _CABINET_CREATE_EXPLAIN,
        "",
        _CABINET_CREATE_HINT,
    ]
    return "\n".join(lines)


async def offer_cabinet_creation(message: Message, card: BriefCard, *, action: str) -> bool:
    """Показать шаг C1, если он нужен, перед выбором кабинета.

    `True` — показана карточка создания с кнопками, вызывающая сторона должна
    остановиться и ждать решение оператора (`cabcreate:*`/`cabcreate_skip:*`
    ниже). `False` — шаг не нужен (у клиента уже есть свой кабинет, флаг
    `vk_agency_confirmed` выключен либо у брифа нет привязанного клиента) либо
    ИНН/имя не хватает: тогда честно предупреждаем, но поток продолжается
    обычным выбором кабинета — строгий отказ здесь заблокировал бы все запуски,
    пока агентский статус VK не подтверждён.

    Все предусловия решает ядро (`card.cabinet_step_*`,
    `services.agency_cabinets.cabinet_step_state`) — бот больше не читает
    `vk_agency_confirmed` и не разбирает бриф сам (CLAUDE.md §1.3). Без этого
    шаг C1 показывался бы на каждом запуске — сегодня почти все кабинеты общие
    (привязка к клиентам появилась совсем недавно), значит практически весь
    трафик получал бы лишнюю карточку (или ложное предупреждение про
    недостающий ИНН) вместо прежнего прямого перехода к выбору кабинета
    (ревью ветки).
    """
    if not card.cabinet_step_available or card.cabinet_step_own_cabinet_exists:
        return False
    if card.cabinet_step_blocked_reason == "missing_name":
        screen.note(message, _NO_NAME_FOR_CABINET)
        return False
    if card.cabinet_step_blocked_reason == "missing_tax_id":
        screen.note(message, _NO_TAX_ID_FOR_CABINET)
        return False
    await screen.show(
        message,
        render_cabinet_create_card(card),
        parse_mode="HTML",
        reply_markup=cabinet_create_confirm_keyboard(card.brief_id, action),
        back=f"brief:{card.brief_id}",
    )
    return True


async def create_cabinet_or_report(
    message: Message, brief_id: int
) -> tuple[BriefCard, list[AdAccountItem]] | None:
    """Оператор нажал «Создать кабинет» — попросить ядро завести его и вернуть
    свежие бриф + список кабинетов. `None` — не получилось, причина уже
    показана оператору; вызывающая сторона ничего больше не делает («Назад» ведёт в
    карточку анкеты, оттуда шаг можно пройти заново и выбрать кабинет вручную).

    Перед вызовом ядра бриф запрашивается заново, а «своего кабинета уже нет»
    перепроверяется через свежий `card.cabinet_step_own_cabinet_exists`
    (ревью ветки §4): клавиатура после успеха из чата не убирается, а сама
    операция — три последовательных запроса в VK, так что повторное нажатие
    вполне реально. Если кабинет у клиента уже появился (с прошлого нажатия,
    которое успело завершиться), в VK второй раз не идём — иначе завели бы
    второго клиента агентства с отдельным токеном; вместо этого честно
    сообщаем и продолжаем с уже существующим кабинетом, как будто он и был
    результатом этого нажатия.
    """
    try:
        card = await api_client.get_brief(brief_id)
    except BriefNotFound:
        await screen.show(message, _NOT_FOUND)
        return None
    except CoreUnavailable:
        await screen.show(message, _UNAVAILABLE)
        return None

    # Данные брифа изменились между показом карточки и нажатием кнопки
    # (например, ИНН стёрли правкой, или у брифа вовсе пропал клиент) — честно
    # останавливаемся, а не идём в ядро с заведомо отказным запросом. Причина —
    # уже готовое решение ядра (`card.cabinet_step_blocked_reason`), бот сам
    # бриф не перепроверяет (CLAUDE.md §1.3).
    if card.client_id is None or card.cabinet_step_blocked_reason is not None:
        if card.cabinet_step_blocked_reason == "missing_name":
            await screen.show(message, _NO_NAME_FOR_CABINET)
        elif card.cabinet_step_blocked_reason == "missing_tax_id":
            await screen.show(message, _NO_TAX_ID_FOR_CABINET)
        else:
            await screen.show(message, _UNAVAILABLE)
        return None

    try:
        precheck_accounts = await api_client.list_ad_accounts(client_id=card.client_id)
    except CoreUnavailable:
        await screen.show(message, _UNAVAILABLE)
        return None
    if card.cabinet_step_own_cabinet_exists:
        screen.note(message, _CABINET_ALREADY_EXISTS)
        return card, precheck_accounts

    await screen.busy(message, "⏳ Создаю рекламный кабинет, это займёт до минуты…")
    try:
        await api_client.create_agency_cabinet(
            card.client_id, card.client_name or "", _tax_id(card)
        )
    except AgencyCabinetRejected as exc:
        await screen.show(message, f"❌ {exc.reason}")
        return None
    except CoreUnavailable:
        await screen.show(message, _UNAVAILABLE)
        return None

    screen.note(message, _CABINET_CREATED)
    try:
        fresh_card = await api_client.get_brief(brief_id)
        accounts = await api_client.list_ad_accounts(client_id=fresh_card.client_id)
    except BriefNotFound:
        await screen.show(message, _NOT_FOUND)
        return None
    except CoreUnavailable:
        await screen.show(message, _UNAVAILABLE)
        return None
    return fresh_card, accounts


@router.callback_query(F.data.startswith("creative:"))
async def start_creative(callback: CallbackQuery, state: FSMContext) -> None:
    """Начать запуск по кнопке карточки брифа: сперва кабинет, потом цель.

    Кабинет и цель спрашиваем ДО материалов (spec 2026-07-27 §9): если живого
    кабинета нет, оператор узнает об этом сразу, а не после выгрузки видео.

    Список кабинетов запрашивается для клиента ЭТОГО брифа (`client_id` брифа
    из его карточки), а не весь пул (spec 2026-08-25-cabinet-client-binding-design
    §Т3): оператору незачем видеть и тем более случайно выбрать кабинет, закреплённый
    за другим клиентом.
    """
    brief_id = int((callback.data or "").split(":", 1)[1])
    if not isinstance(callback.message, Message):
        await screen.ack(callback)
        return
    message = callback.message

    try:
        card = await api_client.get_brief(brief_id)
    except BriefNotFound:
        await screen.show(message, _NOT_FOUND)
        await screen.ack(callback)
        return
    except CoreUnavailable:
        await screen.show(message, _UNAVAILABLE)
        await screen.ack(callback)
        return

    try:
        accounts = await api_client.list_ad_accounts(client_id=card.client_id)
    except CoreUnavailable:
        await screen.show(message, _UNAVAILABLE)
        await screen.ack(callback)
        return

    if await offer_cabinet_creation(message, card, action="creative"):
        # Карточка создания кабинета показана (C1) — ждём решение оператора
        # (`cabcreate:creative:*`/`cabcreate_skip:creative:*` ниже).
        await screen.ack(callback)
        return

    await _continue_cabinet_choice(message, state, brief_id, card, accounts)
    await screen.ack(callback)


async def _continue_cabinet_choice(
    message: Message,
    state: FSMContext,
    brief_id: int,
    card: BriefCard,
    accounts: list[AdAccountItem],
) -> None:
    """Хвост выбора кабинета: общий для первого захода `start_creative` и для
    обоих исходов шага C1 (кабинет создан либо оператор выбрал вручную)."""
    usable = [item for item in accounts if item.is_usable]
    if not accounts:
        await screen.show(message, NO_CABINETS, connect_keyboard(card.client_id))
        return
    if not usable:
        await screen.show(message, NO_LIVE_CABINETS, connect_keyboard(card.client_id))
        return

    await state.set_state(LaunchCampaign.choosing_cabinet)
    # `client_id` брифа остаётся в FSM, чтобы `picked_cabinet` ниже мог им
    # воспользоваться при повторном запросе списка — тот же принцип фильтрации,
    # что уже применён в этом самом вызове (ревью операторского опыта §2.5).
    await state.update_data(brief_id=brief_id, client_id=card.client_id)
    if len(usable) == 1:
        # Один кабинет — выбирать не из чего, но подтверждение показываем:
        # оператор должен видеть, куда именно уедет кампания.
        await _ask_goal(message, state, brief_id, usable[0])
    else:
        await screen.show(
            message,
            _ASK_CABINET,
            reply_markup=ad_account_pick_keyboard(
                [(item.id, item.title) for item in usable],
                f"launch:{brief_id}",
            ),
        )


@router.callback_query(F.data.startswith("cabcreate:creative:"))
async def confirm_cabinet_create_for_creative(callback: CallbackQuery, state: FSMContext) -> None:
    """Оператор подтвердил создание кабинета в сценарии с креативом (C1)."""
    brief_id = int((callback.data or "").rsplit(":", 1)[1])
    if not isinstance(callback.message, Message):
        await screen.ack(callback)
        return
    message = callback.message
    await screen.ack(callback)

    result = await create_cabinet_or_report(message, brief_id)
    if result is not None:
        card, accounts = result
        await _continue_cabinet_choice(message, state, brief_id, card, accounts)


@router.callback_query(F.data.startswith("cabcreate_skip:creative:"))
async def skip_cabinet_create_for_creative(callback: CallbackQuery, state: FSMContext) -> None:
    """Оператор отказался от автосоздания — выбираем кабинет вручную, как раньше."""
    brief_id = int((callback.data or "").rsplit(":", 1)[1])
    if not isinstance(callback.message, Message):
        await screen.ack(callback)
        return
    message = callback.message

    try:
        card = await api_client.get_brief(brief_id)
    except BriefNotFound:
        await screen.show(message, _NOT_FOUND)
        await screen.ack(callback)
        return
    except CoreUnavailable:
        await screen.show(message, _UNAVAILABLE)
        await screen.ack(callback)
        return
    try:
        accounts = await api_client.list_ad_accounts(client_id=card.client_id)
    except CoreUnavailable:
        await screen.show(message, _UNAVAILABLE)
        await screen.ack(callback)
        return

    await _continue_cabinet_choice(message, state, brief_id, card, accounts)
    await screen.ack(callback)


async def _ask_goal(
    message: Message, state: FSMContext, brief_id: int, account: AdAccountItem
) -> None:
    """Запомнить кабинет и предложить выбрать цель рекламы.

    Запоминаем не только id, но и поля кабинета, нужные карточке подтверждения
    (`render_launch_confirmation`) на шаге `got_description` — там кабинет заново
    не запрашивается, чтобы не показывать оператору данные, которые могли смениться
    прямо во время загрузки материалов.

    `account.title` — заголовок рекламного кабинета из VK, он может содержать `<`/`&`.
    Сообщение отправляется с `parse_mode="HTML"`, поэтому заголовок обязан пройти
    через `html.escape` — иначе Telegram отклоняет весь `sendMessage`, а aiogram
    эту ошибку молча глотает: оператор не получает вообще никакого ответа. Тот же
    дефект и то же лечение, что в `bot/handlers/surfaces.py`.
    """
    await state.update_data(
        ad_account_id=account.id,
        ad_account_title=account.title,
        ad_account_external_id=account.external_id,
        ad_account_advertiser_kind=account.advertiser_kind,
        ad_account_advertiser_name=account.advertiser_name,
        ad_account_advertiser_inn=account.advertiser_inn,
        ad_account_client_id=account.client_id,
        ad_account_client_name=account.client_name,
    )
    await state.set_state(LaunchCampaign.choosing_goal)
    await screen.show(
        message,
        f"Рекламный кабинет: <b>{_escape(account.title)}</b>\n\nВыберите цель рекламы:",
        parse_mode="HTML",
        reply_markup=launch_goal_keyboard(brief_id, GOALS),
        back=f"brief:{brief_id}",
    )


def _fallback_account(ad_account_id: int) -> AdAccountItem:
    """Кабинет пропал из списка между показом клавиатуры и нажатием (редкая гонка) —
    минимальная заглушка, лишь бы карточка не падала. Настоящая сверка — на ядре."""
    return AdAccountItem(
        id=ad_account_id,
        title="выбранный кабинет",
        external_id="",
        username=None,
        token_tail="",
        advertiser_kind="owner",
        advertiser_name=None,
        advertiser_inn=None,
        status="active",
        health="unknown",
        health_checked_at=None,
        health_error=None,
        balance_rub=None,
        is_usable=True,
    )


@router.callback_query(
    F.data.startswith("adacc:launch:"), StateFilter(LaunchCampaign.choosing_cabinet)
)
async def picked_cabinet(callback: CallbackQuery, state: FSMContext) -> None:
    """Оператор выбрал кабинет — переходим к цели.

    Список перезапрашивается для клиента ЭТОГО брифа (`client_id`, сохранённый
    в FSM в `start_creative`), а не всего пула (ревью операторского опыта §2.5,
    тот же дефект и то же выравнивание, что в
    `bot/handlers/brief_card.py:picked_cabinet_for_launch`).
    """
    parts = (callback.data or "").split(":")
    brief_id, ad_account_id = int(parts[2]), int(parts[3])
    if isinstance(callback.message, Message):
        data = await state.get_data()
        try:
            accounts = await api_client.list_ad_accounts(client_id=data.get("client_id"))
        except CoreUnavailable:
            await screen.show(callback.message, _UNAVAILABLE)
            await screen.ack(callback)
            return
        account = next(
            (a for a in accounts if a.id == ad_account_id), _fallback_account(ad_account_id)
        )
        await _ask_goal(callback.message, state, brief_id, account)
    await screen.ack(callback)


@router.callback_query(F.data == "goal:soon")
async def goal_not_ready(callback: CallbackQuery) -> None:
    """Цель ещё не реализована — говорим честно, вместо подмены на «подписчиков».

    Сейчас реализованы все четыре цели из `GOALS` — эта ветка недостижима из
    текущей клавиатуры, но остаётся на будущее: следующая ещё не готовая цель
    снова попадёт сюда, а не будет молча подменена.
    """
    await screen.ack(
        callback,
        "Эта цель пока недоступна. Доступны «Подписчики», "
        "«Сообщения в сообщество», «Заявки — лид-форма» и «Заявка через Senler».",
        show_alert=True,
    )


@router.callback_query(F.data.startswith("goal:"), StateFilter(LaunchCampaign.choosing_goal))
async def picked_goal(callback: CallbackQuery, state: FSMContext) -> None:
    """Цель выбрана — только теперь просим материалы."""
    parts = (callback.data or "").split(":")
    goal = parts[1]
    await state.update_data(goal=goal)
    await state.set_state(UploadCreative.waiting_media)
    await screen.show(callback, _ASK_MEDIA, buttons(_FROM_MATERIALS))


# --- файл из материалов клиента ---------------------------------------------------

_FROM_MATERIALS = ("🖼 Взять из материалов клиента", "crmat:1")
_MATERIALS_PER_PAGE = 8


@router.callback_query(F.data.regexp(r"^crmat:\d+$"), StateFilter(UploadCreative.waiting_media))
async def choose_material(callback: CallbackQuery, state: FSMContext) -> None:
    """Показать файлы клиента. Фото или видео сообщением на этом шаге тоже принимается."""
    client_id = (await state.get_data()).get("client_id")
    data = await ask(callback, "GET", f"/clients/{client_id}/materials", retry=callback.data)
    if data is None:
        return
    items = data["items"]
    if not items:
        await screen.show(callback, "У клиента пока нет файлов. Пришлите фото или видео сюда.")
        return
    pages = -(-len(items) // _MATERIALS_PER_PAGE)
    page = max(1, min(int((callback.data or "").rsplit(":", 1)[1]), pages))
    shown = items[(page - 1) * _MATERIALS_PER_PAGE : page * _MATERIALS_PER_PAGE]
    rows = [[button(material_label(item), f"crmat:use:{item['id']}")] for item in shown]
    rows += page_row(page, pages, "crmat:{page}")
    await screen.show(
        callback,
        f"🖼 Какой файл взять в рекламу? Можно и прислать новый.{page_note(page, pages)}",
        keyboard(rows),
    )


@router.callback_query(F.data.regexp(r"^crmat:use:\d+$"), StateFilter(UploadCreative.waiting_media))
async def picked_material(callback: CallbackQuery, state: FSMContext) -> None:
    await state.update_data(material_id=int((callback.data or "").rsplit(":", 1)[1]), file_id=None)
    await state.set_state(UploadCreative.waiting_description)
    await screen.show(callback, _ASK_DESCRIPTION)


@router.message(StateFilter(UploadCreative.waiting_media))
async def got_media(message: Message, state: FSMContext) -> None:
    """Принять фото/видео: запомнить файл и попросить описание."""
    if message.photo:
        photo = message.photo[-1]
        media_type, file_id = "photo", photo.file_id
        width, height, size = photo.width, photo.height, photo.file_size or 0
    elif message.video:
        video = message.video
        media_type, file_id = "video", video.file_id
        width, height, size = video.width, video.height, video.file_size or 0
    else:
        text = _IMAGE_AS_FILE if message.document else _ASK_MEDIA
        await screen.show(message, text, buttons(_FROM_MATERIALS))
        return

    if size > _MAX_TG_BYTES:
        await screen.show(message, _TOO_BIG)
        return

    await state.update_data(
        file_id=file_id, media_type=media_type, width=width, height=height, material_id=None
    )
    await state.set_state(UploadCreative.waiting_description)
    await screen.show(message, _ASK_DESCRIPTION)


def _split_description(text: str) -> tuple[str, str]:
    """Первая строка → заголовок, остальное → текст. «-» → без описания."""
    if text.strip() == "-":
        return "", ""
    parts = text.split("\n", 1)
    title = parts[0].strip()
    body = parts[1].strip() if len(parts) > 1 else ""
    return title, body


def _field_value(card: BriefCard, *labels: str) -> str:
    """Значение первого поля брифа с одной из подписей (individual/community расходятся)."""
    for field in card.fields:
        if field.label in labels:
            return field.value
    return ""


def _tax_id(card: BriefCard) -> str:
    """ИНН клиента из брифа. Подпись поля разная у вариантов («ИНН» /
    «ИНН / ОГРН / ОГРНИП», services/brief_fields.py) — обе начинаются с «ИНН»."""
    for field in card.fields:
        if field.label.startswith("ИНН"):
            return field.value
    return ""


def _advertiser_line(account: AdAccountItem) -> str:
    """Конечный рекламодатель кабинета — та же логика, что в списке кабинетов
    (`bot/handlers/ad_accounts.py:_account_line`), продублирована здесь намеренно:
    импорт приватной функции другого хендлера создал бы скрытую связь между
    модулями разных задач владения."""
    if account.advertiser_kind == "third_party":
        name = account.advertiser_name or "не указан"
        inn = f", ИНН {account.advertiser_inn}" if account.advertiser_inn else ""
        return f"{name}{inn}"
    return "владелец кабинета (реклама от своего имени)"


def _binding_line(account: AdAccountItem) -> str:
    """Закреплён ли кабинет за клиентом — тот же корень формулировки, что в
    /cabinets (`bot/handlers/ad_accounts.py:_client_binding_label`: «кабинет
    общий — доступен любому клиенту»), для единого языка бота (ревью
    операторского опыта §2.4: раньше здесь звучало «не закреплён», а в
    /cabinets — «общий», хотя этот комментарий утверждал обратное). Здесь фраза
    не дословная — это самостоятельное предложение карточки подтверждения
    оплаты, а не продолжение строки списка, плюс совет проверить счёт."""
    if account.client_id is None:
        return (
            "Рекламный кабинет общий, доступен любому клиенту. Проверьте, что деньги спишутся "
            "с нужного счёта."
        )
    if account.client_name:
        return f"Рекламный кабинет закреплён за клиентом: {_escape(account.client_name)}."
    return "Рекламный кабинет закреплён за этим клиентом."


_BALANCE_WARNING = (
    "⚠️ Денег на балансе меньше, чем нужно на день. Создать кампанию можно, но перед "
    "включением показов пополните рекламный кабинет в VK."
)


def _balance_line(account: AdAccountItem, card: BriefCard) -> str | None:
    """Строка баланса кабинета для карточки подтверждения запуска (C2).

    Баланс неизвестен (VK не ответил, свежий кабинет) — строку не показываем,
    та же логика, что в /cabinets (`bot/handlers/ad_accounts.py:_account_line`).
    Предупреждаем, если баланса меньше дневного бюджета брифа, но НЕ блокируем
    запуск (план 2026-08-25, «Баланс» в таблице решений) — решение оператора.

    Само правило сравнения — `services.launch.balance_below_daily_budget`
    (перенос, ревью: раньше решение жило здесь же, локальной проверкой; теперь
    оно одно на оба канала). Бот лишь разбирает сырую строку бюджета брифа
    (`services.brief_parser.parse_budget`) — сравнение и деление на срок
    кампании считает `services.launch`.
    """
    if not account.balance_rub:
        return None
    try:
        balance = float(account.balance_rub)
    except ValueError:
        return None
    line = f"💳 Баланс кабинета: {_escape(account.balance_rub)} ₽"
    amount, needs_discussion = parse_budget(_field_value(card, "Бюджет"))
    term_days = parse_term(_field_value(card, "Срок / период"))
    if balance_below_daily_budget(balance, amount, needs_discussion, term_days):
        line += "\n" + _BALANCE_WARNING
    return line


def _format_rub(value: float) -> str:
    """Целое число рублей с пробелом-разделителем тысяч («10 000», не «10000»)."""
    return f"{value:,.0f}".replace(",", " ")


def _term_line(card: BriefCard) -> str:
    """Дневной лимит и последний день рекламы — те же числа, что уйдут на площадку."""
    term_days = parse_term(_field_value(card, "Срок / период"))
    _, end = campaign_dates(term_days)
    if end is None:
        return (
            "⚠️ Срок не распознан. VK не примет кампанию. Впишите срок в анкету, "
            "например «2 недели» или «10 дней»."
        )
    line = f"📅 Последний день рекламы: {end:%d.%m.%Y} включительно"
    amount, needs_discussion = parse_budget(_field_value(card, "Бюджет"))
    daily_budget = daily_budget_rub_from_amount(amount, needs_discussion, term_days)
    if daily_budget is not None:
        line += f" · до {_format_rub(daily_budget)} ₽ в день"
    return line


def _budget_minimum_line(card: BriefCard) -> str | None:
    """Предупреждение, что дневной бюджет брифа ниже минимума площадки (задача 7,
    spec §C) — теми же числами, которые реальный запуск сравнит с минимумом
    (`services.launch_service._check_daily_budget_meets_minimum`). Показывается
    заранее, но кнопку подтверждения не прячет: оператор может сначала поднять
    бюджет правкой брифа, а может и отправить как есть и увидеть честный отказ.

    Бюджет «обсудить» (`daily_budget_rub_from_amount` вернул `None`) — сравнивать
    не с чем, строка не показывается.
    """
    amount, needs_discussion = parse_budget(_field_value(card, "Бюджет"))
    term_days = parse_term(_field_value(card, "Срок / период"))
    daily_budget = daily_budget_rub_from_amount(amount, needs_discussion, term_days)
    minimum = card.surface_min_daily_budget_rub
    if daily_budget is None or daily_budget >= minimum:
        return None
    surface = f"«{_escape(card.surface_title)}»" if card.surface_title else "этой площадки"
    return (
        f"⚠️ Дневной бюджет {_format_rub(daily_budget)} ₽ ниже минимума {surface}: "
        f"{_format_rub(minimum)} ₽. VK не примет кампанию, увеличьте бюджет в анкете."
    )


def render_launch_confirmation(card: BriefCard, account: AdAccountItem, goal_label: str) -> str:
    """Карточка подтверждения запуска — клиент, объект, цель, бюджет, кабинет,
    отметка соответствия (spec 2026-08-25-cabinet-client-binding-design §2).

    Одна и та же карточка для обоих сценариев запуска (с креативом и без) —
    вызывающая сторона добавляет только свой хвост. Ядро само отказывает при
    несовпадении ИНН/привязки (Т2) — карточка их не проверяет, только показывает,
    чтобы оператор мог сверить глазами до отправки (бот остаётся тонким).

    Экранируем каждое значение, пришедшее из брифа/VK/оператора: неэкранированный
    `<`/`&` в HTML-сообщении молча рушит всю отправку целиком (тот же дефект, что
    чинили для заголовка кабинета в `_ask_goal`).

    Показываем и распознанную площадку (`card.surface_title`, ревью операторского
    опыта §2.6) — она уже есть в карточке брифа (`bot/handlers/brief_card.py:
    _render_card`) рядом с этой же ссылкой на объект и заметно ускоряет сверку
    глазами: без неё оператор видит только сырую ссылку и не понимает, во что
    именно бот превратил формулировку клиента.

    Баланс кабинета — если он известен (C2, `_balance_line`): показываем и,
    если он меньше дневного бюджета брифа, спокойно предупреждаем, не блокируя
    запуск — решение остаётся за оператором.
    """
    client_name = _escape(card.client_name or "не указан")
    client_inn = _escape(_tax_id(card) or "не указан")
    object_url = _escape(
        _field_value(card, "Ссылка на страницу VK", "Ссылка на объект продвижения") or "не указана"
    )
    budget = _escape(_field_value(card, "Бюджет") or "не указан")
    term = _escape(_field_value(card, "Срок / период") or "не указан")
    advertiser = _escape(_advertiser_line(account))

    lines = [
        "📋 <b>Проверьте кампанию</b>",
        "",
        f"👤 Клиент: {client_name} · ИНН {client_inn}",
        f"🔗 Объект рекламы: {object_url}",
    ]
    if card.surface_title:
        lines.append(f"🎯 Площадка: {_escape(card.surface_title)}")
    lines += [
        f"🎯 Цель: {_escape(goal_label)}",
        f"💰 Бюджет: {budget} · срок: {term}",
        _term_line(card),
    ]
    budget_min_line = _budget_minimum_line(card)
    if budget_min_line:
        lines.append(budget_min_line)
    lines += [
        "",
        f"💼 Рекламный кабинет: {_escape(account.title)}",
        f"Конечный рекламодатель кабинета: {advertiser}",
        _binding_line(account),
    ]
    balance_line = _balance_line(account, card)
    if balance_line:
        lines.append(balance_line)
    return "\n".join(lines)


def _account_from_state(data: dict[str, Any]) -> AdAccountItem:
    """Восстановить кабинет, выбранный оператором в `_ask_goal`, из данных FSM."""
    return AdAccountItem(
        id=int(data["ad_account_id"]),
        title=str(data.get("ad_account_title", "")),
        external_id=str(data.get("ad_account_external_id", "")),
        username=None,
        token_tail="",
        advertiser_kind=str(data.get("ad_account_advertiser_kind", "owner")),
        advertiser_name=data.get("ad_account_advertiser_name"),
        advertiser_inn=data.get("ad_account_advertiser_inn"),
        status="active",
        health="unknown",
        health_checked_at=None,
        health_error=None,
        balance_rub=None,
        is_usable=True,
        client_id=data.get("ad_account_client_id"),
        client_name=data.get("ad_account_client_name"),
    )


@router.message(StateFilter(UploadCreative.waiting_description), F.text)
async def got_description(message: Message, state: FSMContext) -> None:
    """Принять описание и спросить про хэштеги (Task 5), прежде чем показать
    карточку подтверждения запуска (Т3)."""
    title, body = _split_description(message.text or "")
    await state.update_data(title=title, body=body)
    await state.set_state(UploadCreative.waiting_hashtags_choice)
    await screen.show(message, _ASK_HASHTAGS_CHOICE, reply_markup=hashtags_choice_keyboard())


@router.callback_query(
    F.data == "hashtags_add", StateFilter(UploadCreative.waiting_hashtags_choice)
)
async def ask_hashtags(callback: CallbackQuery, state: FSMContext) -> None:
    """Оператор решил добавить хэштеги — попросить строку."""
    await state.set_state(UploadCreative.waiting_hashtags)
    if isinstance(callback.message, Message):
        await screen.show(
            callback.message, _ASK_HASHTAGS_INPUT, reply_markup=hashtags_skip_keyboard()
        )
    await screen.ack(callback)


@router.callback_query(
    F.data == "hashtags_skip",
    StateFilter(UploadCreative.waiting_hashtags_choice, UploadCreative.waiting_hashtags),
)
async def skip_hashtags(callback: CallbackQuery, state: FSMContext) -> None:
    """«Без хэштегов» — работает и с шага выбора, и с шага ввода строки (после
    отказа ядра оператору не нужно печатать что-то, чтобы отказаться от затеи)."""
    await state.update_data(hashtags=None)
    if isinstance(callback.message, Message):
        await _show_launch_confirmation(callback.message, state)
    await screen.ack(callback)


@router.message(StateFilter(UploadCreative.waiting_hashtags), F.text)
async def got_hashtags(message: Message, state: FSMContext) -> None:
    """Принять строку хэштегов как есть — нормализация только на стороне ядра."""
    await state.update_data(hashtags=message.text or "")
    await _show_launch_confirmation(message, state)


async def _show_launch_confirmation(message: Message, state: FSMContext) -> None:
    """Показать карточку подтверждения запуска (Т3) — общий хвост для «без
    хэштегов» и «хэштеги приняты».

    Бриф запрашивается заново (а не берётся из FSM) — чтобы карточка показывала
    актуальные данные, даже если оператор успел их поправить, пока грузил материалы.
    """
    data = await state.get_data()
    brief_id = int(data["brief_id"])

    try:
        card = await api_client.get_brief(brief_id)
    except BriefNotFound:
        await state.clear()
        await screen.show(message, _NOT_FOUND)
        return
    except CoreUnavailable:
        # Не сбрасываем состояние: описание и хэштеги уже приняты.
        await screen.show(
            message,
            f"{_UNAVAILABLE}\n\nОписание и хэштеги сохранены.",
            buttons((screen.BTN_RETRY, "creative_review"), ("Без хэштегов", "hashtags_skip")),
        )
        return

    account = _account_from_state(data)
    goal_code = str(data.get("goal", ""))
    goal_label = GOAL_LABELS.get(goal_code, goal_code)
    title = str(data.get("title", ""))
    body = str(data.get("body", ""))
    hashtags = data.get("hashtags")

    lines = [render_launch_confirmation(card, account, goal_label), "", "Объявление:"]
    if title:
        lines.append(f"Заголовок: {_escape(title)}")
    if body:
        lines.append(f"Текст: {_escape(body)}")
    if not title and not body:
        lines.append("Без описания.")
    if hashtags:
        lines.append(f"Хэштеги: {_escape(str(hashtags))}")
    lines.append("")
    lines.append("Кампания создастся с выключенными показами, деньги тратиться не начнут.")
    await screen.show(
        message, "\n".join(lines), parse_mode="HTML", reply_markup=creative_confirm_keyboard()
    )


@router.callback_query(
    F.data == "creative_review",
    StateFilter(UploadCreative.waiting_hashtags_choice, UploadCreative.waiting_hashtags),
)
async def review_again(callback: CallbackQuery, state: FSMContext) -> None:
    """«Повторить» после сбоя ядра: карточка подтверждения с уже введёнными данными."""
    if isinstance(callback.message, Message):
        await _show_launch_confirmation(callback.message, state)
    await screen.ack(callback)


@router.callback_query(F.data == "creative_cancel")
async def cancel_creative(callback: CallbackQuery, state: FSMContext) -> None:
    """Отменить загрузку креатива."""
    await state.clear()
    if isinstance(callback.message, Message):
        await screen.show(callback.message, "Отменено.")
    await screen.ack(callback)


# Карточку подтверждения показывают эти два шага. Без фильтра старая кнопка запуска
# попадала сюда с пустым состоянием и падала на KeyError.
_CONFIRMING = StateFilter(UploadCreative.waiting_hashtags_choice, UploadCreative.waiting_hashtags)


async def _upload_creative_from_state(
    message: Message, state: FSMContext, bot: Bot, *, allow_relaunch: bool
) -> None:
    """Скачать медиа из Telegram, отправить в ядро → подготовка/запуск кампании.

    Общий хвост для первой отправки (`send_creative`) и для повтора после 409
    `campaign_already_exists` (`relaunch_creative`, задача 6) — во втором случае
    состояние НЕ сбрасывается на 409, поэтому те же медиа/описание/хэштеги можно
    отправить ещё раз с `allow_relaunch=True`, не прося оператора набрать их снова.
    """
    data = await state.get_data()
    await screen.busy(message, _LAUNCHING)
    material_id = data.get("material_id")
    try:
        buffer = await bot.download(data["file_id"]) if material_id is None else None
    except Exception as exc:  # noqa: BLE001 — сеть aiohttp бросает свои исключения
        # Только тип: в тексте ошибки бывает адрес файла с токеном бота.
        logger.warning("creative: media download failed: %s", type(exc).__name__)
        await screen.show(
            message,
            "⚠️ Не смог скачать файл из Telegram, кампания не создана.\n\n"
            "Материалы и описание сохранены.",
            launch_retry_keyboard("creative_send", "creative_cancel"),
        )
        return
    if buffer is None and material_id is None:
        await state.clear()
        await screen.show(message, _TOO_BIG)
        return
    media_b64 = base64.b64encode(buffer.read()).decode("ascii") if buffer is not None else None

    brief_id = int(data["brief_id"])
    try:
        result = await api_client.upload_creative(
            brief_id,
            media_b64,
            str(data.get("media_type", "")),
            int(data.get("width", 0)),
            int(data.get("height", 0)),
            str(data.get("title", "")),
            str(data.get("body", "")),
            ad_account_id=data.get("ad_account_id"),
            goal=data.get("goal"),
            hashtags=data.get("hashtags"),
            allow_relaunch=allow_relaunch,
            material_id=material_id,
        )
    except BriefNotFound:
        await state.clear()
        await screen.show(message, _NOT_FOUND)
    except HashtagRejected as exc:
        # Не сбрасываем весь сценарий: медиа и описание уже приняты, возвращаем
        # оператора именно к вводу хэштегов (Task 5, ambiguities resolved).
        await state.set_state(UploadCreative.waiting_hashtags)
        await screen.show(message, f"⚠️ {exc.reason}", reply_markup=hashtags_skip_keyboard())
    except CampaignAlreadyExists:
        # Состояние НЕ сбрасываем: тот же креатив/описание понадобится для
        # повтора («Запустить ещё одну» → `relaunch_creative` ниже).
        await _offer_relaunch(message, brief_id)
    except CreativeRejected as exc:
        await state.clear()
        await screen.show(message, f"⚠️ {exc.reason}", brief_keyboard(brief_id))
    except CoreUnavailable:
        # Ответ мог потеряться уже после создания кампании, поэтому повтор всегда без
        # `allow_relaunch`: ядро само спросит, нужна ли ещё одна.
        await screen.show(
            message,
            f"{_UNAVAILABLE}\n\nМатериалы и описание сохранены.",
            launch_retry_keyboard("creative_send", "creative_cancel"),
        )
    else:
        # Сначала результат: сбой хранилища не должен его скрыть.
        await show_created(message, result)
        await state.clear()


@router.callback_query(F.data == "creative_send", _CONFIRMING)
async def send_creative(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    """Первая отправка креатива — без подтверждённого повторного запуска."""
    await screen.ack(callback)
    if isinstance(callback.message, Message):
        await _upload_creative_from_state(callback.message, state, bot, allow_relaunch=False)


@router.callback_query(F.data.startswith("creative_relaunch:"), _CONFIRMING)
async def relaunch_creative(callback: CallbackQuery, state: FSMContext, bot: Bot) -> None:
    """Оператор подтвердил «Запустить ещё одну» после 409 `campaign_already_exists`
    (задача 6) — повтор тем же креативом/описанием из FSM, с `allow_relaunch=True`."""
    await screen.ack(callback)
    if isinstance(callback.message, Message):
        await _upload_creative_from_state(callback.message, state, bot, allow_relaunch=True)
