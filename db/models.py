"""Минимальные модели данных со швами мульти-тенанта (Фаза 0).

Полная модель данных разворачивается в последующих фазах (см. PROJECT.md §6).
Здесь заложены инварианты: `account_id` на тенант-скоупленных таблицах и
per-account конфиг интеграций (ключи — в окружении, не глобальные константы).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from db.base import Base, TenantMixin


class Account(Base):
    """Тенант — владелец инстанса данных. Корень изоляции (без `account_id`)."""

    __tablename__ = "account"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255))


class Operator(TenantMixin, Base):
    """Оператор — пользователь, ставящий задачи; принадлежит Account.

    Пароль веб-админки (spec 2026-08-31) — только хеш, по образцу `Client`
    (§`services.password`); `None` — пароль ещё не задан, вход возможен только
    по одноразовой ссылке из Telegram-бота.

    `email_pending` — новая почта, которую ещё надо подтвердить кнопкой в боте (У17).
    `password_reset_hash` — отметка одноразовой ссылки восстановления: сама ссылка в
    базе не хранится, после использования поле стирается.
    """

    __tablename__ = "operator"
    __table_args__ = (Index("uq_operator_account_email", "account_id", "email", unique=True),)

    id: Mapped[int] = mapped_column(primary_key=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True, index=True)
    full_name: Mapped[str | None] = mapped_column(String(255), default=None)
    password_hash: Mapped[str | None] = mapped_column(String(255), default=None)
    password_set_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    sessions_valid_from: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    email: Mapped[str | None] = mapped_column(String(255), default=None)
    email_pending: Mapped[str | None] = mapped_column(String(255), default=None)
    password_reset_hash: Mapped[str | None] = mapped_column(String(64), default=None)
    password_reset_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    tours_seen: Mapped[list[str]] = mapped_column(JSON, default=list)


class IntegrationConfig(TenantMixin, Base):
    """Per-account конфиг интеграций: канал по умолчанию и состояние health-check.

    Сами секреты (ключи VK/бот/Senler) живут в окружении/секретах, а не в
    этой таблице — здесь только привязанные к тенанту параметры выбора канала.

    Строка одна на тенанта, создаётся при первом чтении настроек
    (`services/account_settings.py`).
    """

    __tablename__ = "integration_config"
    __table_args__ = (Index("uq_integration_config_account", "account_id", unique=True),)

    id: Mapped[int] = mapped_column(primary_key=True)
    default_channel: Mapped[str] = mapped_column(String(32), default="vk_api")
    channel_healthy: Mapped[bool] = mapped_column(default=True)
    default_connection_method: Mapped[str] = mapped_column(String(16), default="kotbot")


class AdAccount(TenantMixin, Base):
    """Доступ оператора к рекламному кабинету VK Ads (spec 2026-07-27 §4).

    НЕ путать с `Cabinet`: та описывает, где крутится реклама конкретного клиента
    по конкретному объекту, и создаётся системой при запуске. `AdAccount` — пул
    доступов оператора, заводится руками и несёт секрет.

    Проверено живыми запросами 2026-07-27: параметр `sudo` работает только в
    веб-интерфейсе, через API игнорируется — значит один кабинет = один токен,
    и одним агентским токеном несколько кабинетов не покрыть.

    `token_encrypted`/`refresh_encrypted` — Fernet (`services.secret_box`); наружу
    отдаётся только `token_tail`. Удаление — мягкое: `status='archived'` плюс
    затирание обоих секретов в NULL.

    `advertiser_kind` — чью рекламу размещаем в кабинете: `owner` (владельца) или
    `third_party` (конечного рекламодателя, тогда заполнены `advertiser_*`).
    Признак информационный: маркировку (erid/ЕРИР) присваивает сама площадка.

    `client_id` — привязка к клиенту (spec 2026-08-25 §1.1), необязательная.
    `None` — «общий кабинет оператора», подходит любому клиенту (текущее
    поведение, миграция 0013 добавляет колонку nullable без `server_default`,
    так что все существующие строки остаются общими). Заполнено — кабинет
    закреплён за клиентом и недоступен чужим брифам (`db/repositories.py::
    list_ad_accounts_for_client`, `services/ad_accounts.py::
    list_accounts_for_client`). Уникальность `(account_id, external_id)` не
    трогаем: у одного клиента может быть несколько кабинетов.

    `oauth_client_*_encrypted` — собственная пара ключей кабинета, полученная от
    kotbot (spec 2026-12-22 §8). Пусто — токен обновляется общей парой из окружения.
    `token_expires_at` — когда истечёт токен; пусто — срок неизвестен.
    """

    __tablename__ = "ad_account"
    __table_args__ = (
        Index("ix_ad_account_tenant", "account_id", "status"),
        # Один активный кабинет на один VK-id внутри тенанта. Частичный индекс:
        # архивные строки не мешают завести кабинет заново после удаления.
        Index(
            "uq_ad_account_active",
            "account_id",
            "external_id",
            unique=True,
            sqlite_where=text("status = 'active'"),
            postgresql_where=text("status = 'active'"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(255))
    external_id: Mapped[str] = mapped_column(String(64))
    username: Mapped[str | None] = mapped_column(String(128), default=None)
    token_encrypted: Mapped[str | None] = mapped_column(Text, default=None)
    refresh_encrypted: Mapped[str | None] = mapped_column(Text, default=None)
    oauth_client_id_encrypted: Mapped[str | None] = mapped_column(Text, default=None)
    oauth_client_secret_encrypted: Mapped[str | None] = mapped_column(Text, default=None)
    token_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    token_tail: Mapped[str] = mapped_column(String(8), default="")
    advertiser_kind: Mapped[str] = mapped_column(String(16), default="owner")
    advertiser_name: Mapped[str | None] = mapped_column(String(255), default=None)
    advertiser_inn: Mapped[str | None] = mapped_column(String(16), default=None)
    client_id: Mapped[int | None] = mapped_column(ForeignKey("client.id"), index=True, default=None)
    status: Mapped[str] = mapped_column(String(16), default="active")
    health: Mapped[str] = mapped_column(String(16), default="unknown")
    health_checked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    health_error: Mapped[str | None] = mapped_column(String(255), default=None)
    balance_rub: Mapped[str | None] = mapped_column(String(32), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


class Client(TenantMixin, Base):
    """Клиент оператора. Идентифицируется по контактам; email уникален в рамках тенанта.

    `is_self` — флаг «это сам оператор как клиент своей рекламы» (PROJECT.md §6).
    Пароль (кабинет, spec 2026-07-17) — только хеш; `null` = ещё не установлен.
    Уникальность `(account_id, email)`: NULL-email не конфликтуют (стандартная семантика).
    Почта хранится в нижнем регистре без пробелов по краям.

    `connection_method` — способ подключения рекламного кабинета, `None` — способ по
    умолчанию из настроек. `connection_attempt` растёт при каждом выборе способа.
    `email_confirmed_at` ставится только при входе по ссылке из письма (У2).
    `sessions_valid_from` гасит сессии и ссылки из ответа анкеты, `links_valid_from` —
    ссылки из писем: письмо доказывает владение почтой, поэтому живёт отдельно.
    `login_link_sent_at` ограничивает частоту писем со ссылкой на вход.
    """

    __tablename__ = "client"
    __table_args__ = (
        Index("uq_client_account_email", "account_id", "email", unique=True),
        Index("uq_client_account_telegram_user", "account_id", "telegram_user_id", unique=True),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    full_name: Mapped[str | None] = mapped_column(String(255), default=None)
    email: Mapped[str | None] = mapped_column(String(255), index=True, default=None)
    phone: Mapped[str | None] = mapped_column(String(32), index=True, default=None)
    telegram: Mapped[str | None] = mapped_column(String(64), index=True, default=None)
    is_self: Mapped[bool] = mapped_column(default=False)
    password_hash: Mapped[str | None] = mapped_column(String(255), default=None)
    password_set_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    sessions_valid_from: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    tax_id: Mapped[str | None] = mapped_column(String(16), default=None)
    connection_method: Mapped[str | None] = mapped_column(String(16), default=None)
    connection_attempt: Mapped[int] = mapped_column(Integer, default=0)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    possible_duplicate_of_id: Mapped[int | None] = mapped_column(
        ForeignKey("client.id"), index=True, default=None
    )
    telegram_user_id: Mapped[int | None] = mapped_column(BigInteger, default=None)
    telegram_link_hash: Mapped[str | None] = mapped_column(String(64), default=None)
    telegram_link_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    email_confirmed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    links_valid_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    login_link_sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    oauth_state_hash: Mapped[str | None] = mapped_column(String(64), default=None)
    oauth_state_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    tours_seen: Mapped[list[str]] = mapped_column(JSON, default=list)


class Brief(TenantMixin, Base):
    """Бриф клиента: сырой ответ формы + вариант (физлицо/сообщество) + статус.

    Структурированный разбор делает `services.brief_parser`; здесь хранится исходный
    `payload` (как пришёл с веб-формы/бота) и связь с клиентом по контактам. Поле
    `invite_id` заполняется, если бриф пришёл по токен-ссылке, которую оператор
    заранее отправил через `BriefInvite` (см. spec 2026-07-13).
    """

    __tablename__ = "brief"

    id: Mapped[int] = mapped_column(primary_key=True)
    client_id: Mapped[int | None] = mapped_column(ForeignKey("client.id"), index=True, default=None)
    variant: Mapped[str] = mapped_column(String(32))  # individual | community
    status: Mapped[str] = mapped_column(String(32), default="received")
    source: Mapped[str] = mapped_column(String(32), default="web")  # web | bot
    payload: Mapped[dict[str, str]] = mapped_column(JSON, default=dict)
    invite_id: Mapped[int | None] = mapped_column(
        ForeignKey("brief_invite.id"), index=True, default=None
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # Числовой id объекта рекламы (сообщество/личная страница), разрешённый из
    # короткого адреса при запуске кампании (spec 2026-09-19-block1-remaining-gaps
    # §D). Резолвится один раз и не пересчитывается: заполненные поля значат,
    # что `services/launch_service.py` резолвер больше не вызывает.
    object_numeric_id: Mapped[int | None] = mapped_column(BigInteger, default=None)
    object_resolved_kind: Mapped[str | None] = mapped_column(String(16), default=None)
    object_resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )


class BriefInvite(TenantMixin, Base):
    """Отправленное клиенту приглашение заполнить бриф (см. spec 2026-07-13).

    Один инвайт — одна отправка. Токен уникален и вшит в URL формы; при приёме
    брифа мы находим инвайт по токену и метим его `received`. Статусы: `pending`
    (создан, доставка ещё не начата), `sent` (доставлен через канал), `failed`
    (канал сорвался, оператор получил fallback-текст), `received` (клиент прислал
    бриф), `superseded` (заменён более новым инвайтом того же клиента с той же
    ошибкой). См. §4 спеки для статус-машины.
    """

    __tablename__ = "brief_invite"

    id: Mapped[int] = mapped_column(primary_key=True)
    token: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    variant: Mapped[str] = mapped_column(String(32))  # individual | community
    contact_type: Mapped[str] = mapped_column(String(16))  # email | phone | telegram
    contact_value: Mapped[str] = mapped_column(String(255), index=True)
    # Имя получателя, добытое каналом в момент отправки (Telegram first/last name).
    # None для email/phone и записей до появления фичи. Для читаемого «Ждём бриф».
    contact_name: Mapped[str | None] = mapped_column(String(255), default=None)
    channel: Mapped[str] = mapped_column(String(16))  # telegram | email | manual
    status: Mapped[str] = mapped_column(String(16), default="pending")
    # pending | sent | failed | received | superseded
    error: Mapped[str | None] = mapped_column(String(500), default=None)
    operator_id: Mapped[int] = mapped_column(ForeignKey("operator.id"), index=True)
    client_id: Mapped[int | None] = mapped_column(ForeignKey("client.id"), index=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


class Creative(TenantMixin, Base):
    """Креатив, загруженный оператором под бриф: медиа на диске + заголовок/текст.

    Отправка креатива — триггер создания рекламной кампании (см. spec 2026-07-17).
    Файл лежит в volume РФ-сервера (`CREATIVES_DIR`), в БД — путь и метаданные.
    `material_id` — из какого материала клиента взят креатив: использованный материал
    клиент удалить уже не может.
    """

    __tablename__ = "creative"

    id: Mapped[int] = mapped_column(primary_key=True)
    brief_id: Mapped[int] = mapped_column(ForeignKey("brief.id"), index=True)
    media_type: Mapped[str] = mapped_column(String(16))  # photo | video
    file_path: Mapped[str] = mapped_column(String(500))
    title: Mapped[str | None] = mapped_column(String(255), default=None)
    body: Mapped[str | None] = mapped_column(String(1000), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    material_id: Mapped[int | None] = mapped_column(
        ForeignKey("client_material.id"), index=True, default=None
    )


class ClientMaterial(TenantMixin, Base):
    """Фото или видео, которые клиент прислал для рекламы. Файл на диске, здесь путь."""

    __tablename__ = "client_material"

    id: Mapped[int] = mapped_column(primary_key=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("client.id"), index=True)
    brief_id: Mapped[int | None] = mapped_column(ForeignKey("brief.id"), index=True, default=None)
    media_type: Mapped[str] = mapped_column(String(16))  # photo | video
    file_path: Mapped[str] = mapped_column(String(500))
    original_name: Mapped[str] = mapped_column(String(255))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ClientNotification(TenantMixin, Base):
    """Уведомление клиенту о событии. Уникальный ключ не даёт отправить его дважды.

    `entity_id` — анкета, кампания или номер попытки подключения, смотря по `kind` (У15).
    """

    __tablename__ = "client_notification"
    __table_args__ = (
        UniqueConstraint(
            "account_id", "client_id", "kind", "entity_id", name="uq_client_notification_event"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("client.id"), index=True)
    kind: Mapped[str] = mapped_column(String(32))
    entity_id: Mapped[int] = mapped_column(Integer)
    channel: Mapped[str] = mapped_column(String(16))  # telegram | email
    status: Mapped[str] = mapped_column(String(16))  # sent | failed
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(String(255), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Cabinet(TenantMixin, Base):
    """Рекламный кабинет клиента на площадке (иерархия «Клиент 1:N Кабинет 1:N Кампания»).

    `channel` — канал, которым кабинет создан: `kotbot` | `vk_api` | `stub`
    (свободная строка, без enum — набор каналов расширяется).
    `external_ref` — id или URL кабинета на площадке; None, пока площадка его не вернула.
    `ad_object_url` — объект рекламы: сообщество или личная страница.
    `status`: `creating` | `created` | `failed`.
    Reuse-or-create по четвёрке (account_id, client_id, channel, ad_object_url) —
    индекс `ix_cabinet_reuse` НЕ уникален: история пересозданий допустима,
    актуальным считается самый свежий по id (см. `find_cabinet`).
    """

    __tablename__ = "cabinet"
    __table_args__ = (
        Index("ix_cabinet_reuse", "account_id", "client_id", "channel", "ad_object_url"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("client.id"), nullable=False, index=True)
    channel: Mapped[str] = mapped_column(String(16))
    external_ref: Mapped[str | None] = mapped_column(String(128), default=None)
    ad_object_url: Mapped[str] = mapped_column(String(500))
    ad_object_name: Mapped[str | None] = mapped_column(String(255), default=None)
    status: Mapped[str] = mapped_column(String(16), default="created")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Campaign(TenantMixin, Base):
    """Рекламная кампания, созданная по брифу.

    `status`: `prepared` (подготовлена; боевой запуск VK заблокирован агентским
    статусом ИП, CLAUDE.md §1.4), `launched` (реально запущена), `moderation`
    (на модерации площадки), `stopped` (остановлена), `failed`.
    `external_id` — id кампании во внешней площадке (или синтетический у заглушки).
    `spec_json` — сериализованная `CampaignSpec` (раскладка брифа).
    `cabinet_id` — рекламный кабинет, в котором запущена кампания; NULL у строк,
    созданных до появления таблицы `cabinet` (миграция 0009).
    `ad_account_id` — доступ к кабинету площадки, которым кампания создана. Нужен
    не ради истории: остановить кампанию и забрать её статистику можно только
    токеном ТОГО кабинета, где она заведена (миграция 0010). NULL — у строк,
    созданных, когда токен был один и лежал в `.env`.
    """

    __tablename__ = "campaign"

    id: Mapped[int] = mapped_column(primary_key=True)
    brief_id: Mapped[int] = mapped_column(ForeignKey("brief.id"), index=True)
    client_id: Mapped[int | None] = mapped_column(ForeignKey("client.id"), index=True, default=None)
    cabinet_id: Mapped[int | None] = mapped_column(
        ForeignKey("cabinet.id"), nullable=True, index=True, default=None
    )
    ad_account_id: Mapped[int | None] = mapped_column(
        ForeignKey("ad_account.id"), nullable=True, index=True, default=None
    )
    status: Mapped[str] = mapped_column(String(16), default="prepared")
    objective: Mapped[str] = mapped_column(String(32))
    spec_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    external_id: Mapped[str | None] = mapped_column(String(64), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    launched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


class Stat(TenantMixin, Base):
    """Срез метрик кампании на момент времени (для отчётов и дайджеста)."""

    __tablename__ = "stat"

    id: Mapped[int] = mapped_column(primary_key=True)
    campaign_id: Mapped[str] = mapped_column(String(64), index=True)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    shows: Mapped[float] = mapped_column(default=0.0)
    clicks: Mapped[float] = mapped_column(default=0.0)
    spent: Mapped[float] = mapped_column(default=0.0)
    results: Mapped[float] = mapped_column(default=0.0)


class Referral(TenantMixin, Base):
    """Кто кого привёл (одноуровневая рефералка, Блок 2)."""

    __tablename__ = "referral"

    id: Mapped[int] = mapped_column(primary_key=True)
    referrer_client_id: Mapped[int] = mapped_column(ForeignKey("client.id"), index=True)
    referred_client_id: Mapped[int] = mapped_column(ForeignKey("client.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Discount(TenantMixin, Base):
    """Скидка реферера на 1 месяц (задел под автоматизацию платежей)."""

    __tablename__ = "discount"

    id: Mapped[int] = mapped_column(primary_key=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("client.id"), index=True)
    percent: Mapped[int] = mapped_column(default=0)
    month: Mapped[str] = mapped_column(String(7))  # YYYY-MM
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending | applied
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


class CommunityToken(TenantMixin, Base):
    """Токен сообщества VK для проверки подключения Senler (B2, spec 2026-08-24 §7).

    НЕ путать с `AdAccount`: тот — доступ к рекламному кабинету (Ads API), этот —
    доступ к самому сообществу (classic VK API), нужен только чтобы спросить
    `groups.getCallbackServers` и убедиться, что к сообществу подключён чат-бот
    Senler, прежде чем запускать кампанию с этой целью
    (`services/launch_service.py`). Ключ API Senler здесь не участвует вовсе.

    Токен заводит оператор вручную командой бота (выпускает администратор
    сообщества, привязан к одному сообществу) — отдельный сценарий, не связан с
    `AdAccount`. Оператор вводит только сам токен: `community_id`, `screen_name`
    и `community_name` определяются живым запросом `groups.getById` без
    `group_id` (сообщество опознаёт себя по токену, разведка 2026-08-24) ДО
    сохранения строки — тем же приёмом, что `services/ad_accounts.py::add_account`
    для рекламных кабинетов. Это убирает целый класс ошибок оператора («перепутал
    сообщество») и заодно подтверждает, что токен рабочий.

    `screen_name` — короткий адрес сообщества (`vk.ru/djbeauty` → `djbeauty`,
    в нижнем регистре): клиенты в брифе почти всегда присылают именно его, а не
    числовой id, поэтому запуск (`db/community_tokens.py::find_decrypted_token`)
    сопоставляет сообщество из брифа с сохранённым токеном по любому из двух
    признаков. `community_name` — только для читаемого ответа оператору, секретом
    не является.

    Шифрование — Fernet (`services.secret_box`), тем же ключом, что и токены
    кабинетов; наружу расшифрованный токен не отдаётся никогда, кроме внутренней
    проверки перед запуском (`db/community_tokens.py::get_decrypted_token`,
    `find_decrypted_token`).

    `status`: `active` | `archived`. Второй токен того же сообщества не
    дублирует строку, а архивирует прежнюю: индекс `uq_community_token_active` —
    частичный, один активный токен на сообщество внутри тенанта.
    """

    __tablename__ = "community_token"
    __table_args__ = (
        Index(
            "uq_community_token_active",
            "account_id",
            "community_id",
            unique=True,
            sqlite_where=text("status = 'active'"),
            postgresql_where=text("status = 'active'"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    community_id: Mapped[str] = mapped_column(String(32))
    # Короткий адрес сообщества (без домена и префикса `club`/`public`), в
    # нижнем регистре — так, как отдаёт VK и как разбирается ссылка из брифа.
    screen_name: Mapped[str] = mapped_column(String(64))
    # Название сообщества — только для читаемого ответа оператору, не секрет.
    community_name: Mapped[str] = mapped_column(String(255))
    token_encrypted: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ClientBankDetails(TenantMixin, Base):
    """Банковские реквизиты клиента для документов (кабинет, spec 2026-09-19 §E).

    Решение 2026-07-25: реквизиты живут в личном кабинете клиента, не в брифе (бриф —
    параметры VK, реквизиты нужны только для оформления документов). Хранятся
    открытым текстом: не секрет доступа, сервер в РФ (152-ФЗ соблюдён локацией, не
    шифрованием этих данных). Формат и контрольные суммы проверяет
    `services/bank_details.py` до сохранения строки. Одна запись на клиента —
    `UniqueConstraint(account_id, client_id)`; сохранение всегда заменяет прежнюю.
    """

    __tablename__ = "client_bank_details"
    __table_args__ = (
        UniqueConstraint("account_id", "client_id", name="uq_client_bank_details_account_client"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("client.id"), index=True)
    payer_name: Mapped[str] = mapped_column(String(255))
    bank_name: Mapped[str] = mapped_column(String(255))
    bik: Mapped[str] = mapped_column(String(9))
    settlement_account: Mapped[str] = mapped_column(String(20))
    correspondent_account: Mapped[str] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class KotbotChat(TenantMixin, Base):
    """Чат с kotbot во ВКонтакте (spec 2026-12-22 §7).

    По одной строке каждого вида на тенанта. `community`: пишет бот сообщества, нужен
    ключ сообщества. `personal`: пишет личная страница через сервис `kotbot`, ключа
    здесь нет. `peer_id` пуст, пока оператор не выбрал чат из списка.
    `last_seen_cmid` — последнее разобранное сообщение чата.
    """

    __tablename__ = "kotbot_chat"
    __table_args__ = (Index("uq_kotbot_chat_account_kind", "account_id", "kind", unique=True),)

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), default="community")
    token_encrypted: Mapped[str | None] = mapped_column(Text, default=None)
    community_id: Mapped[str | None] = mapped_column(String(64), default=None)
    community_name: Mapped[str] = mapped_column(String(255), default="")
    peer_id: Mapped[int | None] = mapped_column(BigInteger, default=None)
    peer_title: Mapped[str | None] = mapped_column(String(255), default=None)
    last_seen_cmid: Mapped[int] = mapped_column(Integer, default=0)
    # Сколько опросов подряд не удалось разобрать следующее сообщение.
    stuck_polls: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(String(255), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class KeyRequest(TenantMixin, Base):
    """Запрос пары ключей кабинета у kotbot (spec 2026-12-22 §7).

    `status`: `draft` (текст готов, не отправлен) → `sent` (ждём ответ) → `done`;
    `review` — ключи пришли, но номер кабинета не совпал с `cabinet_ref`, решает
    оператор; `cancelled` — снят. Автомат kotbot начинает раньше: `creating` (создаём
    рекламный кабинет, номера ещё нет) → `sent`, при сбое `create_failed`.
    `channel`: `manual` | `vk_chat` | `vk_personal`.

    `credentials_encrypted` заполнено только в `review` и стирается при любом исходе.
    `random_id` фиксирован на запрос: повторная отправка не создаёт второе сообщение.
    """

    __tablename__ = "key_request"
    __table_args__ = (Index("ix_key_request_tenant", "account_id", "status"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("client.id"), index=True)
    brief_id: Mapped[int | None] = mapped_column(ForeignKey("brief.id"), index=True, default=None)
    cabinet_ref: Mapped[str | None] = mapped_column(String(128), default=None)
    cabinet_title: Mapped[str | None] = mapped_column(String(255), default=None)
    status: Mapped[str] = mapped_column(String(16), default="draft")
    channel: Mapped[str] = mapped_column(String(16), default="manual")
    message_text: Mapped[str] = mapped_column(Text)
    random_id: Mapped[int] = mapped_column(Integer)
    sent_cmid: Mapped[int | None] = mapped_column(Integer, default=None)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    last_reminded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    warned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    repeated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
    found_external_id: Mapped[str | None] = mapped_column(String(64), default=None)
    found_title: Mapped[str | None] = mapped_column(String(255), default=None)
    credentials_encrypted: Mapped[str | None] = mapped_column(Text, default=None)
    ad_account_id: Mapped[int | None] = mapped_column(ForeignKey("ad_account.id"), default=None)
    last_error: Mapped[str | None] = mapped_column(String(255), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
