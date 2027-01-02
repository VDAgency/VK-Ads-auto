"""Карточка полученного брифа: просмотр полей и правки `номер.значение`.

Тонкий хендлер: данные — через `api_client` (`GET/PATCH /briefs/{id}`), парсинг правок —
`services.edit_parser`, рендер здесь. Открывается по кнопке `brief:{id}` из списка
«Пришли за неделю» (см. pending.py); правки — по кнопке `edit:{id}` + ввод текстом.
"""

from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from services.edit_parser import parse_edits

from bot import api_client, screen
from bot.access import OperatorOnly
from bot.api_client import (
    AdAccountItem,
    BriefCard,
    BriefNotFound,
    CabinetChoiceRequired,
    CampaignAlreadyExists,
    CoreUnavailable,
    CreativeRejected,
)
from bot.handlers.creative import (
    NO_CABINETS,
    NO_LIVE_CABINETS,
    brief_keyboard,
    connect_keyboard,
    create_cabinet_or_report,
    offer_cabinet_creation,
    offer_relaunch_without_creative,
    render_launch_confirmation,
    show_created,
)
from bot.keyboards import (
    ad_account_pick_keyboard,
    brief_card_keyboard,
    buttons,
    launch_confirm_keyboard,
    launch_retry_keyboard,
)
from bot.states import EditBrief

router = Router(name="brief_card")
router.message.filter(OperatorOnly())
router.callback_query.filter(OperatorOnly())

_UNAVAILABLE = "Сервис временно недоступен, попробуйте позже."
_NOT_FOUND = "Анкета не найдена."
_VARIANT_RU = {"individual": "частное лицо", "community": "бизнес"}
_STATUS_RU = {
    "received": "принята",
    "prepared": "готова к запуску",
    "launched": "реклама создана",
    "failed": "ошибка запуска",
}
_EDIT_PROMPT = (
    "✏️ Отправьте правки в формате «номер.значение», каждую с новой строки.\n"
    "Например:\n1. Иван Петров\n7. Москва"
)
_EDIT_UNPARSED = (
    "Не понял правки. Формат: «номер.значение», каждая с новой строки.\nНапример:\n1. Иван Петров"
)
_LAUNCHING = "⏳ Создаю кампанию. Это может занять несколько минут, дождитесь ответа."
_ASK_CABINET = "В каком рекламном кабинете создаём кампанию?"


def _render_card(card: BriefCard) -> str:
    """Текст карточки: заголовок + контакты клиента + нумерованные поля + статус креатива."""
    variant = _VARIANT_RU.get(card.variant, card.variant)
    status = _STATUS_RU.get(card.status, card.status)
    contacts = " · ".join(
        c for c in (card.client_email, card.client_phone, card.client_telegram) if c
    )
    who = card.client_name or "—"
    header_who = f"👤 {who}" + (f" — {contacts}" if contacts else "")
    lines = [f"📋 Анкета №{card.brief_id} · {variant} · {status}", header_who, ""]
    lines += [f"{field.n}. {field.label}: {field.value or '—'}" for field in card.fields]
    lines.append("")
    if card.surface_title:
        # Клиент пишет площадку словами; показываем, как её понял разбор, — ошибка
        # в поле видна до запуска, а не после.
        lines.append(f"🎯 Площадка: {card.surface_title}")
        lines.append("Все площадки: «🚀 Реклама», «🎯 Куда можно вести рекламу»")
    lines.append("🖼 Картинка или видео: " + ("есть" if card.has_creative else "пока нет"))
    return "\n".join(lines)


async def _send_card(message: Message, card: BriefCard, remark: str = "") -> None:
    await screen.show(
        message,
        _render_card(card) + remark,
        brief_card_keyboard(
            card.brief_id,
            needs_creative=card.surface_needs_creative,
            client_id=card.client_id,
        ),
        here=f"brief:{card.brief_id}",
        back="go:pending",
        howto="brief",
    )


def _try_again(brief_id: int) -> InlineKeyboardMarkup:
    """Состав рекламных кабинетов изменился на ходу: выбрать заново."""
    return buttons(("💼 Выбрать рекламный кабинет", f"launch:{brief_id}"))


