"""Отправка письма со ссылкой для входа в кабинет (технический отправитель support@).

Информационные письма (ссылка на бриф) уходят от info@; технические (вход/сброс
пароля) — от support@ (архитектурное решение 2026-07-17, [[reference-smtp-beget-mailboxes]]).
Ошибки отправки поглощаются (логируем тип), чтобы `request-link` не раскрывал наличие
клиента и не падал (spec §5.3/§7).
"""

from __future__ import annotations

import logging

from config.settings import Settings, get_settings

from services.delivery.email import SmtpDelivery

logger = logging.getLogger(__name__)

_SUBJECT = "Вход в личный кабинет VK Ads Auto"
_RESET_SUBJECT = "Новый пароль для панели управления VK Ads Auto"


def _support_delivery(cfg: Settings) -> SmtpDelivery:
    return SmtpDelivery(
        host=cfg.smtp_host,
        port=cfg.smtp_port,
        user=cfg.smtp_support_user,
        password=cfg.smtp_support_password.get_secret_value(),
        from_name=cfg.smtp_support_from_name,
    )


def _body(magic_link: str) -> str:
    return (
        "Здравствуйте!\n\n"
        "Чтобы войти в личный кабинет и задать пароль, перейдите по ссылке:\n"
        f"{magic_link}\n\n"
        "Ссылка действует ограниченное время. Если вы не запрашивали вход — "
        "просто проигнорируйте это письмо.\n\n"
        "При первом входе установите пароль и запишите его — по нему вы будете "
        "входить в кабинет в дальнейшем."
    )


async def send_login_link(email: str, magic_link: str, *, settings: Settings | None = None) -> bool:
    """Отправить письмо со ссылкой входа. True — отправлено; False — не сконфигурирован/ошибка."""
    return await send_letter(email, _SUBJECT, _body(magic_link), settings=settings)


async def send_letter(
    email: str, subject: str, body: str, *, settings: Settings | None = None
) -> bool:
    """Отправить клиенту письмо от support@. True — отправлено; False — не настроено/ошибка."""
    ok = await _support_delivery(settings or get_settings()).send_email(email, subject, body)
    if not ok:
        logger.warning("client letter not sent (SMTP unconfigured or send error)")
    return ok


def _reset_body(link: str) -> str:
    return (
        "Здравствуйте!\n\n"
        "Чтобы задать новый пароль для панели управления, перейдите по ссылке:\n"
        f"{link}\n\n"
        "Ссылка действует 15 минут и срабатывает один раз. Если вы её не запрашивали, "
        "просто проигнорируйте это письмо: пароль останется прежним."
    )


async def send_password_reset_link(email: str, link: str) -> None:
    """Письмо оператору со ссылкой на новый пароль. Ошибка только в журнале."""
    cfg = get_settings()
    if not await _support_delivery(cfg).send_email(email, _RESET_SUBJECT, _reset_body(link)):
        logger.warning("operator password reset email not sent (SMTP unconfigured or send error)")


def client_letter(text: str, cabinet_url: str, *, login_link: str | None, from_form: bool) -> str:
    """Текст письма-уведомления.

    `from_form` — письмо в ответ на анкету: адрес в неё мог вписать посторонний, поэтому
    имени и других данных из анкеты в письме нет.
    """
    parts = ["Здравствуйте!", text]
    if login_link is not None:
        parts.append(
            "Чтобы войти в личный кабинет и задать пароль, перейдите по ссылке:\n"
            f"{login_link}\n\nСсылка действует 24 часа."
        )
    else:
        parts.append(f"Личный кабинет:\n{cabinet_url}")
        if from_form:
            parts.append("Ссылку для входа мы недавно уже отправили отдельным письмом.")
    if from_form:
        parts.append("Если вы не заполняли анкету, просто проигнорируйте это письмо.")
    return "\n\n".join(parts)
