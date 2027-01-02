"""Инлайн-клавиатуры сценариев. «Назад» и «Главное меню» добавляет `bot/screen.py`."""

from __future__ import annotations

from typing import Final

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from bot.screen import BTN_MENU, BTN_RETRY, MENU_CD

# Кнопки нижней клавиатуры прошлых версий: у операторов она может ещё висеть. Нажатие
# работает как раньше и заодно убирает клавиатуру (`bot/dialog.py`).
BTN_SEND_BRIEF = "📨 Отправить бриф"
BTN_PENDING = "📥 Ждём бриф"
LEGACY_BUTTONS = (BTN_SEND_BRIEF, BTN_PENDING)


def buttons(*items: tuple[str, str]) -> InlineKeyboardMarkup:
    """Кнопки столбиком: `(подпись, callback_data)`."""
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=text, callback_data=cd)] for text, cd in items]
    )


def variant_keyboard() -> InlineKeyboardMarkup:
    """Выбор варианта брифа: физлицо / ИП (бизнес)."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Физлицо", callback_data="variant:individual"),
                InlineKeyboardButton(text="ИП / бизнес", callback_data="variant:community"),
            ]
        ]
    )


def cabinets_keyboard(items: list[tuple[str, str]]) -> InlineKeyboardMarkup:
    """Список кабинетов инлайн-кнопками. `items` = [(cabinet_id, подпись)]."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=label, callback_data=f"cabinet:{cid}")]
            for cid, label in items
        ]
    )


def recent_briefs_keyboard(items: list[tuple[int, str]]) -> InlineKeyboardMarkup | None:
    """Кнопки открытия присланных брифов. `items` = [(brief_id, подпись)].

    Пустой список → `None` (нечего показывать). Подпись обрезается до 60 символов
    (лимит текста инлайн-кнопки Telegram — 64 байта, берём с запасом).
    """
    if not items:
        return None
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"📄 {label[:60]}", callback_data=f"brief:{brief_id}")]
            for brief_id, label in items
        ]
    )


def brief_card_keyboard(brief_id: int, *, needs_creative: bool = True) -> InlineKeyboardMarkup:
    """Действия над карточкой брифа: правки, креатив либо запуск без него.

    Продвижение готового поста, клипа или трека креатива не требует — объявлением
    служит сам объект. Показывать там кнопку загрузки значило бы просить у оператора
    картинку, которая никуда не пойдёт.
    """
    rows = [[InlineKeyboardButton(text="✏️ Внести правки", callback_data=f"edit:{brief_id}")]]
    if needs_creative:
        rows.append(
            [InlineKeyboardButton(text="🖼 Загрузить креатив", callback_data=f"creative:{brief_id}")]
        )
    else:
        rows.append(
            [
                InlineKeyboardButton(
                    text="🚀 Запустить без креатива", callback_data=f"launch:{brief_id}"
                )
            ]
        )
    rows.append(
        [
            InlineKeyboardButton(
                text="🔑 Запросить ключи у kotbot", callback_data=f"keys:new:{brief_id}"
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def creative_confirm_keyboard() -> InlineKeyboardMarkup:
    """Подтверждение запуска кампании с креативом (тратит бюджет клиента).

    Тот же текст кнопки, что у `launch_confirm_keyboard` (сценарий без креатива,
    ревью операторского опыта §2.1): оба нажатия запускают кампанию, а к этому
    моменту оператор уже видел слово «Отправить» для медиа и текста — третье
    значение того же слова путает.
    """
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🚀 Запустить", callback_data="creative_send"),
                InlineKeyboardButton(text="✖ Отмена", callback_data="creative_cancel"),
            ]
        ]
    )


def hashtags_choice_keyboard() -> InlineKeyboardMarkup:
    """Шаг «хэштеги» после описания креатива (Task 5): добавить или пропустить.

    Пропуск ведёт прямо к подтверждению запуска, как раньше без этого шага.
    """
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="#️⃣ Добавить", callback_data="hashtags_add"),
                InlineKeyboardButton(text="Без хэштегов", callback_data="hashtags_skip"),
            ]
        ]
    )


def launch_retry_keyboard(retry_cd: str, cancel_cd: str) -> InlineKeyboardMarkup:
    """Ядро не ответило: повторить с теми же данными или отменить."""
    return buttons((BTN_RETRY, retry_cd), ("✖ Отмена", cancel_cd))


