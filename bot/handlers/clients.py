"""Раздел «Клиенты»: список, поиск, карточка и всё, что делают с клиентом (spec §8.2).

`go:…` только открывают экран, `cl:…` выполняют действие или ведут шаг.
"""

from __future__ import annotations

import logging
from typing import Any, Final

from aiogram import Bot, F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message, WebAppInfo
from config.settings import get_settings

from bot import core_client, screen
from bot.access import OperatorOnly
from bot.api_client import CoreUnavailable, InviteCreated
from bot.core_client import CoreRefused
from bot.handlers.send_brief import render_invite_result
from bot.keyboards import buttons
from bot.states import AddClient, AddMaterial, EditClient, FindClient
from bot.ui import (
    Event,
    Rows,
    ask,
    button,
    client_name,
    contacts,
    day,
    h,
    keyboard,
    page_note,
    page_row,
)

logger = logging.getLogger(__name__)

router = Router(name="clients")
router.message.filter(OperatorOnly())
router.callback_query.filter(OperatorOnly())

PER_PAGE: Final = 8
LIST_CD: Final = "go:clients"
_CALLBACK_LIMIT = 64
_TITLES: Final = {
    "active": "👥 <b>Клиенты</b>",
    "archived": "🗄 <b>Архив клиентов</b>",
    "duplicates": "👯 <b>Возможные дубли</b>",
}
_EMPTY: Final = {
    "active": "Клиентов пока нет. Добавьте первого или отправьте анкету.",
    "archived": "В архиве пусто.",
    "duplicates": "Похожих карточек нет.",
}
_STATE_ICON: Final = {
    "connected": "✅",
    "review": "❓",
    "creating": "⏳",
    "waiting_keys": "⏳",
    "attention": "⚠️",
    "not_started": "▫️",
}
VARIANTS: Final = {"individual": "частное лицо", "community": "бизнес"}
BRIEF_STATUS: Final = {
    "received": "получена",
    "prepared": "готова к запуску",
    "launched": "реклама создана",
    "failed": "ошибка запуска",
}
_NOTICE_KIND: Final = {
    "brief_received": "анкета получена",
    "keys_needed": "нужны ключи",
    "campaign_started": "реклама запущена",
    "campaign_stopped": "реклама остановлена",
}
_NOTICE_STATUS: Final = {
    "sent": "доставлено",
    "pending": "отправляется",
    "failed": "не доставлено",
}
_CHANNEL: Final = {"telegram": "Telegram", "email": "почта"}
FIELDS: Final = {
    "full_name": ("✏️ Имя", "Пришлите новое имя или название компании."),
    "email": ("📧 Почта", "Пришлите новую почту. Чтобы убрать её, отправьте «-»."),
    "phone": ("📞 Телефон", "Пришлите новый телефон. Чтобы убрать его, отправьте «-»."),
    "telegram": ("✈️ Telegram", "Пришлите имя в Telegram через @. Чтобы убрать, отправьте «-»."),
    "tax_id": ("🧾 ИНН", "Пришлите ИНН: 10 или 12 цифр. Чтобы убрать, отправьте «-»."),
}
_MONTHS: Final = [
    "январь",
    "февраль",
    "март",
    "апрель",
    "май",
    "июнь",
    "июль",
    "август",
    "сентябрь",
    "октябрь",
    "ноябрь",
    "декабрь",
]
# Лимит бота на скачивание файла из чата.
_MAX_TG_BYTES = 20 * 1024 * 1024
_NOT_DOWNLOADED: Final = (
    "⚠️ Не смог скачать файл. Проверьте, что он не больше 20 МБ, и пришлите ещё раз."
)


def _arg(callback: CallbackQuery, index: int = 2) -> int:
    return int((callback.data or "").split(":")[index])


# --- список и поиск --------------------------------------------------------------


def _search_link(query: str) -> str:
    """Запрос едет в самой кнопке: «Назад» из карточки вернёт к найденному."""
    while len(f"{LIST_CD}~q:999:{query}".encode()) > _CALLBACK_LIMIT:
        query = query[:-1]
    return f"{LIST_CD}~q:{{page}}:{query}"


