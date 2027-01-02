"""Подключение рекламного кабинета клиента всеми способами (spec §6, §8.2).

Ключи клиента живут только в `step_secrets`: ни в состоянии диалога, ни в Redis, ни в
журнале их нет. Сообщение с ключом удаляется до любого другого действия.
"""

from __future__ import annotations

from typing import Any, Final

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from config.settings import get_settings

from bot import core_client, screen, step_secrets
from bot.access import OperatorOnly
from bot.api_client import CoreUnavailable
from bot.core_client import LONG_TIMEOUT, CoreRefused
from bot.keyboards import buttons
from bot.states import ClientKeys, KotbotChoice
from bot.ui import Event, Rows, ask, button, day, h, keyboard, rub

router = Router(name="connection")
router.message.filter(OperatorOnly())
router.callback_query.filter(OperatorOnly())

_OUTCOMES: Final = {
    "sent": "✅ Готово, kotbot получил просьбу о ключах. Ответ бот проверяет сам и напишет вам.",
    "queued": "⏳ ВКонтакте просит не спешить. Бот отправит просьбу сам чуть позже.",
    "cancelled": "✖ Запрос отменён.",
    "in_progress": "⏳ Уже выполняется. Подождите пару минут и обновите экран.",
    "unchanged": "👌 Хорошо, ждём ответа. Бот напишет, как только ключи придут.",
    "failed": "⚠️ Не получилось.",
}
_BUSY_ELSEWHERE: Final = "⏳ Сейчас создаются другие кабинеты, нажмите ещё раз через пару минут."
_WORKING: Final = "⏳ Работаю с kotbot. Это может занять несколько минут, дождитесь ответа."
_ASK_ID: Final = (
    "🔑 Ключи рекламного кабинета, шаг 1 из 2.\n\n"
    "Пришлите client_id. Можно прислать сразу оба ключа: client_id, затем с новой строки "
    "client_secret.\n\nСообщение я сразу удалю."
)
_ASK_SECRET: Final = (
    "🔑 Шаг 2 из 2.\n\nТеперь пришлите client_secret. Сообщение я тоже сразу удалю."
)
# Ключи верные или проверить их не удалось: набирать их заново не нужно.
_KEEP_KEYS: Final = frozenset({"needs_operator", "vk_unavailable"})


def _can_remind(request: dict[str, Any]) -> bool:
    """Напоминание одно и только в чат, куда просьбу отправил сам бот."""
    return request["channel"] == "vk_personal" and not request["repeated_at"]


def _client_id(callback: CallbackQuery) -> int:
    return int((callback.data or "").split(":")[2])


# --- экран подключения -----------------------------------------------------------


def _render(name: str, view: dict[str, Any]) -> str:
    """Состояние подключения словами."""
    lines = [
        f"🔌 <b>Подключение кабинета: {h(name)}</b>",
        "",
        f"Состояние: <b>{h(view['state_title'])}</b>",
        f"Способ: {h(view['method_title'])}"
        + (" (по умолчанию)" if view["method_is_default"] else ""),
    ]
    account, request = view["ad_account"], view["request"]
    if account:
        lines.append(f"Рекламный кабинет: {h(account['title'])}")
        if account["balance_rub"]:
            lines.append(f"Баланс: {rub(account['balance_rub'])}")
        if account["health_checked_at"]:
            lines.append(f"Проверен: {day(account['health_checked_at'])}")
    if request:
        if request["cabinet_title"] or request["cabinet_ref"]:
            title = request["cabinet_title"] or request["cabinet_ref"]
            lines.append(f"В kotbot: {h(title)}")
        if request["sent_at"]:
            lines.append(f"Ключи попросили: {day(request['sent_at'])}")
        if request["last_error"]:
            lines += ["", f"⚠️ {h(request['last_error'])}"]
    hint = _hint(view)
    if hint:
        lines += ["", f"👉 {hint}"]
    return "\n".join(lines)