async def _launch_and_report(
    message: Message, brief_id: int, ad_account_id: int, *, allow_relaunch: bool = False
) -> None:
    """Запустить кампанию без креатива выбранным кабинетом и показать итог оператору.

    `ad_account_id` — не `int | None`, хотя `api_client.launch_brief` формально
    допускает `None`: у этой функции ровно два вызывающих
    (`confirm_launch_without_creative`/`relaunch_without_creative` ниже), и оба
    разбирают его из `callback_data` (`nocre_confirm:{id}:{id}`/
    `nocre_relaunch:{id}:{id}`) как обязательный `int` — карточка подтверждения,
    с которой уходят эти кнопки, без выбранного кабинета вообще не показывается
    (см. `_show_launch_confirmation`). `CampaignAlreadyExists` ниже полагается
    именно на это — клавиатуре повтора (`offer_relaunch_without_creative`) кабинет
    нужен всегда.

    `allow_relaunch` — оператор явно подтвердил повторный запуск после 409
    `campaign_already_exists` (задача 6, кнопка «Запустить ещё одну»).
    """
    await screen.busy(message, _LAUNCHING)
    try:
        result = await api_client.launch_brief(
            brief_id, ad_account_id=ad_account_id, allow_relaunch=allow_relaunch
        )
    except BriefNotFound:
        await screen.show(message, _NOT_FOUND)
    except CabinetChoiceRequired as exc:
        # Ядро не смогло само выбрать кабинет (кабинетов нет либо их несколько) —
        # такое возможно, если состав кабинетов изменился прямо во время запуска.
        if exc.reason == "no_ad_account":
            await screen.show(message, NO_CABINETS, connect_keyboard(None))
        else:
            await screen.show(message, _ASK_CABINET, _try_again(brief_id))
    except CampaignAlreadyExists:
        await offer_relaunch_without_creative(message, brief_id, ad_account_id)
    except CreativeRejected as exc:
        # Тот же вид отказа, что в сценарии с креативом (`bot/handlers/creative.py:
        # send_creative`, ревью операторского опыта §2.3) — единый стиль тревожных
        # сообщений бота, а не два разных текста для одной и той же причины.
        await screen.show(message, f"⚠️ {exc.reason}", brief_keyboard(brief_id))
    except CoreUnavailable:
        # Повтор без `allow_relaunch`: ответ мог потеряться уже после создания кампании.
        await screen.show(
            message,
            _UNAVAILABLE,
            launch_retry_keyboard(f"nocre_confirm:{brief_id}:{ad_account_id}", "nocre_cancel"),
        )
    else:
        await show_created(message, result)


async def _show_launch_confirmation(
    message: Message, card: BriefCard, account: AdAccountItem
) -> None:
    """Показать карточку подтверждения запуска без креатива (Т3) — та же карточка,
    что и в сценарии с креативом (`bot/handlers/creative.py:render_launch_confirmation`).
    Запуск происходит только по нажатию кнопки на этой карточке.

    Цель («Подписчики» — продвижение готового поста, клипа или трека всегда идёт
    под ней) считает ядро и отдаёт готовым названием в `card.launch_goal_title`
    (`services.goals.NO_CREATIVE_GOAL`); бот бриф сам не разбирает (CLAUDE.md §1.3).
    """
    text = (
        render_launch_confirmation(card, account, card.launch_goal_title)
        + "\n\nКампания создастся с выключенными показами, деньги тратиться не начнут."
    )
    await screen.show(
        message,
        text,
        parse_mode="HTML",
        reply_markup=launch_confirm_keyboard(card.brief_id, account.id),
    )


