"""Разбор файла с ключами: разные раскладки и недоверенное содержимое."""

from __future__ import annotations

import io
import json
import zipfile

import pytest
from services.key_file_parser import (
    MAX_FILE_BYTES,
    Credentials,
    UnsupportedKeyFile,
    parse_credentials,
    parse_credentials_text,
    redact_secrets,
)

ID = "aB3dE5fG7hJ9kL1m"
SECRET = "S3cretFake" * 6
_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _docx(*paragraphs: str, prolog: str = "") -> bytes:
    body = "".join(f"<w:p>{p}</w:p>" for p in paragraphs)
    xml = f'{prolog}<w:document xmlns:w="{_NS}"><w:body>{body}</w:body></w:document>'
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", xml)
    return buffer.getvalue()


def _run(text: str) -> str:
    return f"<w:r><w:t>{text}</w:t></w:r>"


@pytest.mark.parametrize(
    "text",
    [
        f"client_id: {ID}\nclient_secret: {SECRET}",
        f"Client ID = {ID}; Client Secret = {SECRET}",
        f"client_id\n{ID}\nclient_secret\n{SECRET}",
        f"client_id client_secret\n{ID} {SECRET}",
        f"Кабинет a1b2c3d4e5@agency_client\nclient id — {ID}\nСекретный ключ: {SECRET}.",
        f"Инструкция https://ads.vk.com/doc/api12345678 client_id: {ID} secret: {SECRET}",
        f"{ID}\n{SECRET}",
        f"client_id и client_secret к 12345678901:\nclient_id: {ID}\nclient_secret: {SECRET}",
        f"client_id и client_secret:\nclient_id: {ID}\nclient_secret: {SECRET}",
    ],
)
def test_pair_found_in_any_layout(text: str) -> None:
    assert parse_credentials_text(text) == [Credentials(client_id=ID, client_secret=SECRET)]


def test_several_pairs_are_kept_apart() -> None:
    other_id, other_secret = "zz9yy8xx7ww6vv5u", "Other1Secret" * 5
    text = (
        f"client_id: {ID} client_secret: {SECRET}\n"
        f"client_id: {other_id} client_secret: {other_secret}"
    )
    assert [c.client_id for c in parse_credentials_text(text)] == [ID, other_id]


def test_docx_with_key_split_between_runs() -> None:
    """Word дробит строку на куски — ключ обязан собраться обратно."""
    data = _docx(
        _run("client_id: ") + _run(ID[:5]) + _run(ID[5:]), _run(f"client_secret: {SECRET}")
    )
    assert parse_credentials(data, "ключи.docx")[0].client_id == ID


def test_json_with_ready_token() -> None:
    payload = {
        "access_token": "tok" * 40,
        "refresh_token": "ref" * 40,
        "expires_in": None,
        "scope": ["read_ads", "create_ads_long_scope_1"],
    }
    found = parse_credentials(json.dumps(payload).encode(), "api-token.json")
    assert len(found) == 1
    assert found[0].access_token == "tok" * 40
    assert not found[0].has_pair


@pytest.mark.parametrize(
    "token",
    ["ключ-доступа-1", "abc\ndefghijk1", "abc defghijk1", "a" * 5000],
    ids=["cyrillic", "newline", "space", "too-long"],
)
def test_json_value_that_cannot_be_a_key_is_ignored(token: str) -> None:
    """Такое значение не уместить в заголовок запроса — это «ключей нет», а не сбой VK."""
    assert parse_credentials_text(json.dumps({"access_token": token})) == []


@pytest.mark.parametrize(
    "text", ["Здравствуйте! Какой именно кабинет?", "client_id пришлём завтра", "", "[]", "123"]
)
def test_no_keys(text: str) -> None:
    assert parse_credentials_text(text) == []


@pytest.mark.parametrize(
    ("data", "name"),
    [
        (b"\xd0\xcf\x11\xe0" + b"\x00" * 50, "keys.doc"),
        (b"%PDF-1.7", "keys.pdf"),
        (b"PK\x03\x04broken", "keys.docx"),
        (b"\x00\x01\x02" * 20, "keys.txt"),
        (b"a" * (MAX_FILE_BYTES + 1), "keys.txt"),
        (_docx(prolog='<!DOCTYPE x [<!ENTITY a "b">]>'), "keys.docx"),
        (_docx(_run("a" * (6 * 1024 * 1024))), "bomb.docx"),
    ],
    ids=["doc", "pdf", "broken", "binary", "huge", "dtd", "bomb"],
)
def test_unreadable_file_is_refused(data: bytes, name: str) -> None:
    with pytest.raises(UnsupportedKeyFile):
        parse_credentials(data, name)


def test_secrets_do_not_leak_to_repr_or_notice() -> None:
    assert SECRET not in repr(Credentials(client_id=ID, client_secret=SECRET))
    redacted = redact_secrets(f"вот ключ {SECRET}, номер 12345678")
    assert SECRET not in redacted
    assert "12345678" in redacted