def _hint(view: dict[str, Any]) -> str:
    state, method = view["state"], view["method"]
    if state == "connected":
        return "Всё готово, можно запускать рекламу."
    if state == "review":
        return "Ключи пришли, но бот не уверен, чей это кабинет. Проверьте и подтвердите."
    if state == "attention":
        return "VK больше не принимает ключи этого кабинета. Введите новые."
    if state == "creating":
        return "Бот создаёт кабинет в kotbot. Если остановился, нажмите «Повторить»."
    if state == "waiting_keys" and view["request"]:
        remind = "напомнить, " if _can_remind(view["request"]) else ""
        return f"Ждём ответа kotbot. Можно {remind}сменить способ или ввести ключи самой."
    closed = _closed_reason(view)
    if closed is not None:
        return f"Этот способ сейчас недоступен: {h(closed)}. Смените способ или введите ключи сами."
    if method == "client_keys":
        return "Отправьте клиенту инструкцию или введите ключи сами, если они у вас есть."
    if method == "kotbot":
        return "Нажмите «Создать рекламный кабинет»: бот сам создаст его и попросит ключи."
    return "Введите ключи сами или смените способ."


def _closed_reason(view: dict[str, Any]) -> str | None:
    """Почему выбранный способ сейчас не работает. Начатый запрос это не отменяет."""
    if view["request"] is not None:
        return None
    for item in view["methods"]:
        if item["method"] == view["method"] and not item["available"]:
            return str(item["reason"] or "причина не указана")
    return None


def _rows(client_id: int, view: dict[str, Any]) -> Rows:
    state, request = view["state"], view["request"]
    rows: Rows = []
    if state == "connected":
        rows.append([button("🚀 Запустить рекламу", f"go:newad:{client_id}")])
    elif view["method"] == "kotbot":
        status = request["status"] if request else None
        if status is None:
            if _closed_reason(view) is None:
                rows.append(
                    [button("🤖 Создать рекламный кабинет", f"conn:kotbot:{client_id}:create")]
                )
        elif status == "review":
            rows.append([button("❓ Проверить ключи", f"go:key:{request['id']}")])
        elif status == "sent":
            rows.append([button("⏳ Ждать дальше", f"conn:kotbot:{client_id}:wait")])
            if _can_remind(request):
                rows.append([button("🔁 Повторить просьбу", f"conn:kotbot:{client_id}:repeat")])
            rows.append([button("📎 Прислать полученные ключи", f"keys:file:{request['id']}")])
        else:
            rows.append([button("🔁 Повторить", f"conn:kotbot:{client_id}:repeat")])
            if status == "draft":
                rows.append([button("✉️ Отправить самой", f"conn:text:{client_id}")])
        if status is not None:
            rows.append([button("✖ Отменить запрос", f"conn:off:{client_id}")])
    elif view["method"] == "client_keys":
        rows.append([button("📋 Инструкция для клиента", f"go:keyshelp:{client_id}")])
    label = "🔑 Заменить ключи" if state == "connected" else "🔑 Ввести ключи самой"
    rows += [
        [button(label, f"conn:keys:{client_id}")],
        [button("🔀 Сменить способ", f"go:method:{client_id}")],
        [button("🔄 Обновить", f"go:conn:{client_id}")],
    ]
    return rows


async def show_connection(event: Event, client_id: int) -> None:
    here = f"go:conn:{client_id}"
    card = await ask(event, "GET", f"/clients/{client_id}", retry=here)
    if card is None:
        return
    if card["archived_at"]:
        await screen.show(event, "Клиент в архиве. Сначала верните его из архива.")
        return
    view = card["connection"]
    await screen.show(
        event,
        _render(card["display_name"], view),
        keyboard(_rows(client_id, view)),
        parse_mode="HTML",
        here=here,
        back=f"go:client:{client_id}",
        howto=f"conn_{view['method']}",
    )


@router.callback_query(F.data.regexp(r"^go:conn:\d+$"))
async def open_connection(callback: CallbackQuery) -> None:
    await show_connection(callback, _client_id(callback))


# --- способ ----------------------------------------------------------------------


