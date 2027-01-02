"""Запросы к внутреннему API ядра и понятные тексты его отказов.

Ответы — обычные словари: разделы бота берут из них по нескольку полей. Тело запроса и
ответа в исключения и журнал не попадает: в нём бывают ключи клиентов.
"""

from __future__ import annotations

from typing import Any, Final

import httpx

from bot.api_client import CoreUnavailable, _admin_auth_cookies, _base_url

TIMEOUT: Final = 30.0
# Запрос ведёт в VK или kotbot: ответ приходит через минуты.
LONG_TIMEOUT: Final = 600.0

_TEXTS: Final[dict[str, str]] = {
    # клиенты
    "client_not_found": "Клиент не найден, возможно, его уже удалили.",
    "client_exists": "Клиент с таким контактом уже есть.",
    "client_archived": "Клиент в архиве. Сначала верните его из архива.",
    "client_not_archived": "Сначала перенесите клиента в архив.",
    "campaign_running": "У клиента идёт реклама. Сначала остановите его кампании.",
    "same_client": "Это один и тот же клиент.",
    "invalid_contact": "Не распознал контакт. Нужен email, телефон или @имя в Telegram.",
    "contact_required": "Нужен хотя бы один контакт: email, телефон или @имя в Telegram.",
    "name_required": "Имя не может быть пустым.",
    "invalid_tax_id": "ИНН состоит из 10 или 12 цифр. Проверьте номер.",
    "tax_id_required": "У клиента не указан ИНН. Впишите его в карточке клиента и повторите.",
    "full_name_required": "Для ИП нужны имя и фамилия. Поправьте имя в карточке и повторите.",
    "value_too_long": "Слишком длинный текст, сократите его.",
    "unknown_method": "Такого способа подключения нет.",
    "method_unavailable": "Этот способ сейчас недоступен.",
    "discount_not_found": "Скидка не найдена.",
    "material_not_found": "Файл не найден, возможно, его уже удалили.",
    "material_used": "Файл уже стоит в рекламе, удалить его нельзя.",
    "too_large": "Файл слишком большой: фото до 10 МБ, видео до 150 МБ.",
    "empty_file": "Файл пустой, пришлите его ещё раз.",
    "upload_interrupted": "Файл не дошёл целиком. Пришлите его ещё раз.",
    "unsupported_type": "Такой файл не подходит. Нужно фото JPG или PNG либо видео MP4.",
    "client_quota": "Место для материалов клиента закончилось. Удалите ненужные файлы.",
    "no_space": "На сервере закончилось место для файлов. Напишите в поддержку бота.",
    "brief_not_found": "Анкета не найдена.",
    "encryption_key_missing": "На сервере не настроено хранение ключей. "
    "Напишите в поддержку бота, контакт есть в разделе «❓ Помощь».",
    "invalid_input": "Не получилось разобрать введённое. Проверьте и пришлите ещё раз.",
    # автомат kotbot
    "auto_disabled": "Автоматическое создание рекламных кабинетов пока выключено. "
    "Введите ключи сами или выберите другой способ.",
    "kotbot_not_configured": "Автомат kotbot ещё не настроен на сервере. "
    "Введите ключи сами или выберите другой способ.",
    "wrong_method": "У клиента выбран другой способ подключения. Смените способ и повторите.",
    "already_connected": "Рекламный кабинет уже подключён.",
    "no_request": "Открытого запроса нет. Начните создание кабинета заново.",
    "wrong_status": "Запрос уже в другом состоянии. Откройте подключение заново.",
    "already_repeated": "Напоминание уже отправляли. Второй раз бот не пишет, чтобы не надоедать.",
    "too_early": "Напомнить можно через 30 минут после просьбы. Пока подождите ответа.",
    "route_not_found": "Это действие пока не включено на сервере. Введите ключи сами.",
    # кампании
    "campaign_not_found": "Кампания не найдена.",
    # аналитика
    "invalid_period": "Не понял даты. Первая дата должна быть не позже второй.",
    "period_too_long": "Слишком длинный период. Можно посмотреть не больше года.",
    # почта панели
    "email_taken": "Эта почта уже занята другим человеком.",
    "invalid_email": "Не похоже на почту. Пришлите адрес вида ivan@mail.ru.",
    "email_not_pending": "Эту почту уже подтвердили или заменили. Введите её заново.",
    "password_not_set": "Сначала задайте пароль панели управления, потом почту.",
    # подключение Telegram клиентом
    "link_code_invalid": "Ссылка устарела или уже использована. Получите новую в личном кабинете.",
    "telegram_taken": "Этот Telegram уже подключён к другому личному кабинету. "
    "Напишите специалисту.",
    "access_revoked": "Доступ к личному кабинету закрыт. Напишите специалисту.",
}
_UNKNOWN: Final = "Не получилось выполнить действие. Обновите экран и попробуйте ещё раз."
UNAVAILABLE: Final = "⚠️ Сервис временно недоступен. Попробуйте ещё раз через минуту."


def refusal_text(code: str) -> str:
    """Готовый текст отказа по коду, когда до ядра дело не дошло."""
    return _TEXTS[code]


class CoreRefused(RuntimeError):
    """Ядро отказало. `text` можно показать человеку, `data` — остальные поля отказа."""

    def __init__(self, code: str, text: str, data: dict[str, Any]) -> None:
        super().__init__(code)
        self.code = code
        self.text = text
        self.data = data


def _refusal(response: httpx.Response) -> CoreRefused | None:
    """Разобрать отказ; `None` — это сбой ядра, а не ответ на действие."""
    try:
        detail = response.json().get("detail")
    except (ValueError, AttributeError):
        detail = None
    if isinstance(detail, dict) and detail.get("code"):
        code = str(detail["code"])
        text = _TEXTS.get(code) if code == "encryption_key_missing" else None
        text = text or " ".join(detail.get("issues") or [])
        text = text or detail.get("reason") or detail.get("message") or _TEXTS.get(code, _UNKNOWN)
        return CoreRefused(code, str(text), detail)
    if response.status_code >= 500 and not (isinstance(detail, str) and detail in _TEXTS):
        return None
    code = detail if isinstance(detail, str) else "invalid_input"
    if response.status_code == 404 and code == "Not Found":
        code = "route_not_found"
    return CoreRefused(code, _TEXTS.get(code, _UNKNOWN), {})


async def request(
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json: dict[str, Any] | None = None,
    content: bytes | None = None,
    operator_id: int | None = None,
    timeout: float = TIMEOUT,  # noqa: ASYNC109 — срок самого HTTP-запроса
) -> dict[str, Any]:
    """Запрос к `/api/v1{path}`. Бросает `CoreRefused` и `CoreUnavailable`.

    `operator_id` нужен только путям `/admin/…`, у которых нет внутреннего двойника.
    """
    cookies = _admin_auth_cookies(operator_id) if operator_id is not None else None
    try:
        async with httpx.AsyncClient(timeout=timeout, cookies=cookies) as client:
            response = await client.request(
                method,
                f"{_base_url()}/api/v1{path}",
                params=params,
                json=json,
                content=content,
            )
    except httpx.HTTPError as exc:
        raise CoreUnavailable(type(exc).__name__) from None
    if response.status_code >= 400:
        refused = _refusal(response)
        if refused is None:
            raise CoreUnavailable(f"core {response.status_code}")
        raise refused
    payload: dict[str, Any] = response.json()
    return payload
