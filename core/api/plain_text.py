"""Строка из запроса без управляющих символов."""

from __future__ import annotations

from typing import Annotated

from pydantic import AfterValidator


def _reject_control(value: str) -> str:
    # NUL PostgreSQL не хранит: запрос с ним падал бы с 500.
    if any(ord(char) < 32 or ord(char) == 127 for char in value.strip()):
        raise ValueError("control_characters")
    return value


PlainText = Annotated[str, AfterValidator(_reject_control)]