@router.callback_query(F.data.regexp(r"^go:method:\d+$"))
async def choose_method(callback: CallbackQuery) -> None:
    client_id = _client_id(callback)
    here = f"go:method:{client_id}"
    view = await ask(callback, "GET", f"/clients/{client_id}/connection", retry=here)
    if view is None:
        return
    lines = [f"🔀 Как подключаем кабинет?\n\nСейчас: {view['method_title']}."]
    closed = [item for item in view["methods"] if not item["available"]]
    if closed:
        lines += ["", "Пока недоступны:"]
        lines += [f"🔒 {item['title']}: {item['reason']}" for item in closed]
    rows = [
        (item["title"], f"conn:method:{client_id}:{item['method']}")
        for item in view["methods"]
        if item["available"] and (item["method"] != view["method"] or view["method_is_default"])
    ]
    if not view["method_is_default"]:
        rows.append(("Как в настройках", f"conn:method:{client_id}:default"))
    await screen.show(
        callback,
        "\n".join(lines),
        buttons(*rows),
        here=here,
        back=f"go:conn:{client_id}",
        howto="method",
    )


async def _loses_request(callback: CallbackQuery, client_id: int, method: str) -> bool | None:
    """Отменит ли новый способ открытый запрос ключей. `None`: узнать не вышло, экран показан."""
    view = await ask(
        callback, "GET", f"/clients/{client_id}/connection", retry=f"go:method:{client_id}"
    )
    if view is None:
        return None
    if view["request"] is None:
        return False
    if method == "default":
        settings = await ask(callback, "GET", "/settings", retry=f"go:method:{client_id}")
        if settings is None:
            return None
        method = settings["default_connection_method"]
    return bool(method != view["method"])


@router.callback_query(F.data.regexp(r"^conn:method(ok)?:\d+:\w+$"))
async def set_method(callback: CallbackQuery) -> None:
    _, step, _, method = (callback.data or "").split(":")
    client_id = _client_id(callback)
    if step == "method":
        loses = await _loses_request(callback, client_id, method)
        if loses is None:
            return
        if loses:
            await screen.show(
                callback,
                "⚠️ Сменить способ подключения?\n\nОткрытый запрос ключей будет отменён: бот "
                "перестанет ждать ответ. Вернуть этот запрос нельзя.",
                buttons(("🔀 Да, сменить способ", f"conn:methodok:{client_id}:{method}")),
                back=f"go:conn:{client_id}",
                howto="method",
            )
            return
    done = await ask(
        callback,
        "PATCH",
        f"/clients/{client_id}/connection",
        json={"method": None if method == "default" else method},
        retry=callback.data,
    )
    if done is not None:
        screen.note(callback, "✅ Способ изменён.")
        await show_connection(callback, client_id)


# --- автомат kotbot --------------------------------------------------------------


@router.callback_query(F.data.regexp(r"^conn:off:\d+$"))
async def confirm_cancel(callback: CallbackQuery) -> None:
    client_id = _client_id(callback)
    await screen.show(
        callback,
        "Отменить запрос? Бот перестанет ждать ключи. Кабинет, который уже создан в kotbot, "
        "останется там.",
        buttons(("✖ Да, отменить", f"conn:kotbot:{client_id}:cancel")),
        howto="conn_kotbot",
    )


@router.callback_query(F.data.regexp(r"^conn:kotbot:\d+:(create|repeat|wait|cancel)$"))
async def run_kotbot(callback: CallbackQuery, state: FSMContext) -> None:
    await _kotbot(callback, state, _client_id(callback), (callback.data or "").split(":")[3], {})


async def _kotbot(
    callback: CallbackQuery,
    state: FSMContext,
    client_id: int,
    action: str,
    choice: dict[str, Any],
) -> None:
    """Одно действие автомата и его итог на экране подключения."""
    result = await ask(
        callback,
        "POST",
        f"/clients/{client_id}/connection/kotbot/{action}",
        json=choice,
        busy=_WORKING,
        retry=f"go:conn:{client_id}",
        timeout=LONG_TIMEOUT,
    )
    if result is None:
        return
    outcome = result["outcome"]
    if outcome == "confirm_cabinet" and result["candidates"]:
        await _ask_candidate(callback, state, client_id, result["candidates"])
        return
    await state.clear()
    if outcome == "copy_text":
        await _show_text(callback, client_id, result["connection"]["request"])
        return
    request = result["connection"]["request"]
    if outcome == "in_progress" and (request is None or request["status"] != "creating"):
        # Занята очередь, а не этот клиент: для него ничего не началось.
        screen.note(callback, _BUSY_ELSEWHERE)
    else:
        screen.note(callback, _OUTCOMES.get(outcome, "Готово."))
    await show_connection(callback, client_id)


