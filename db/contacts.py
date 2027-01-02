"""Единый вид контактов в базе."""

from __future__ import annotations


def normalize_email(email: str) -> str:
    """Вид, в котором почта хранится и сравнивается."""
    return email.strip().lower()