def hashtags_skip_keyboard() -> InlineKeyboardMarkup:
    """Кнопка «Без хэштегов» на экране ввода строки — путь наружу без набора текста.

    Тот же `callback_data`, что и в `hashtags_choice_keyboard`: один хендлер
    обрабатывает пропуск из обоих состояний (выбора и ввода) — оператору
    незачем печатать что-то, чтобы отказаться от хэштегов.
    """
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="Без хэштегов", callback_data="hashtags_skip")]]
    )


def launch_confirm_keyboard(brief_id: int, ad_account_id: int) -> InlineKeyboardMarkup:
    """Подтверждение запуска кампании без креатива (карточка подтверждения, Т3).

    В отличие от `creative_confirm_keyboard` кладём оба id в `callback_data`: у
    сценария «без креатива» нет отдельного FSM-состояния, которое хранило бы их
    между показом карточки и нажатием кнопки.
    """
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🚀 Запустить", callback_data=f"nocre_confirm:{brief_id}:{ad_account_id}"
                ),
                InlineKeyboardButton(text="✖ Отмена", callback_data="nocre_cancel"),
            ]
        ]
    )


def relaunch_confirm_keyboard(brief_id: int) -> InlineKeyboardMarkup:
    """409 `campaign_already_exists` в сценарии с креативом (задача 6): повторить
    тем же креативом (`allow_relaunch=True`) либо отменить — материалы остаются
    в FSM, повторного набора не требуется (`bot/handlers/creative.py`)."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🚀 Запустить ещё одну", callback_data=f"creative_relaunch:{brief_id}"
                ),
                InlineKeyboardButton(text="✖ Отмена", callback_data="creative_cancel"),
            ]
        ]
    )


def relaunch_confirm_keyboard_no_creative(
    brief_id: int, ad_account_id: int
) -> InlineKeyboardMarkup:
    """То же самое для сценария без креатива. Оба id — в `callback_data`: у этого
    сценария нет FSM-состояния между показом карточки и повтором (тот же приём,
    что в `launch_confirm_keyboard`)."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🚀 Запустить ещё одну",
                    callback_data=f"nocre_relaunch:{brief_id}:{ad_account_id}",
                ),
                InlineKeyboardButton(text="✖ Отмена", callback_data="nocre_cancel"),
            ]
        ]
    )


def code_keypad() -> InlineKeyboardMarkup:
    """Цифровая клавиатура для кода авторизации юзер-бота (/link_userbot).

    Код входа НЕЛЬЗЯ отправлять сообщением: Telegram видит код в исходящем
    сообщении аккаунта и блокирует вход (анти-фишинг), даже если код верный.
    Кнопки передают цифры через callback_data — исходящих сообщений нет,
    вход не блокируется.
    """
    digit_rows = [["1", "2", "3"], ["4", "5", "6"], ["7", "8", "9"]]
    rows = [
        [InlineKeyboardButton(text=digit, callback_data=f"code:d:{digit}") for digit in row]
        for row in digit_rows
    ]
    rows.append(
        [
            InlineKeyboardButton(text="⌫", callback_data="code:del"),
            InlineKeyboardButton(text="0", callback_data="code:d:0"),
            InlineKeyboardButton(text="✅ Готово", callback_data="code:ok"),
        ]
    )
    rows.append([InlineKeyboardButton(text="✖ Отмена", callback_data="code:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def kotbot_strategy_keyboard() -> InlineKeyboardMarkup:
    """Выбор стратегии входа на kotbot.ru (/link_kotbot): почта / VK / отмена."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📧 Почта и пароль", callback_data="kotbot:email")],
            [InlineKeyboardButton(text="🔵 VK-аккаунт", callback_data="kotbot:vk")],
            [InlineKeyboardButton(text="Отмена", callback_data="kotbot:cancel")],
        ]
    )


# Подписи периодов статистики (callback `stats:{cabinet_id}:{period}`).
_PERIOD_LABELS = [("all", "С запуска"), ("month", "Месяц"), ("week", "Неделя")]


def stats_period_keyboard(cabinet_id: str) -> InlineKeyboardMarkup:
    """Переключатель периода метрик кабинета."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=label, callback_data=f"stats:{cabinet_id}:{period}")
                for period, label in _PERIOD_LABELS
            ]
        ]
    )


# --- рекламные кабинеты (spec 2026-07-27 §10) --------------------------------


