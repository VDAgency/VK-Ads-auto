"""FSM-состояния бота."""

from __future__ import annotations

from aiogram.fsm.state import State, StatesGroup


class SendBrief(StatesGroup):
    """Сценарий «отправить бриф клиенту»."""

    choosing_variant = State()  # выбор: физлицо / ИП
    entering_contact = State()  # ввод контакта клиента
    # Telegram не принял — предлагаем письмо. Отправляем только по явному нажатию.
    offering_email = State()  # показана кнопка «Отправить на <email>»
    entering_fallback_email = State()  # email клиента неизвестен, просим ввести


class LinkUserbot(StatesGroup):
    """Сценарий «подключить юзер-бота»: телефон → код → пароль 2FA (spec §9)."""

    entering_phone = State()  # ввод номера телефона Анастасии
    entering_code = State()  # ввод кода из Telegram
    entering_password = State()  # ввод пароля 2FA (если включён)


class LinkKotbot(StatesGroup):
    """Сценарий «подключить kotbot»: стратегия → логин → пароль → код (spec 2026-07-17 §5)."""

    choosing_strategy = State()  # выбор: почта+пароль / VK-аккаунт
    entering_login = State()  # ввод логина (почта или логин VK)
    entering_password = State()  # ввод пароля (сообщение сразу удаляется)
    entering_code = State()  # ввод кода подтверждения (сообщение сразу удаляется)


class EditBrief(StatesGroup):
    """Сценарий «внести правки в бриф»: правки формата `номер.значение` (PROJECT.md §4.1.6)."""

    entering_edits = State()  # ввод правок (много строк за раз)


class UploadCreative(StatesGroup):
    """Сценарий «загрузить креатив»: медиа → описание → хэштеги → отправка (триггер
    запуска РК). Шаг хэштегов (Task 5, spec 2026-09-19-block1-remaining-gaps §B)
    вставлен между описанием и подтверждением: единственный вызов ядра
    (`POST /briefs/{id}/creative`) должен нести уже готовую строку хэштегов."""

    waiting_media = State()  # ждём фото/видео
    waiting_description = State()  # ждём заголовок + текст
    waiting_hashtags_choice = State()  # «Добавить хэштеги?» — добавить / без хэштегов
    waiting_hashtags = State()  # ждём строку хэштегов (либо «Без хэштегов» кнопкой)


class AddAdAccount(StatesGroup):
    """Сценарий «добавить рекламный кабинет» (spec 2026-07-27 §10).

    Токен приходит сообщением, которое удаляется сразу после приёма, — тот же
    приём, что для пароля в `/link_kotbot`.
    """

    choosing_kind = State()  # своя реклама / реклама третьего лица
    entering_advertiser = State()  # название и ИНН конечного рекламодателя
    choosing_client = State()  # за каким клиентом закрепить кабинет (или общий)
    entering_token = State()  # ввод токена (сообщение сразу удаляется)


class KeyRequestFlow(StatesGroup):
    """Запрос ключей кабинета у kotbot (`/keys`, spec 2026-12-22 §5).

    Сообщения с ключами удаляются сразу после приёма; в состоянии лежат только
    номера брифа и запроса.
    """

    entering_cabinet = State()  # номер кабинета из kotbot
    entering_keys = State()  # файл или текст с ключами (сообщение сразу удаляется)
    entering_chat_token = State()  # ключ сообщества (сообщение сразу удаляется)


class AddCommunityToken(StatesGroup):
    """Сценарий «привязать токен сообщества для проверки Senler» (B2, spec 2026-08-24 §7).

    Токен приходит сообщением, которое удаляется сразу после приёма — тот же
    приём, что у `AddAdAccount.entering_token`. Id сообщества оператор не
    вводит вовсе — `groups.getById` называет сообщество по одному лишь токену
    (`core/api/v1/senler.py`), поэтому у сценария всего один шаг.
    """

    entering_token = State()  # ввод токена сообщества (сообщение сразу удаляется)


class UnlinkCommunityToken(StatesGroup):
    """Сценарий «отвязать токен сообщества» (ревью 2026-08-24, дефект 3).

    Раньше `db.community_tokens.delete_community_token` существовал, но
    ниоткуда не вызывался — у оператора не было способа снять устаревшую или
    ошибочную привязку иначе как правкой базы руками. Адрес/id сообщества — не
    секрет (в отличие от `AddCommunityToken.entering_token`), поэтому сообщение
    не удаляется.
    """

    entering_reference = State()  # короткий адрес сообщества или его числовой id


class SetPassword(StatesGroup):
    """Сценарий «задать пароль входа в веб-кабинет» (`/set_password`).

    Пароль приходит сообщением, которое удаляется сразу после приёма — тот же
    приём, что у `AddAdAccount.entering_token`.
    """

    entering_password = State()  # ввод пароля (сообщение сразу удаляется)


class LaunchCampaign(StatesGroup):
    """Сценарий запуска: кабинет → цель → креатив (spec 2026-07-27 §9).

    Кабинет и цель спрашиваем ДО материалов: если живого кабинета нет, оператор
    узнает об этом сразу, а не после выгрузки видео.
    """

    choosing_cabinet = State()  # выбор рекламного кабинета
    choosing_goal = State()  # выбор цели рекламы


class FindClient(StatesGroup):
    """Поиск клиента по имени или контакту."""

    entering_query = State()


class AddClient(StatesGroup):
    """Новый клиент без анкеты: имя и один контакт."""

    entering_name = State()
    entering_contact = State()


class EditClient(StatesGroup):
    """Правка одного поля карточки клиента."""

    entering_value = State()


class AddMaterial(StatesGroup):
    """Файл для рекламы в материалы клиента."""

    waiting_file = State()


class ClientKeys(StatesGroup):
    """Оператор вводит ключи клиента сам. Ключи — только в `step_secrets`."""

    entering_id = State()
    entering_secret = State()
    # Ключи приняты, нужен ответ кнопкой: повторить или закрепить общий кабинет.
    deciding = State()


class KotbotChoice(StatesGroup):
    """kotbot нашёл похожие рекламные кабинеты, оператор выбирает свой."""

    choosing = State()


class AnalyticsDates(StatesGroup):
    """Свои даты в аналитике."""

    entering_dates = State()


class PanelEmail(StatesGroup):
    """Почта для входа в панель управления: ввод и подтверждение кнопкой."""

    entering_email = State()
    confirming = State()