async def _show_text(event: Event, client_id: int, request: dict[str, Any] | None) -> None:
    if not request or not request.get("message_text"):
        await show_connection(event, client_id)
        return
    await screen.show(
        event,
        "✉️ <b>Отправьте просьбу сами</b>\n\n"
        "Бот сейчас не может написать в чат ВКонтакте. Нажмите на текст, он скопируется, и "
        "отправьте его в чат с kotbot:\n\n"
        f"<code>{h(request['message_text'])}</code>\n\n"
        "Потом нажмите «Я отправила». Файл с ключами из ответа пришлите сюда.",
        buttons(
            ("✅ Я отправила", f"keys:sent:{request['id']}"),
            ("🔐 Войти в kotbot заново", "go:link_kotbot"),
        ),
        parse_mode="HTML",
        back=f"go:conn:{client_id}",
        howto="conn_kotbot",
    )


@router.callback_query(F.data.regexp(r"^conn:text:\d+$"))
async def show_text(callback: CallbackQuery) -> None:
    client_id = _client_id(callback)
    view = await ask(callback, "GET", f"/clients/{client_id}/connection")
    if view is not None:
        await _show_text(callback, client_id, view["request"])


async def _ask_candidate(
    callback: CallbackQuery,
    state: FSMContext,
    client_id: int,
    candidates: list[dict[str, str]],
) -> None:
    # Номера кабинетов kotbot длинные, в кнопку не влезают: в кнопке порядковый номер.
    await state.set_state(KotbotChoice.choosing)
    await state.update_data(client_id=client_id, refs=[item["external_ref"] for item in candidates])
    rows = [
        (f"{item['title']} · {item['external_ref']}"[:60], f"conn:pick:{index}")
        for index, item in enumerate(candidates)
    ]
    await screen.show(
        callback,
        "❓ В kotbot появился рекламный кабинет, но непонятно, этого ли он клиента.\n\n"
        "Выберите кабинет клиента. Если его здесь нет, нажмите «Нашего здесь нет»: бот "
        "продолжит создание.",
        buttons(*rows, ("🙅 Нашего здесь нет", "conn:pick:none")),
        back=f"go:conn:{client_id}",
    )