def ad_accounts_keyboard(has_accounts: bool) -> InlineKeyboardMarkup:
    """Действия над списком кабинетов. Кнопки удаления/проверки — только если есть что."""
    rows = [[InlineKeyboardButton(text="➕ Добавить кабинет", callback_data="adacc:add")]]
    if has_accounts:
        rows.append(
            [
                InlineKeyboardButton(text="🔄 Проверить", callback_data="adacc:check"),
                InlineKeyboardButton(text="🗑 Удалить", callback_data="adacc:del"),
            ]
        )
        rows.append(
            [InlineKeyboardButton(text="🔗 Привязать к клиенту", callback_data="adacc:client")]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def ad_account_pick_keyboard(items: list[tuple[int, str]], action: str) -> InlineKeyboardMarkup:
    """Выбор кабинета из списка. `action` разводит сценарии: check / del / launch."""
    rows = [
        [InlineKeyboardButton(text=label[:60], callback_data=f"adacc:{action}:{account_id}")]
        for account_id, label in items
    ]
    rows.append([InlineKeyboardButton(text="✖ Отмена", callback_data="adacc:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def ad_account_kind_keyboard() -> InlineKeyboardMarkup:
    """Чью рекламу размещаем в кабинете: владельца или третьего лица."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="Свою рекламу", callback_data="adacckind:owner")],
            [
                InlineKeyboardButton(
                    text="Рекламу третьего лица", callback_data="adacckind:third_party"
                )
            ],
            [InlineKeyboardButton(text="✖ Отмена", callback_data="adacc:cancel")],
        ]
    )


def ad_account_delete_confirm_keyboard(account_id: int) -> InlineKeyboardMarkup:
    """Подтверждение удаления: токен стирается безвозвратно, спрашиваем явно."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🗑 Да, удалить", callback_data=f"adacc:delok:{account_id}"
                ),
                InlineKeyboardButton(text="✖ Отмена", callback_data="adacc:cancel"),
            ]
        ]
    )


# Клиентов сейчас девять, со временем станет больше — режем список на страницы,
# а не вываливаем всех разом: длинная клавиатура неудобна для выбора и рискует
# упереться в лимиты Telegram на число рядов.
_CLIENTS_PAGE_SIZE = 8


def client_pick_keyboard(
    items: list[tuple[int, str]], page: int, action: str
) -> InlineKeyboardMarkup:
    """Выбор клиента для привязки кабинета — постранично, с быстрым «оставить общим».

    Общая клавиатура для двух сценариев (`bot/handlers/ad_accounts.py`): привязка
    при добавлении нового кабинета и перепривязка уже заведённого. `items` — уже
    готовый список `[(client_id, подпись)]`; функция сама режет его на страницы
    по `_CLIENTS_PAGE_SIZE`, поэтому вызывающая сторона не хранит постраничные
    срезы отдельно. `action` — префикс callback_data, который разводит сценарии
    и (для перепривязки) несёт id кабинета:
    `{action}:none` — оставить общим, `{action}:{client_id}` — закрепить,
    `{action}:pg:{page}` — другая страница.
    """
    start = page * _CLIENTS_PAGE_SIZE
    page_items = items[start : start + _CLIENTS_PAGE_SIZE]
    rows = [[InlineKeyboardButton(text="🌐 Оставить общим", callback_data=f"{action}:none")]]
    rows += [
        [InlineKeyboardButton(text=label[:60], callback_data=f"{action}:{client_id}")]
        for client_id, label in page_items
    ]
    nav: list[InlineKeyboardButton] = []
    if page > 0:
        nav.append(
            InlineKeyboardButton(text="◀ Ещё клиенты", callback_data=f"{action}:pg:{page - 1}")
        )
    if start + _CLIENTS_PAGE_SIZE < len(items):
        nav.append(
            InlineKeyboardButton(text="Ещё клиенты ▶", callback_data=f"{action}:pg:{page + 1}")
        )
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton(text="✖ Отмена", callback_data="adacc:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def cabinet_create_confirm_keyboard(brief_id: int, action: str) -> InlineKeyboardMarkup:
    """Кнопки шага C1 (план 2026-08-25, волна C): завести клиенту кабинет
    автоматически либо выбрать кабинет вручную, как раньше.

    `action` разводит сценарии запуска (`creative` — с креативом, `nocre` — без
    него) — та же схема, что у `ad_account_pick_keyboard`: каждый сценарий читает
    только свой префикс callback_data, поэтому кнопки одного сценария не могут
    случайно попасть в обработчик другого.
    """
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ Создать кабинет", callback_data=f"cabcreate:{action}:{brief_id}"
                )
            ],
            [
                InlineKeyboardButton(
                    text="🗂 Выбрать кабинет вручную",
                    callback_data=f"cabcreate_skip:{action}:{brief_id}",
                )
            ],
        ]
    )


