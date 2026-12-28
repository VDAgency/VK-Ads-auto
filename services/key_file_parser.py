"""Разбор файла или сообщения с ключами кабинета VK Рекламы (spec 2026-12-22 §9).

Точный вид файла kotbot неизвестен, поэтому разбор терпимый: подписи и значения
могут стоять в одной строке, в соседних абзацах или в таблице. Верность ключей
здесь не проверяется — это делает живой запрос к VK (`services/key_requests.py`).

Файл приходит извне и считается недоверенным: размер, распаковка и XML ограничены.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from dataclasses import dataclass, field
from typing import Any
from xml.etree import ElementTree

MAX_FILE_BYTES = 2 * 1024 * 1024
_MAX_XML_BYTES = 5 * 1024 * 1024
_TEXT_EXTENSIONS = ("", "txt", "json", "csv")
_DOCX_BODY = "word/document.xml"
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


class UnsupportedKeyFile(Exception):
    """Файл нельзя прочитать: не тот формат, повреждён или слишком большой."""


@dataclass(frozen=True, slots=True)
class Credentials:
    """Найденный доступ: пара ключей и/или готовый токен. В repr секретов нет."""

    client_id: str = field(default="", repr=False)
    client_secret: str = field(default="", repr=False)
    access_token: str = field(default="", repr=False)
    refresh_token: str = field(default="", repr=False)

    @property
    def has_pair(self) -> bool:
        return bool(self.client_id and self.client_secret)

    @property
    def usable(self) -> bool:
        return self.has_pair or bool(self.access_token)


_LABELS = {
    "access_token": r"access[\s_-]*token",
    "refresh_token": r"refresh[\s_-]*token",
    "client_secret": r"client[\s_-]*secret|секретн\w+\s+ключ\w*|secret[\s_-]*key|secret|секрет",
    "client_id": r"client[\s_-]*id|app(?:lication)?[\s_-]*id|id\s+приложения",
}
# Границы — «не буква и не цифра»: `client_id_123` подписью не считается.
_SCAN = re.compile(
    "|".join(
        rf"(?P<{name}>(?<![A-Za-zА-Яа-я0-9_])(?:{pattern})(?![A-Za-zА-Яа-я0-9_]))"
        for name, pattern in _LABELS.items()
    )
    + r"|(?P<value>(?<![\w@.-])[A-Za-z0-9][A-Za-z0-9_.\-]{7,1023}(?![\w@]))",
    re.IGNORECASE,
)
_URL = re.compile(r"https?://\S+", re.IGNORECASE)
_SECRET_LIKE = re.compile(r"(?<![\w@])[A-Za-z0-9_.\-]{16,}(?![\w@])")
_LONG_ENOUGH = 16
# Ключ уходит в заголовок запроса: пробелы, переводы строк и кириллица там недопустимы.
_KEY_VALUE = re.compile(r"[\x21-\x7e]{1,1024}")


def _looks_like_key(value: str) -> bool:
    """Отсеять обычные слова: в ключе есть цифра, смешанный регистр или большая длина."""
    if any(char.isdigit() for char in value):
        return True
    mixed = any(c.isupper() for c in value[1:]) and any(c.islower() for c in value)
    return mixed or len(value) >= _LONG_ENOUGH


def _scan(text: str) -> list[Credentials]:
    """Соотнести подписи со значениями по порядку: первое значение — первой подписи.

    Так одинаково читаются «client_id: XXX» и таблица, где сначала идёт строка
    заголовков, а под ней строка значений. Новая подпись после значения отменяет
    подписи, оставшиеся без пары: они были словами фразы, а не заголовками.
    """
    found: list[dict[str, str]] = [{}]
    pending: list[str] = []
    labelled = after_value = False
    loose: list[str] = []
    for match in _SCAN.finditer(_URL.sub(" ", text)):
        kind = match.lastgroup or ""
        if kind != "value":
            labelled = True
            if after_value:
                pending.clear()
                after_value = False
            if kind not in pending:
                pending.append(kind)
            continue
        value = match.group().rstrip(".-")
        if not _looks_like_key(value):
            continue
        if not pending:
            loose.append(value)
            continue
        name = pending.pop(0)
        if name in found[-1]:
            found.append({})
        found[-1][name] = value
        after_value = True

    result = [item for item in (Credentials(**fields) for fields in found) if item.usable]
    if result or labelled:
        return result
    # Подписей нет вовсе, но ровно два длинных значения: короткое — id, длинное — секрет.
    keys = sorted((v for v in loose if len(v) >= _LONG_ENOUGH), key=len)
    if len(keys) == 2 and len(keys[0]) < len(keys[1]):
        return [Credentials(client_id=keys[0], client_secret=keys[1])]
    return []


def _from_json(node: Any) -> list[Credentials]:
    """Собрать доступы из JSON любой вложенности."""
    if isinstance(node, list):
        return [item for child in node for item in _from_json(child)]
    if not isinstance(node, dict):
        return []
    fields = {
        name: value
        for name in _LABELS
        if isinstance(node.get(name), str | int)
        and not isinstance(node.get(name), bool)
        and _KEY_VALUE.fullmatch(value := str(node[name]).strip())
    }
    own = Credentials(**fields)
    nested = [item for child in node.values() for item in _from_json(child)]
    return ([own] if own.usable else []) + nested


def parse_credentials_text(text: str) -> list[Credentials]:
    """Найти доступы в тексте. Пустой список — ключей в нём нет."""
    try:
        parsed = json.loads(text)
    except (ValueError, RecursionError):
        return _scan(text)
    return _from_json(parsed) if isinstance(parsed, dict | list) else _scan(text)


def _docx_text(data: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive, archive.open(_DOCX_BODY) as body:
            # Читаем с пределом сами: размер из заголовка архива можно подделать.
            raw = body.read(_MAX_XML_BYTES + 1)
        if len(raw) > _MAX_XML_BYTES:
            raise UnsupportedKeyFile("document is too large")
        # Без DTD нет ни внешних сущностей, ни их размножения. Строгий UTF-8 —
        # чтобы DOCTYPE нельзя было спрятать в другой кодировке.
        if "<!doctype" in raw.decode("utf-8").lower():
            raise UnsupportedKeyFile("document has a DTD")
        root = ElementTree.fromstring(raw)
    except UnsupportedKeyFile:
        raise
    except Exception as exc:  # noqa: BLE001 — битый архив даёт десяток разных исключений
        raise UnsupportedKeyFile("broken docx") from exc

    lines: list[str] = []
    for paragraph in root.iter(f"{_W}p"):
        parts: list[str] = []
        for node in paragraph.iter():
            if node.tag == f"{_W}t":
                parts.append(node.text or "")
            elif node.tag in (f"{_W}tab", f"{_W}br", f"{_W}cr"):
                parts.append(" ")
        lines.append("".join(parts))
    return "\n".join(lines)


_UTF16_BOMS = (b"\xff\xfe", b"\xfe\xff")


def _plain_text(data: bytes) -> str:
    encodings = ["utf-16"] if data.startswith(_UTF16_BOMS) else ["utf-8-sig", "cp1251"]
    for encoding in encodings:
        try:
            text = data.decode(encoding)
        except UnicodeDecodeError:
            continue
        if "\x00" not in text:
            return text
    raise UnsupportedKeyFile("not a text file")


def parse_credentials(data: bytes, filename: str) -> list[Credentials]:
    """Прочитать файл и найти в нём доступы.

    Формат `.docx` узнаём по содержимому, а не по имени. Старый `.doc`, PDF и
    картинки — `UnsupportedKeyFile`.
    """
    if len(data) > MAX_FILE_BYTES:
        raise UnsupportedKeyFile("file is too large")
    if data.startswith(b"PK\x03\x04"):
        return parse_credentials_text(_docx_text(data))
    extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if extension not in _TEXT_EXTENSIONS:
        raise UnsupportedKeyFile("unsupported format")
    return parse_credentials_text(_plain_text(data))


def redact_secrets(text: str) -> str:
    """Скрыть всё похожее на ключ, чтобы текст можно было показать в уведомлении."""
    return _SECRET_LIKE.sub("•••", text)