@router.callback_query(F.data.startswith("conn:pick:"), StateFilter(KotbotChoice.choosing))
async def pick_candidate(callback: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    picked = (callback.data or "").rsplit(":", 1)[1]
    choice = (
        {"reject_refs": data["refs"]}
        if picked == "none"
        else {"confirm_ref": data["refs"][int(picked)]}
    )
    await _kotbot(callback, state, int(data["client_id"]), "create", choice)


# --- ключи клиента ---------------------------------------------------------------


def client_instruction() -> str:
    """Текст, который оператор пересылает клиенту."""
    site = get_settings().public_base_url.rstrip("/")
    return (
        "Здравствуйте! Чтобы мы настроили рекламу, нужны ключи от вашего рекламного кабинета "
        "VK.\n\n"
        "1. Откройте ads.vk.ru и войдите под своей страницей ВКонтакте.\n"
        "2. Если рекламного кабинета ещё нет, создайте его. Подсказка с картинками: "
        f"{site}/instrukciya-vk-cabinet.html\n"
        "3. В рекламном кабинете откройте «Настройки», раздел «Доступ к API», и нажмите "
        "«Запросить доступ». Появятся client_id и client_secret.\n"
        f"4. Откройте свой личный кабинет на нашем сайте: {site}/cabinet.html\n"
        "5. В разделе «Рекламный кабинет» вставьте оба ключа и нажмите «Подключить».\n\n"
        "Никому не пересылайте ключи в переписке: через личный кабинет это безопасно."
    )


@router.callback_query(F.data.regexp(r"^go:keyshelp:\d+$"))
async def show_instruction(callback: CallbackQuery) -> None:
    client_id = _client_id(callback)
    await screen.show(
        callback,
        "📋 Перешлите клиенту этот текст. Нажмите на него, он скопируется.\n\n"
        f"<code>{h(client_instruction())}</code>",
        buttons(("🔑 Ввести ключи самой", f"conn:keys:{client_id}")),
        parse_mode="HTML",
        here=f"go:keyshelp:{client_id}",
        back=f"go:conn:{client_id}",
        howto="conn_client_keys",
    )


@router.callback_query(F.data.regexp(r"^conn:keys:\d+$"))
async def ask_keys(callback: CallbackQuery, state: FSMContext) -> None:
    step_secrets.drop(callback.from_user.id)
    await state.set_state(ClientKeys.entering_id)
    await state.update_data(client_id=_client_id(callback))
    await screen.show(callback, _ASK_ID)


@router.message(StateFilter(ClientKeys.entering_id))
async def got_id(message: Message, state: FSMContext) -> None:
    parts = (message.text or "").split()
    await screen.delete_secret(message)
    if message.from_user is None or not 1 <= len(parts) <= 2:
        await screen.show(
            message, f"⚠️ Нужны только сами ключи, без других слов. Сообщение удалил.\n\n{_ASK_ID}"
        )
        return
    step_secrets.put(message.from_user.id, oauth_id=parts[0])
    if len(parts) == 2:
        step_secrets.put(message.from_user.id, oauth_secret=parts[1])
        await _submit_keys(message, message.from_user.id, state)
        return
    await state.set_state(ClientKeys.entering_secret)
    await screen.show(message, _ASK_SECRET)


@router.message(StateFilter(ClientKeys.entering_secret))
async def got_secret(message: Message, state: FSMContext) -> None:
    parts = (message.text or "").split()
    await screen.delete_secret(message)
    if message.from_user is None or len(parts) != 1:
        await screen.show(message, f"⚠️ Нужен один ключ. Сообщение удалил.\n\n{_ASK_SECRET}")
        return
    step_secrets.put(message.from_user.id, oauth_secret=parts[0])
    await _submit_keys(message, message.from_user.id, state)


@router.callback_query(F.data == "conn:again", StateFilter(ClientKeys.deciding))
async def submit_again(callback: CallbackQuery, state: FSMContext) -> None:
    await _submit_keys(callback, callback.from_user.id, state)


@router.callback_query(F.data == "conn:take", StateFilter(ClientKeys.deciding))
async def take_shared(callback: CallbackQuery, state: FSMContext) -> None:
    """Оператор согласился закрепить общий рекламный кабинет за этим клиентом."""
    await _submit_keys(callback, callback.from_user.id, state, take=True)


async def _submit_keys(
    event: Event, user_id: int, state: FSMContext, *, take: bool = False
) -> None:
    secrets = step_secrets.get(user_id)
    client_id = int((await state.get_data())["client_id"])
    if "oauth_id" not in secrets or "oauth_secret" not in secrets:
        await state.clear()
        await screen.show(event, step_secrets.LOST, back=f"go:conn:{client_id}")
        return
    await screen.busy(event, "⏳ Проверяю ключи в VK…")
    try:
        await core_client.request(
            "POST",
            f"/clients/{client_id}/keys",
            json={
                "client_id": secrets["oauth_id"],
                "client_secret": secrets["oauth_secret"],
                "take_shared": take,
            },
            timeout=core_client.TIMEOUT * 4,
        )
    except CoreUnavailable:
        await state.set_state(ClientKeys.deciding)
        await screen.show(event, core_client.UNAVAILABLE, buttons((screen.BTN_RETRY, "conn:again")))
        return
    except CoreRefused as exc:
        if exc.code in _KEEP_KEYS:
            await state.set_state(ClientKeys.deciding)
            agree = ("✅ Да, закрепить за клиентом", "conn:take")
            retry = (screen.BTN_RETRY, "conn:again")
            await screen.show(
                event, f"⚠️ {exc.text}", buttons(agree if exc.code == "needs_operator" else retry)
            )
            return
        step_secrets.drop(user_id)
        await state.clear()
        await screen.show(
            event,
            f"⚠️ {exc.text}",
            buttons(("🔑 Ввести ключи заново", f"conn:keys:{client_id}")),
            back=f"go:conn:{client_id}",
        )
        return
    step_secrets.drop(user_id)
    await state.clear()
    screen.note(event, "✅ Рекламный кабинет подключён, можно запускать рекламу.")
    await show_connection(event, client_id)