async def show_list(event: Event, view: str, page: int, query: str = "") -> None:
    """Список клиентов. `view`: `active`, `archived`, `duplicates` либо `q` — поиск."""
    params: dict[str, Any] = {"page": page, "per_page": PER_PAGE}
    if view == "q":
        params["q"] = query
        link, title = _search_link(query), f"🔎 <b>Поиск: {h(query)}</b>"
        empty = "Никого не нашёл. Попробуйте часть имени, почты или телефона."
    else:
        params["status"] = view
        link, title, empty = f"{LIST_CD}~{view}:{{page}}", _TITLES[view], _EMPTY[view]
    # Запрос мог содержать фигурные скобки, поэтому подстановка заменой, а не `format`.
    here = link.replace("{page}", str(page))
    data = await ask(event, "GET", "/clients", params=params, retry=here, back="nav:clients")
    if data is None:
        return
    if not data["items"] and page > 1:
        await show_list(event, view, 1, query)  # страница опустела, пока её открывали
        return
    rows: Rows = [
        [
            button(
                f"{_STATE_ICON.get(item['connection_state'], '▫️')} {client_name(item)}"
                + (" · возможный дубль" if item["possible_duplicate_of_id"] else ""),
                f"go:client:{item['id']}",
            )
        ]
        for item in data["items"]
    ]
    turn = []
    if page > 1:
        turn.append(button("◀ Раньше", link.replace("{page}", str(page - 1))))
    if page < data["pages"]:
        turn.append(button("Дальше ▶", link.replace("{page}", str(page + 1))))
    if turn:
        rows.append(turn)
    rows.append([button("🔎 Найти", "go:findclient"), button("➕ Добавить", "go:addclient")])
    if view == "active":
        rows.append(
            [button("🗄 Архив", f"{LIST_CD}~archived:1"), button("👯 Дубли", "go:duplicates")]
        )
    body = (
        f"Всего: {data['total']}. Нажмите на клиента, чтобы открыть карточку."
        if data["items"]
        else empty
    )
    if view == "active" and data["items"]:
        body += "\n\n✅ рекламный кабинет подключён, ⏳ подключается, ❓ и ⚠️ ждут вас"
    await screen.show(
        event,
        f"{title}\n\n{body}{page_note(page, data['pages'])}",
        keyboard(rows),
        parse_mode="HTML",
        here=here,
        back="nav:clients",
        howto="clients",
    )


@router.message(Command("clients"))
@router.callback_query(F.data == LIST_CD)
async def open_list(event: Event) -> None:
    await show_list(event, "active", 1)


@router.callback_query(F.data == "go:duplicates")
async def open_duplicates(callback: CallbackQuery) -> None:
    await show_list(callback, "duplicates", 1)


@router.callback_query(F.data.regexp(r"^go:clients~(active|archived|duplicates):\d+$"))
async def turn_list(callback: CallbackQuery) -> None:
    view, page = (callback.data or "").split("~")[1].split(":")
    await show_list(callback, view, int(page))


@router.callback_query(F.data.startswith(f"{LIST_CD}~q:"))
async def turn_found(callback: CallbackQuery) -> None:
    _, page, query = (callback.data or "").split("~", 1)[1].split(":", 2)
    await show_list(callback, "q", int(page), query)


