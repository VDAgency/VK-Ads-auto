"""Поля анкеты в панели управления: тот же порядок, что в ядре.

Панель отправляет правку по номеру поля. Разошёлся порядок — правка уйдёт в чужое поле.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from services.brief_fields import fields_for
from services.brief_parser import BriefValidationError, BriefVariant, parse_brief

_FORMS = Path(__file__).resolve().parent.parent / "web" / "lib" / "adminForms.ts"


def _panel_fields(variant: str) -> list[tuple[str, bool]]:
    """Ключи и обязательность полей варианта из исходника панели."""
    source = _FORMS.read_text(encoding="utf-8")
    shared = dict(re.findall(r"const (\w+): FormField = (\{.*?\});", source, re.S))
    block = re.search(rf"\n  {variant}: \[\n(.*?)\n  \],", source, re.S)
    assert block, f"в adminForms.ts нет варианта {variant}"
    entries = re.findall(r"\{.*?\}|\b[A-Z][A-Z_]+\b(?=,)", block.group(1), re.S)
    result = []
    for entry in entries:
        body = entry if entry.startswith("{") else shared.get(entry)
        if body is None or "key:" not in body:
            continue
        key = re.search(r'key: "(\w+)"', body)
        assert key
        result.append((key.group(1), "required: true" in body))
    return result


@pytest.mark.parametrize("variant", ["individual", "community"])
def test_panel_fields_follow_core_order(variant: str) -> None:
    assert [key for key, _ in _panel_fields(variant)] == [f.key for f in fields_for(variant)]


@pytest.mark.parametrize("variant", ["individual", "community"])
def test_panel_marks_core_required_fields(variant: str) -> None:
    with pytest.raises(BriefValidationError) as exc:
        parse_brief({}, BriefVariant(variant))
    marked = {key for key, required in _panel_fields(variant) if required}
    assert set(exc.value.missing) <= marked
