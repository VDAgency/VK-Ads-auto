"""Ошибка операции с клиентом: машинный код, который каналы переводят в текст."""

from __future__ import annotations


class ClientError(Exception):
    """`code`: `client_not_found`, `client_exists`, `client_archived`,
    `client_not_archived`, `campaign_running`, `same_client`, `invalid_contact`,
    `contact_required`, `name_required`, `invalid_tax_id`, `value_too_long`,
    `confirmation_mismatch`.

    `client_id` — какой клиент мешает (только у `client_exists`).
    """

    def __init__(self, code: str, *, client_id: int | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.client_id = client_id