@router.callback_query(F.data.startswith("launch:"))
async def launch_without_creative(callback: CallbackQuery) -> None:
    """Показать карточку подтверждения для площадки, которой креатив не нужен.

    Объявлением служит сам пост, клип или трек — просить у оператора картинку,
    которая никуда не пойдёт, было бы выдумкой. Кабинет выбираем перед показом
    карточки точно так же, как при загрузке креатива
    (`bot/handlers/creative.py:start_creative`): список запрашивается для клиента
    этого брифа, единственный пригодный — берём сразу и показываем в карточке,
    несколько — спрашиваем оператора. Сам запуск происходит только по нажатию
    кнопки на карточке (Т3) — раньше этот коллбэк отправлял кампанию в ядро сразу,
    без единого шанса передумать.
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

    if await offer_cabinet_creation(message, card, action="nocre"):
        # Карточка создания кабинета показана (C1) — ждём решение оператора
        # (`cabcreate:nocre:*`/`cabcreate_skip:nocre:*` ниже).
        await screen.ack(callback)
        return

    await _continue_launch_without_creative(message, card, accounts)
    await screen.ack(callback)


async def _continue_launch_without_creative(
    message: Message, card: BriefCard, accounts: list[AdAccountItem]
) -> None:
    """Хвост выбора кабинета для сценария без креатива: общий для первого
    захода `launch_without_creative` и для обоих исходов шага C1 (кабинет
    создан либо оператор выбрал вручную)."""
    usable = [item for item in accounts if item.is_usable]
    if not accounts:
        await screen.show(message, NO_CABINETS, connect_keyboard(card.client_id))
        return
    if not usable:
        await screen.show(message, NO_LIVE_CABINETS, connect_keyboard(card.client_id))
        return

    if len(usable) == 1:
        # Один кабинет — выбирать не из чего, но карточка подтверждения делает
        # его видимым, прежде чем что-либо уедет в ядро.
        await _show_launch_confirmation(message, card, usable[0])
    else:
        await screen.show(
            message,
            _ASK_CABINET,
            reply_markup=ad_account_pick_keyboard(
                [(item.id, item.title) for item in usable],
                # Свой action, отличный от `launch:{id}` в creative.py — иначе
                # выбор кабинета уедет в сценарий загрузки креатива (ловушка из ТЗ).
                f"nocre:{card.brief_id}",
            ),
        )


@router.callback_query(F.data.startswith("cabcreate:nocre:"))
async def confirm_cabinet_create_for_launch(callback: CallbackQuery) -> None:
    """Оператор подтвердил создание кабинета в сценарии без креатива (C1)."""
    brief_id = int((callback.data or "").rsplit(":", 1)[1])
    if not isinstance(callback.message, Message):
        await screen.ack(callback)
        return
    message = callback.message
    await screen.ack(callback)

    result = await create_cabinet_or_report(message, brief_id)
    if result is not None:
        card, accounts = result
        await _continue_launch_without_creative(message, card, accounts)


@router.callback_query(F.data.startswith("cabcreate_skip:nocre:"))
async def skip_cabinet_create_for_launch(callback: CallbackQuery) -> None:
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

    await _continue_launch_without_creative(message, card, accounts)
    await screen.ack(callback)


@router.callback_query(F.data.startswith("adacc:nocre:"))
async def picked_cabinet_for_launch(callback: CallbackQuery) -> None:
    """Оператор выбрал кабинет из нескольких — показываем карточку подтверждения.

    Список перезапрашивается для клиента ЭТОГО брифа (`card.client_id`), а не
    всего пула (ревью операторского опыта §2.5, выравнивание с
    `bot/handlers/creative.py:picked_cabinet` и с самим `launch_without_creative`
    выше) — иначе по старому или повторно нажатому колбэку в карточку можно
    вытащить кабинет чужого клиента: денег это не стоит (ядро всё равно
    отклонит запуск), но карточка соврёт про привязку.
    """
    parts = (callback.data or "").split(":")
    brief_id, ad_account_id = int(parts[2]), int(parts[3])
    if isinstance(callback.message, Message):
        try:
            card = await api_client.get_brief(brief_id)
        except BriefNotFound:
            await screen.show(callback.message, _NOT_FOUND)
            await screen.ack(callback)
            return
        except CoreUnavailable:
            await screen.show(callback.message, _UNAVAILABLE)
            await screen.ack(callback)
            return
        try:
            accounts = await api_client.list_ad_accounts(client_id=card.client_id)
        except CoreUnavailable:
            await screen.show(callback.message, _UNAVAILABLE)
            await screen.ack(callback)
            return
        account = next((a for a in accounts if a.id == ad_account_id), None)
        if account is None:
            # Кабинет пропал из списка между показом клавиатуры и нажатием — редкая
            # гонка; переспрашиваем, а не гадаем с заглушкой в карточке подтверждения.
            await screen.show(callback.message, _ASK_CABINET, _try_again(brief_id))
        else:
            await _show_launch_confirmation(callback.message, card, account)
    await screen.ack(callback)


@router.callback_query(F.data.startswith("nocre_confirm:"))
async def confirm_launch_without_creative(callback: CallbackQuery) -> None:
    """Оператор подтвердил карточку — только теперь запускаем кампанию без креатива."""
    parts = (callback.data or "").split(":")
    brief_id, ad_account_id = int(parts[1]), int(parts[2])
    await screen.ack(callback)
    if isinstance(callback.message, Message):
        await _launch_and_report(callback.message, brief_id, ad_account_id)


@router.callback_query(F.data.startswith("nocre_relaunch:"))
async def relaunch_without_creative(callback: CallbackQuery) -> None:
    """Оператор подтвердил «Запустить ещё одну» после 409 `campaign_already_exists`
    (задача 6) — повтор тем же кабинетом, с `allow_relaunch=True`."""
    parts = (callback.data or "").split(":")
    brief_id, ad_account_id = int(parts[1]), int(parts[2])
    await screen.ack(callback)
    if isinstance(callback.message, Message):
        await _launch_and_report(callback.message, brief_id, ad_account_id, allow_relaunch=True)


@router.callback_query(F.data == "nocre_cancel")
async def cancel_launch_without_creative(callback: CallbackQuery) -> None:
    """Отменить запуск без креатива — в ядро ничего не уходит."""
    if isinstance(callback.message, Message):
        await screen.show(callback.message, "Отменено.")
    await screen.ack(callback)


@router.callback_query(F.data.startswith("brief:"))
async def open_brief(callback: CallbackQuery, state: FSMContext) -> None:
    """Открыть карточку брифа по кнопке из списка «Пришли за неделю»."""
    await state.clear()  # на случай прерванной правки
    brief_id = int((callback.data or "").split(":", 1)[1])
    if isinstance(callback.message, Message):
        try:
            card = await api_client.get_brief(brief_id)
        except BriefNotFound:
            await screen.show(callback.message, _NOT_FOUND)
        except CoreUnavailable:
            await screen.show(callback.message, _UNAVAILABLE)
        else:
            await _send_card(callback.message, card)
    await screen.ack(callback)


@router.callback_query(F.data.startswith("edit:"))
async def start_edit(callback: CallbackQuery, state: FSMContext) -> None:
    """Начать правку: запомнить бриф и попросить правки текстом."""
    brief_id = int((callback.data or "").split(":", 1)[1])
    await state.set_state(EditBrief.entering_edits)
    await state.update_data(brief_id=brief_id)
    if isinstance(callback.message, Message):
        await screen.show(callback.message, _EDIT_PROMPT, back=f"brief:{brief_id}")
    await screen.ack(callback)


@router.message(StateFilter(EditBrief.entering_edits), F.text)
async def apply_edits(message: Message, state: FSMContext) -> None:
    """Применить правки `номер.значение`: перезаписать в БД и показать обновлённую карточку."""
    await _apply_edits(message, state, message.text or "")


@router.callback_query(F.data == "edits_retry", StateFilter(EditBrief.entering_edits))
async def retry_edits(callback: CallbackQuery, state: FSMContext) -> None:
    """«Повторить» после сбоя ядра: те же правки, набирать заново не нужно."""
    if isinstance(callback.message, Message):
        await _apply_edits(callback.message, state, str((await state.get_data()).get("edits", "")))
    await screen.ack(callback)


async def _apply_edits(message: Message, state: FSMContext, text: str) -> None:
    parsed = parse_edits(text)
    if parsed.is_empty():
        # Ни одной валидной правки — остаёмся в состоянии, просим переввести.
        await screen.show(message, _EDIT_UNPARSED)
        return

    data = await state.get_data()
    brief_id = int(data["brief_id"])
    try:
        card, unknown = await api_client.update_brief(brief_id, parsed.edits)
    except BriefNotFound:
        await state.clear()
        await screen.show(message, _NOT_FOUND)
        return
    except CoreUnavailable:
        await state.update_data(edits=text)
        await screen.show(
            message,
            f"{_UNAVAILABLE}\n\nПравки сохранены, набирать заново не нужно:\n{text}",
            buttons((screen.BTN_RETRY, "edits_retry")),
        )
        return

    await state.clear()
    warnings: list[str] = []
    if parsed.invalid_lines:
        warnings.append("Не распознаны строки: " + "; ".join(parsed.invalid_lines))
    if unknown:
        warnings.append("Нет полей с номерами: " + ", ".join(str(n) for n in unknown))
    await _send_card(message, card, "\n\n⚠️ " + "\n".join(warnings) if warnings else "")