def launch_goal_keyboard(brief_id: int, goals: list[tuple[str, str, bool]]) -> InlineKeyboardMarkup:
    """Выбор цели рекламы. `goals` = [(код, подпись, доступна)].

    Нереализованные цели показываем «серыми»: оператор видит план развития, но
    нажатие сообщает, что цель ещё не готова, — молча подменять цель нельзя.
    """
    rows = [
        [
            InlineKeyboardButton(
                text=label if enabled else f"{label} — скоро",
                callback_data=f"goal:{code}:{brief_id}" if enabled else "goal:soon",
            )
        ]
        for code, label, enabled in goals
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def userbot_status_keyboard() -> InlineKeyboardMarkup:
    """Кнопки экрана диагностики юзербота: проверка по сети и матрица точек."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🔄 Проверить сейчас", callback_data="ubstatus:probe")],
            [InlineKeyboardButton(text="🧪 Точки подключения", callback_data="ubstatus:endpoints")],
        ]
    )


def email_fallback_keyboard(email: str) -> InlineKeyboardMarkup:
    """Предложение отправить бриф письмом, когда Telegram не принял сообщение.

    Сам email в `callback_data` не кладём — он не влезает в лимит 64 байта и живёт
    в данных FSM. Кнопка только подтверждает намерение: отправку начинает оператор.
    """
    label = f"📧 Отправить на {email}"[:60]
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=label, callback_data="invite_email")],
            [InlineKeyboardButton(text="✖ Не надо", callback_data="invite_cancel")],
        ]
    )


# --- справочник /help ---------------------------------------------------------

# Кнопка справочника несёт АДРЕС назначения (`help:s:{раздел}:{страница}`), а не
# команду «следующая». Поэтому один хендлер отрисовывает любую комбинацию, а
# позиция переживает рестарт бота: состояние целиком лежит в callback_data.
HELP_MENU_CD: Final = "help:menu"
HELP_PAGE_PREFIX: Final = "help:s:"

# Подпись кнопки инлайн-клавиатуры ограничена 64 байтами — режем с запасом.
_HELP_LABEL_MAX = 30


def help_page_cd(key: str, page: int) -> str:
    """callback_data страницы справочника: `help:s:{ключ раздела}:{номер с нуля}`."""
    return f"{HELP_PAGE_PREFIX}{key}:{page}"


def help_menu_keyboard(items: list[tuple[str, str]]) -> InlineKeyboardMarkup:
    """Меню разделов справочника. `items` = [(ключ раздела, подпись с иконкой)].

    По одной кнопке в строке: названия разделов длинные, в два столбца обрежутся.
    Каждая кнопка открывает первую страницу своего раздела.
    """
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=label, callback_data=help_page_cd(key, 0))]
            for key, label in items
        ]
        + [[InlineKeyboardButton(text=BTN_MENU, callback_data=MENU_CD)]]
    )


def help_page_keyboard(
    section_key: str,
    page: int,
    total: int,
    *,
    next_section: tuple[str, str] | None = None,
) -> InlineKeyboardMarkup:
    """Навигация внутри раздела. `page` — с нуля, `total` — число страниц раздела.

    На первой странице «Назад» ведёт в меню разделов: кнопка остаётся на том же
    месте, поэтому сетка не прыгает при листании, а «назад» читается как «на
    уровень выше». На последней странице «Далее» открывает следующий раздел —
    справочник читают подряд, и тупик в конце раздела заставлял бы искать выход.
    Идти дальше некуда (последний раздел) — кнопку прячем, врать не надо.
    """
    back_cd = help_page_cd(section_key, page - 1) if page > 0 else HELP_MENU_CD
    nav = [InlineKeyboardButton(text="⬅️ Назад", callback_data=back_cd)]
    if page + 1 < total:
        nav.append(
            InlineKeyboardButton(text="Далее ▶", callback_data=help_page_cd(section_key, page + 1))
        )
    elif next_section is not None:
        next_key, next_label = next_section
        # Подпись называет пункт назначения: переход в другой раздел не должен
        # быть неожиданным.
        nav.append(
            InlineKeyboardButton(
                text=f"▶ {next_label}"[:_HELP_LABEL_MAX],
                callback_data=help_page_cd(next_key, 0),
            )
        )
    return InlineKeyboardMarkup(
        inline_keyboard=[
            nav,
            [InlineKeyboardButton(text="≡ Разделы справки", callback_data=HELP_MENU_CD)],
            [InlineKeyboardButton(text=BTN_MENU, callback_data=MENU_CD)],
        ]
    )