@router.callback_query(F.data == "go:findclient")
async def ask_query(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(FindClient.entering_query)
    await screen.show(
        callback, "🔎 Кого ищем? Пришлите часть имени, почты, телефона или @имя.", back=LIST_CD
    )


@router.message(StateFilter(FindClient.entering_query), F.text)
async def got_query(message: Message, state: FSMContext) -> None:
    query = " ".join((message.text or "").split())
    await state.clear()
    await show_list(message, "q", 1, query[:100])


# --- карточка --------------------------------------------------------------------


def _notice_line(notice: dict[str, Any]) -> str:
    kind = _NOTICE_KIND.get(notice["kind"], "сообщение")
    channel = _CHANNEL.get(notice["channel"], "другой способ")
    status = _NOTICE_STATUS.get(notice["status"], "неизвестно")
    return f"🔔 Последнее уведомление: {kind}, {channel}, {status}, {day(notice['created_at'])}"


def _render_card(card: dict[str, Any]) -> str:
    connection = card["connection"]
    lines = [f"👤 <b>{h(card['display_name'])}</b>"]
    if card["archived_at"]:
        lines.append(f"🗄 В архиве с {day(card['archived_at'])}")
    lines += ["", f"Контакты: {h(contacts(card) or 'не указаны')}"]
    if card["tax_id"]:
        lines.append(f"ИНН: {h(card['tax_id'])}")
    icon = _STATE_ICON.get(connection["state"], "▫️")
    lines.append(f"{icon} Рекламный кабинет: {h(connection['state_title'])}")
    lines.append(f"Способ подключения: {h(connection['method_title'])}")
    entry = []
    if card["password_set"]:
        entry.append("пароль задан")
    if card["telegram_connected"]:
        entry.append("Telegram подключён")
    lines.append(f"Личный кабинет: {', '.join(entry) or 'клиент ещё не входил'}")
    lines.append(f"Анкет: {len(card['briefs'])}")
    if card["last_notification"]:
        lines.append(_notice_line(card["last_notification"]))
    if card["possible_duplicate_of"]:
        lines += [
            "",
            f"👯 Похож на клиента «{h(card['possible_duplicate_of']['display_name'])}». "
            "Проверьте, не один ли это человек.",
        ]
    if not card["archived_at"]:
        lines += ["", f"👉 Что дальше: {_next_step(card)}"]
    return "\n".join(lines)


def _card_rows(card: dict[str, Any]) -> Rows:
    client_id = card["id"]
    rows: Rows = []
    if card["possible_duplicate_of"]:
        rows.append([button("👯 Разобраться с дублем", f"go:dup:{client_id}")])
    if card["archived_at"]:
        rows += [
            [button("♻️ Вернуть из архива", f"cl:restore:{client_id}")],
            [button("🗑 Удалить навсегда", f"go:cldel:{client_id}")],
        ]
    else:
        rows += [
            [button("🔌 Подключение кабинета", f"go:conn:{client_id}")],
            [button("🚀 Запустить рекламу", f"go:newad:{client_id}")],
        ]
    for brief in card["briefs"][:1]:
        rows.append([button(f"📄 Анкета №{brief['id']}", f"brief:{brief['id']}")])
    rows += [
        [
            button("📄 Все анкеты", f"go:forms:{client_id}"),
            button("🖼 Материалы", f"go:mats:{client_id}"),
        ],
        [
            button("📋 Кампании", f"go:camps:{client_id}"),
            button("📊 Аналитика", f"go:an:c:{client_id}"),
        ],
    ]
    if not card["archived_at"]:
        rows += [
            [
                button("📨 Отправить анкету", f"go:cinv:{client_id}"),
                button("🎁 Скидки", f"go:disc:{client_id}"),
            ],
            [
                button("✏️ Изменить данные", f"go:cledit:{client_id}"),
                button("🗄 В архив", f"go:clarch:{client_id}"),
            ],
        ]
    return rows


def _next_step(card: dict[str, Any]) -> str:
    """Подсказка оператору, за что браться."""
    if not card["briefs"]:
        return "отправьте клиенту анкету."
    state = card["connection"]["state"]
    if state == "connected":
        return "запустите рекламу или проверьте кампании."
    if state in ("creating", "waiting_keys"):
        return "дождитесь ключей. Напомнить о них можно в «Подключении кабинета»."
    return "откройте «Подключение кабинета», там нужно ваше действие."


async def show_client(event: Event, client_id: int) -> None:
    """Карточка клиента."""
    here = f"go:client:{client_id}"
    card = await ask(event, "GET", f"/clients/{client_id}", retry=here, back=LIST_CD)
    if card is None:
        return
    await screen.show(
        event,
        _render_card(card),
        keyboard(_card_rows(card)),
        parse_mode="HTML",
        here=here,
        back=LIST_CD,
        howto="client_card",
    )


@router.callback_query(F.data.regexp(r"^go:client:\d+$"))
async def open_client(callback: CallbackQuery) -> None:
    await show_client(callback, _arg(callback))


@router.callback_query(F.data.regexp(r"^go:forms:\d+$"))
async def open_forms(callback: CallbackQuery) -> None:
    client_id = _arg(callback)
    here = f"go:forms:{client_id}"
    card = await ask(callback, "GET", f"/clients/{client_id}", retry=here)
    if card is None:
        return
    rows = [
        [
            button(
                f"№{brief['id']} · {day(brief['created_at'])} · "
                f"{BRIEF_STATUS.get(brief['status'], 'получена')}",
                f"brief:{brief['id']}",
            )
        ]
        for brief in card["briefs"][:40]
    ]
    text = "Нажмите на анкету, чтобы посмотреть ответы." if rows else "Анкет пока нет."
    await screen.show(
        callback,
        f"📄 Анкеты клиента «{card['display_name']}»\n\n{text}",
        keyboard([*rows, [button("📨 Отправить анкету", f"go:cinv:{client_id}")]]),
        here=here,
        back=f"go:client:{client_id}",
        howto="client_card",
    )


# --- новый клиент ----------------------------------------------------------------


@router.callback_query(F.data == "go:addclient")
async def ask_name(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AddClient.entering_name)
    await screen.show(
        callback,
        "➕ Новый клиент, шаг 1 из 2.\n\nПришлите имя или название компании.",
        back=LIST_CD,
    )


@router.message(StateFilter(AddClient.entering_name), F.text)
async def got_name(message: Message, state: FSMContext) -> None:
    name = " ".join((message.text or "").split())
    await state.update_data(name=name)
    await state.set_state(AddClient.entering_contact)
    await screen.show(
        message,
        f"➕ Новый клиент «{name}», шаг 2 из 2.\n\n"
        "Пришлите один контакт: почту, телефон или @имя в Telegram.",
    )


@router.message(StateFilter(AddClient.entering_contact), F.text)
async def got_client_contact(message: Message, state: FSMContext) -> None:
    await state.update_data(contact=message.text or "")
    await _create_client(message, state)


@router.callback_query(F.data == "cl:create", StateFilter(AddClient.entering_contact))
async def retry_create(callback: CallbackQuery, state: FSMContext) -> None:
    await _create_client(callback, state)


async def _create_client(event: Event, state: FSMContext) -> None:
    data = await state.get_data()
    body = {"full_name": data["name"], "contact": data["contact"]}
    try:
        card = await core_client.request("POST", "/clients", json=body)
    except CoreUnavailable:
        await screen.show(
            event,
            f"{core_client.UNAVAILABLE}\n\nВведённое сохранено.",
            buttons((screen.BTN_RETRY, "cl:create")),
        )
        return
    except CoreRefused as exc:
        existing = exc.data.get("client_id")
        if exc.code == "client_exists" and existing:
            await state.clear()
            await screen.show(
                event,
                "⚠️ Клиент с таким контактом уже есть. Второй раз добавлять не нужно.",
                buttons(("👤 Открыть его карточку", f"go:client:{existing}")),
                back=LIST_CD,
            )
            return
        if exc.code in ("name_required", "value_too_long"):
            await state.set_state(AddClient.entering_name)
            await screen.show(event, f"⚠️ {exc.text}\n\nПришлите имя ещё раз.")
            return
        await screen.show(event, f"⚠️ {exc.text}\n\nПришлите контакт ещё раз.")
        return
    await state.clear()
    screen.note(event, "✅ Клиент добавлен.")
    await show_client(event, card["id"])


# --- правка данных ---------------------------------------------------------------


@router.callback_query(F.data.regexp(r"^go:cledit:\d+$"))
async def choose_field(callback: CallbackQuery) -> None:
    client_id = _arg(callback)
    rows = [(label, f"cl:edit:{client_id}:{field}") for field, (label, _) in FIELDS.items()]
    await screen.show(
        callback,
        "✏️ Что изменить?",
        buttons(*rows),
        here=f"go:cledit:{client_id}",
        back=f"go:client:{client_id}",
        howto="client_edit",
    )


@router.callback_query(F.data.regexp(r"^cl:edit:\d+:\w+$"))
async def ask_value(callback: CallbackQuery, state: FSMContext) -> None:
    field = (callback.data or "").split(":")[3]
    await state.set_state(EditClient.entering_value)
    await state.update_data(client_id=_arg(callback), field=field)
    await screen.show(callback, FIELDS[field][1])


@router.message(StateFilter(EditClient.entering_value), F.text)
async def got_value(message: Message, state: FSMContext) -> None:
    await state.update_data(value=(message.text or "").strip())
    await _save_field(message, state)


@router.callback_query(F.data == "cl:editsave", StateFilter(EditClient.entering_value))
async def retry_value(callback: CallbackQuery, state: FSMContext) -> None:
    await _save_field(callback, state)


async def _save_field(event: Event, state: FSMContext) -> None:
    data = await state.get_data()
    value = None if data["value"] == "-" else data["value"]
    try:
        await core_client.request(
            "PATCH", f"/clients/{data['client_id']}", json={data["field"]: value}
        )
    except CoreUnavailable:
        retry = buttons((screen.BTN_RETRY, "cl:editsave"))
        await screen.show(event, core_client.UNAVAILABLE, retry)
        return
    except CoreRefused as exc:
        existing = exc.data.get("client_id")
        markup = buttons(("👤 Открыть того клиента", f"go:client:{existing}")) if existing else None
        await screen.show(event, f"⚠️ {exc.text}\n\n{FIELDS[data['field']][1]}", markup)
        return
    await state.clear()
    screen.note(event, "✅ Сохранено.")
    await show_client(event, int(data["client_id"]))


# --- анкета клиенту --------------------------------------------------------------


@router.callback_query(F.data.regexp(r"^go:cinv:\d+$"))
async def choose_invite(callback: CallbackQuery) -> None:
    client_id = _arg(callback)
    base = get_settings().public_base_url.rstrip("/")
    await screen.show(
        callback,
        "📨 Какую анкету отправить?\n\nСсылка уйдёт клиенту на контакт из карточки: сначала "
        "в Telegram, если его нет, то на почту. Телефон бот сам не пишет, он подготовит текст."
        "\n\nКлиент рассказал всё на словах? Заполните анкету за него: откроется его карточка "
        "на сайте прямо здесь.",
        keyboard(
            [
                [button("Для частного лица", f"cl:inv:{client_id}:individual")],
                [button("Для бизнеса", f"cl:inv:{client_id}:community")],
                [
                    InlineKeyboardButton(
                        text="✍️ Заполнить за клиента",
                        web_app=WebAppInfo(url=f"{base}/app?client={client_id}"),
                    )
                ],
            ]
        ),
        here=f"go:cinv:{client_id}",
        back=f"go:client:{client_id}",
        howto="send_form",
    )


@router.callback_query(F.data.regexp(r"^cl:inv:\d+:(individual|community)$"))
async def send_invite(callback: CallbackQuery) -> None:
    client_id, variant = _arg(callback), (callback.data or "").split(":")[3]
    result = await ask(
        callback,
        "POST",
        f"/clients/{client_id}/invites",
        json={"variant": variant, "operator_telegram_id": callback.from_user.id},
        busy="⏳ Отправляю анкету…",
        retry=callback.data,
        timeout=core_client.TIMEOUT * 2,
    )
    if result is None:
        return
    await screen.show(
        callback,
        render_invite_result("из карточки", InviteCreated(**result)),
        buttons(("👤 Карточка клиента", f"go:client:{client_id}")),
    )


# --- материалы -------------------------------------------------------------------


def material_label(item: dict[str, Any]) -> str:
    icon = "🎬" if item["media_type"] == "video" else "🖼"
    used = " · в рекламе" if item["used"] else ""
    return f"{icon} {item['name']} · {day(item['created_at'])}{used}"


@router.callback_query(F.data.regexp(r"^go:mats:\d+(~\d+)?$"))
async def open_materials(callback: CallbackQuery) -> None:
    client_part, _, page = (callback.data or "").partition("~")
    await _show_materials(callback, int(client_part.split(":")[2]), int(page or 1))


async def _show_materials(event: Event, client_id: int, page: int = 1) -> None:
    here = f"go:mats:{client_id}~{page}"
    data = await ask(event, "GET", f"/clients/{client_id}/materials", retry=here)
    if data is None:
        return
    items = data["items"]
    pages = max(1, -(-len(items) // PER_PAGE))
    page = min(page, pages)
    shown = items[(page - 1) * PER_PAGE : page * PER_PAGE]
    rows: Rows = [[button(material_label(i), f"go:mat:{client_id}:{i['id']}")] for i in shown]
    rows += page_row(page, pages, f"go:mats:{client_id}~{{page}}")
    rows.append([button("➕ Добавить файл", f"cl:matadd:{client_id}")])
    text = (
        "Файлы, которые прислал клиент или вы. Их можно взять в рекламу."
        if items
        else "Файлов пока нет. Клиент добавит их в личном кабинете, или пришлите файл сами."
    )
    await screen.show(
        event,
        f"🖼 Материалы клиента\n\n{text}{page_note(page, pages)}",
        keyboard(rows),
        here=here,
        back=f"go:client:{client_id}",
        howto="materials",
    )


@router.callback_query(F.data.regexp(r"^go:mat:\d+:\d+$"))
async def open_material(callback: CallbackQuery) -> None:
    client_id, material_id = _arg(callback), _arg(callback, 3)
    data = await ask(callback, "GET", f"/clients/{client_id}/materials")
    if data is None:
        return
    item = next((i for i in data["items"] if i["id"] == material_id), None)
    if item is None:
        await screen.show(callback, "Файл не найден, возможно, его уже удалили.")
        return
    rows = [("🚀 Запустить с ним рекламу", f"go:newad:{client_id}")]
    if not item["used"]:
        rows.append(("🗑 Удалить файл", f"cl:matdel:{client_id}:{material_id}"))
    megabytes = f"{item['size_bytes'] / 1024 / 1024:.1f}".replace(".", ",")
    await screen.show(
        callback,
        f"{material_label(item)}\n\nРазмер: {megabytes} МБ.\n\n"
        "При запуске рекламы выберите «🖼 Взять из материалов клиента». Посмотреть сам файл "
        "можно в панели управления на сайте.",
        buttons(*rows),
        here=callback.data,
        back=f"go:mats:{client_id}",
        howto="materials",
    )


@router.callback_query(F.data.regexp(r"^cl:matdel:\d+:\d+$"))
async def confirm_material_delete(callback: CallbackQuery) -> None:
    client_id, material_id = _arg(callback), _arg(callback, 3)
    await screen.show(
        callback,
        "Удалить файл? Вернуть его будет нельзя.",
        buttons(("🗑 Да, удалить", f"cl:matdelok:{client_id}:{material_id}")),
        howto="materials",
    )


@router.callback_query(F.data.regexp(r"^cl:matdelok:\d+:\d+$"))
async def delete_material(callback: CallbackQuery) -> None:
    client_id, material_id = _arg(callback), _arg(callback, 3)
    done = await ask(
        callback, "DELETE", f"/clients/{client_id}/materials/{material_id}", retry=callback.data
    )
    if done is not None:
        screen.note(callback, "🗑 Файл удалён.")
        await _show_materials(callback, client_id)


@router.callback_query(F.data.regexp(r"^cl:matadd:\d+$"))
async def ask_material(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AddMaterial.waiting_file)
    await state.update_data(client_id=_arg(callback))
    await screen.show(callback, "➕ Пришлите фото или видео одним сообщением, не больше 20 МБ.")


@router.message(StateFilter(AddMaterial.waiting_file))
async def got_material(message: Message, state: FSMContext, bot: Bot) -> None:
    client_id = int((await state.get_data())["client_id"])
    file: Any = message.photo[-1] if message.photo else message.video or message.document
    if file is None:
        await screen.show(message, "⚠️ Здесь нужен файл: фото или видео.")
        return
    if (file.file_size or 0) > _MAX_TG_BYTES:
        await screen.show(
            message,
            "⚠️ Файл больше 20 МБ, бот не может его скачать. Пришлите файл поменьше "
            "или добавьте его в панели управления.",
        )
        return
    await screen.busy(message, "⏳ Сохраняю файл…")
    try:
        buffer = await bot.download(file.file_id)
    except Exception as exc:  # noqa: BLE001 — сеть aiohttp бросает свои исключения
        # Только тип: в тексте ошибки бывает адрес файла с токеном бота.
        logger.warning("clients: file download failed: %s", type(exc).__name__)
        buffer = None
    if buffer is None:
        await screen.show(message, _NOT_DOWNLOADED)
        return
    name = getattr(file, "file_name", None) or ("photo.jpg" if message.photo else "video.mp4")
    done = await ask(
        message,
        "POST",
        f"/clients/{client_id}/materials",
        params={"name": name},
        content=buffer.read(),
        timeout=core_client.LONG_TIMEOUT,
    )
    if done is None:
        return
    await state.clear()
    screen.note(message, "✅ Файл добавлен.")
    await _show_materials(message, client_id)


# --- скидки ----------------------------------------------------------------------


@router.callback_query(F.data.regexp(r"^go:disc:\d+$"))
async def open_discounts(callback: CallbackQuery) -> None:
    await _show_discounts(callback, _arg(callback))


async def _show_discounts(event: Event, client_id: int) -> None:
    here = f"go:disc:{client_id}"
    data = await ask(event, "GET", f"/clients/{client_id}/discounts", retry=here)
    if data is None:
        return
    lines, rows = [], []
    for item in data["items"]:
        year, month = item["month"].split("-")
        label = f"{item['percent']}% за {_MONTHS[int(month) - 1]} {year}"
        lines.append(f"• {label}: {item['status_title'].lower()}")
        applied = item["status"] == "applied"
        action, sign = ("unapply", "↩️ Отменить отметку") if applied else ("apply", "✅ Применена")
        rows.append([button(f"{sign}: {label}", f"cl:disc:{client_id}:{item['id']}:{action}")])
    body = (
        "Учли скидку в счёте, нажмите «Применена». Ошиблись, отметку можно снять.\n\n"
        + "\n".join(lines)
        if lines
        else "Скидок пока нет. Они появляются сами, когда клиент приводит друга."
    )
    await screen.show(
        event,
        f"🎁 Скидки клиента\n\n{body}",
        keyboard(rows[:40]),
        here=here,
        back=f"go:client:{client_id}",
        howto="discounts",
    )


@router.callback_query(F.data.regexp(r"^cl:disc:\d+:\d+:(apply|unapply)$"))
async def mark_discount(callback: CallbackQuery) -> None:
    _, _, client_id, discount_id, action = (callback.data or "").split(":")
    done = await ask(
        callback, "POST", f"/discounts/{discount_id}/{action}", retry=f"go:disc:{client_id}"
    )
    if done is not None:
        await _show_discounts(callback, int(client_id))


# --- дубль -----------------------------------------------------------------------


async def _belongings(event: Event, client_id: int) -> tuple[dict[str, Any], str] | None:
    """Карточка и то, что переедет вместе с ней."""
    card = await ask(event, "GET", f"/clients/{client_id}")
    if card is None:
        return None
    campaigns = await ask(
        event, "GET", "/campaigns", params={"client_id": client_id, "page": 1, "per_page": 1}
    )
    if campaigns is None:
        return None
    materials = await ask(event, "GET", f"/clients/{client_id}/materials")
    if materials is None:
        return None
    account = card["connection"]["ad_account"]
    return card, (
        f"анкет {len(card['briefs'])}, кампаний {campaigns['total']}, "
        f"файлов {len(materials['items'])}, рекламный кабинет "
        + (f"«{account['title']}»" if account else "не подключён")
    )


@router.callback_query(F.data.regexp(r"^go:dup:\d+(~swap)?$"))
async def open_duplicate(callback: CallbackQuery) -> None:
    """Что куда переедет. По умолчанию остаётся прежняя карточка, новая вливается в неё."""
    path, _, swapped = (callback.data or "").partition("~")
    client_id = int(path.split(":")[2])
    found = await _belongings(callback, client_id)
    if found is None:
        return
    other = found[0]["possible_duplicate_of"]
    if other is None:
        await screen.show(callback, "✅ Вопрос о дубле уже решён.", back=f"go:client:{client_id}")
        return
    older = await _belongings(callback, other["id"])
    if older is None:
        return
    (main, _), (gone, moving) = (found, older) if swapped else (older, found)
    main_id, gone_id = main["id"], gone["id"]
    filled = [
        name
        for key, name in (("phone", "телефон"), ("telegram", "Telegram"), ("tax_id", "ИНН"))
        if gone[key] and not main[key]
    ]
    lines = [
        "👯 <b>Это один человек?</b>",
        "",
        f"Останется: <b>{h(main['display_name'])}</b>",
        f"   {h(contacts(main) or 'контактов нет')}",
        f"Исчезнет: <b>{h(gone['display_name'])}</b>",
        f"   {h(contacts(gone) or 'контактов нет')}",
        "",
        f"Переедет: {h(moving)}.",
    ]
    if filled:
        lines.append(f"Заполнятся пустые поля: {', '.join(filled)}.")
    lines.append("Пароль и вход через Telegram второй карточки не переносятся.")
    rows = [("🔗 Объединить", f"cl:merge:{main_id}:{gone_id}:0")]
    if gone["email"] and gone["email"] != main["email"]:
        lines.append(
            f"Почта останется {h(main['email'] or 'пустой')}. Если нужна {h(gone['email'])}, "
            "выберите вторую кнопку: клиент подтвердит её заново."
        )
        rows.append((f"🔗 Объединить, почта {gone['email']}", f"cl:merge:{main_id}:{gone_id}:1"))
    lines += ["", "Отменить объединение нельзя."]
    flip = f"go:dup:{client_id}" if swapped else f"go:dup:{client_id}~swap"
    rows += [
        ("🔄 Оставить другую карточку", flip),
        ("🙅 Это разные люди", f"cl:notdup:{client_id}"),
    ]
    await screen.show(
        callback,
        "\n".join(lines),
        buttons(*[(label[:60], cd) for label, cd in rows]),
        parse_mode="HTML",
        here=callback.data,
        back=f"go:client:{client_id}",
        howto="duplicate",
    )


@router.callback_query(F.data.regexp(r"^cl:merge:\d+:\d+:[01]$"))
async def merge(callback: CallbackQuery) -> None:
    main_id, gone_id, take_email = _arg(callback), _arg(callback, 3), _arg(callback, 4)
    done = await ask(
        callback,
        "POST",
        f"/clients/{main_id}/merge",
        json={"duplicate_id": gone_id, "take_email": bool(take_email)},
        busy="⏳ Объединяю карточки…",
        retry=callback.data,
        timeout=core_client.TIMEOUT * 2,
    )
    if done is not None:
        screen.note(callback, "✅ Карточки объединены.")
        await show_client(callback, main_id)


@router.callback_query(F.data.regexp(r"^cl:notdup:\d+$"))
async def not_duplicate(callback: CallbackQuery) -> None:
    client_id = _arg(callback)
    path = f"/clients/{client_id}/not-duplicate"
    if await ask(callback, "POST", path, retry=callback.data) is not None:
        screen.note(callback, "✅ Запомнил: это разные люди.")
        await show_client(callback, client_id)


# --- архив и удаление ------------------------------------------------------------


@router.callback_query(F.data.regexp(r"^go:clarch:\d+$"))
async def confirm_archive(callback: CallbackQuery) -> None:
    client_id = _arg(callback)
    await screen.show(
        callback,
        "🗄 Перенести клиента в архив?\n\n"
        "• Он пропадёт из обычного списка.\n"
        "• Вход в личный кабинет закроется.\n"
        "• Ключи рекламного кабинета сотрутся, открытые запросы ключей снимутся.\n"
        "• Анкеты, кампании и статистика останутся.\n\n"
        "Клиента можно вернуть, но ключи придётся ввести заново.",
        buttons(("🗄 Да, в архив", f"cl:archive:{client_id}")),
        back=f"go:client:{client_id}",
        howto="archive",
    )


@router.callback_query(F.data.regexp(r"^cl:(archive|restore):\d+$"))
async def archive_or_restore(callback: CallbackQuery) -> None:
    action, client_id = (callback.data or "").split(":")[1], _arg(callback)
    done = await ask(callback, "POST", f"/clients/{client_id}/{action}", retry=callback.data)
    if done is None:
        return
    screen.note(
        callback,
        "🗄 Клиент в архиве."
        if action == "archive"
        else "♻️ Клиент возвращён. Рекламный кабинет нужно подключить заново.",
    )
    await show_client(callback, client_id)


@router.callback_query(F.data.regexp(r"^go:cldel:\d+$"))
async def confirm_delete(callback: CallbackQuery) -> None:
    client_id = _arg(callback)
    await screen.show(
        callback,
        "🗑 Удалить клиента навсегда?\n\nСотрутся карточка, анкеты, файлы, кампании и "
        "статистика в нашей системе. Вернуть их будет нельзя. В резервных копиях данные "
        "хранятся ещё до 14 дней.\n\nЕсли данные могут "
        "пригодиться, оставьте клиента в архиве.",
        buttons(("Продолжить удаление", f"cl:del:{client_id}")),
        back=f"go:client:{client_id}",
        howto="archive",
    )


@router.callback_query(F.data.regexp(r"^cl:del:\d+$"))
async def confirm_delete_again(callback: CallbackQuery) -> None:
    client_id = _arg(callback)
    card = await ask(callback, "GET", f"/clients/{client_id}", retry=f"go:cldel:{client_id}")
    if card is None:
        return
    await screen.show(
        callback,
        f"Последний вопрос: удалить «{card['display_name']}» навсегда?",
        buttons(("🗑 Да, удалить навсегда", f"cl:delok:{client_id}")),
        back=f"go:client:{client_id}",
        howto="archive",
    )


@router.callback_query(F.data.regexp(r"^cl:delok:\d+$"))
async def delete_client(callback: CallbackQuery) -> None:
    done = await ask(
        callback,
        "DELETE",
        f"/clients/{_arg(callback)}",
        params={"confirmed": "true"},
        busy="⏳ Удаляю…",
        retry=callback.data,
    )
    if done is not None:
        screen.note(callback, "🗑 Клиент удалён.")
        await show_list(callback, "archived", 1)
