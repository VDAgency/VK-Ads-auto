"""Настройки оператора: способ подключения по умолчанию и почта панели управления (У17, У20)."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot import core_client, screen
from bot.access import OperatorOnly
from bot.api_client import CoreUnavailable
from bot.core_client import CoreRefused
from bot.keyboards import buttons
from bot.states import PanelEmail
from bot.ui import Event, ask

router = Router(name="settings")
router.message.filter(OperatorOnly())
router.callback_query.filter(OperatorOnly())

_BACK = "nav:settings"


@router.callback_query(F.data == "go:default_method")
async def open_default_method(callback: CallbackQuery) -> None:
    await _show_methods(callback)


async def _show_methods(callback: CallbackQuery) -> None:
    here = "go:default_method"
    data = await ask(callback, "GET", "/settings", retry=here, back=_BACK)
    if data is None:
        return
    current = data["default_connection_method"]
    lines = [
        "🔀 Как подключать рекламный кабинет новым клиентам?",
        "",
        "В карточке клиента способ можно поменять отдельно.",
    ]
    closed = [item for item in data["methods"] if not item["available"]]
    if closed:
        lines += ["", "Пока недоступны:"]
        lines += [f"🔒 {item['title']}: {item['reason']}" for item in closed]
    rows = [
        (
            ("✅ " if item["method"] == current else "") + item["title"],
            f"set:method:{item['method']}",
        )
        for item in data["methods"]
        if item["available"]
    ]
    await screen.show(
        callback, "\n".join(lines), buttons(*rows), here=here, back=_BACK, howto="method"
    )


@router.callback_query(F.data.regexp(r"^set:method:\w+$"))
async def set_default_method(callback: CallbackQuery) -> None:
    method = (callback.data or "").rsplit(":", 1)[1]
    done = await ask(
        callback,
        "PATCH",
        "/settings",
        json={"default_connection_method": method},
        retry=callback.data,
    )
    if done is not None:
        screen.note(callback, "✅ Сохранено.")
        await _show_methods(callback)


@router.callback_query(F.data == "go:panel_email")
async def open_email(callback: CallbackQuery, state: FSMContext) -> None:
    here = "go:panel_email"
    me = await ask(
        callback, "GET", "/admin/me", operator_id=callback.from_user.id, retry=here, back=_BACK
    )
    if me is None:
        return
    if not me["password_set"]:
        await screen.show(
            callback,
            "📧 Почта для входа в панель управления.\n\nСначала задайте пароль, потом почту.",
            buttons(("🔒 Задать пароль", "go:set_password")),
            here=here,
            back=_BACK,
            howto="panel_email",
        )
        return
    await state.set_state(PanelEmail.entering_email)
    current = f"Сейчас: {me['email']}." if me["email"] else "Сейчас почта не указана."
    await screen.show(
        callback,
        f"📧 Почта для входа в панель управления.\n\n{current}\n\nПришлите новую почту: по ней "
        "и паролю можно входить в панель.",
        here=here,
        back=_BACK,
    )


@router.message(StateFilter(PanelEmail.entering_email), F.text)
async def got_email(message: Message, state: FSMContext) -> None:
    email = (message.text or "").strip()
    done = await _send(message, state, "/operator/email", email)
    if done is None:
        return
    pending = str(done["email_pending"])
    await state.set_state(PanelEmail.confirming)
    await state.update_data(email=pending)
    await screen.show(
        message,
        f"📧 Почта {pending}. Проверьте каждую букву.\n\nВсё верно?",
        buttons(("✅ Да, это моя почта", "set:email"), ("✏️ Ввести заново", "go:panel_email")),
    )


@router.callback_query(F.data == "set:email", StateFilter(PanelEmail.confirming))
async def confirm_email(callback: CallbackQuery, state: FSMContext) -> None:
    email = str((await state.get_data())["email"])
    if await _send(callback, state, "/operator/email/confirm", email) is None:
        return
    await state.clear()
    await screen.show(
        callback,
        f"✅ Почта {email} подтверждена. Теперь в панель управления можно входить по ней и паролю.",
        buttons(("🌐 Панель на сайте", "nav:site")),
        back=_BACK,
    )


async def _send(event: Event, state: FSMContext, path: str, email: str) -> dict[str, object] | None:
    """Отправить почту в ядро; отказ оставляет на том же шаге."""
    if event.from_user is None:
        return None
    body = {"operator_telegram_id": event.from_user.id, "email": email}
    try:
        return await core_client.request("POST", path, json=body)
    except CoreUnavailable:
        retry = buttons((screen.BTN_RETRY, "set:email"))
        confirming = await state.get_state() == PanelEmail.confirming.state
        text = core_client.UNAVAILABLE if confirming else f"{core_client.UNAVAILABLE}\n\n{_AGAIN}"
        await screen.show(event, text, retry if confirming else None)
    except CoreRefused as exc:
        await screen.show(
            event, f"⚠️ {exc.text}", buttons(("✏️ Ввести почту заново", "go:panel_email"))
        )
    return None


_AGAIN = "Пришлите почту ещё раз."
