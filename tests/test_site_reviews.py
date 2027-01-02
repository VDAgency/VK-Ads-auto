"""Ролики-отзывы сайта: `GET /api/v1/site/reviews` и раздача файлов через Caddy."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]
from config.settings import get_settings
from core.app import create_app
from fastapi.testclient import TestClient

_ROOT = Path(__file__).resolve().parent.parent


def _get(media: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(get_settings(), "site_media_dir", str(media))
    response = TestClient(create_app()).get("/api/v1/site/reviews")
    assert response.status_code == 200
    return response.json()


def _write(media: Path, items: object, *files: str) -> None:
    (media / "reviews.json").write_text(json.dumps(items), encoding="utf-8")
    for name in files:
        (media / name).write_bytes(b"x")


def test_reviews_are_listed_in_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write(
        tmp_path,
        [
            {"file": "last.mp4", "title": "Без порядка"},
            {"file": "b.webm", "title": "Второй", "order": 2},
            {"file": "a.mp4", "title": " Первый ", "poster": "a.jpg", "order": 1},
        ],
        "last.mp4",
        "a.mp4",
        "a.jpg",
        "b.webm",
    )
    assert _get(tmp_path, monkeypatch) == [
        {
            "title": "Первый",
            "video_url": "/site-media/a.mp4",
            "poster_url": "/site-media/a.jpg",
        },
        {"title": "Второй", "video_url": "/site-media/b.webm", "poster_url": None},
        {"title": "Без порядка", "video_url": "/site-media/last.mp4", "poster_url": None},
    ]


def test_new_review_appears_without_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _get(tmp_path, monkeypatch) == []
    _write(tmp_path, [{"file": "a.mp4", "title": "Отзыв"}], "a.mp4")
    assert [item["title"] for item in _get(tmp_path, monkeypatch)] == ["Отзыв"]


def test_bad_items_do_not_hide_good_ones(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    media = tmp_path / "media"
    media.mkdir()
    (tmp_path / "outside.mp4").write_bytes(b"x")
    _write(
        media,
        [
            {"file": "../outside.mp4", "title": "Выход из папки"},
            {"file": "..\\outside.mp4", "title": "Выход из папки"},
            {"file": str(tmp_path / "outside.mp4"), "title": "Полный путь"},
            {"file": "missing.mp4", "title": "Файла нет"},
            {"file": "reviews.json", "title": "Не видео"},
            {"file": ".hidden.mp4", "title": "Скрытый"},
            {"file": 5, "title": "Не строка"},
            {"file": "good.mp4"},
            {"file": "good.mp4", "title": "  "},
            "строка",
            {"file": "good.mp4", "title": "Хороший", "poster": "../x.jpg", "order": "первый"},
        ],
        "good.mp4",
        ".hidden.mp4",
    )
    assert _get(media, monkeypatch) == [
        {"title": "Хороший", "video_url": "/site-media/good.mp4", "poster_url": None}
    ]


@pytest.mark.parametrize("content", ["", "{", "{}", "null", '"text"'])
def test_broken_list_hides_section(
    content: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "reviews.json").write_text(content, encoding="utf-8")
    assert _get(tmp_path, monkeypatch) == []


def test_list_saved_by_windows_notepad(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write(tmp_path, [], "a.mp4")
    (tmp_path / "reviews.json").write_text('[{"file":"a.mp4","title":"О"}]', encoding="utf-8-sig")
    assert len(_get(tmp_path, monkeypatch)) == 1


def test_missing_folder_is_empty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _get(tmp_path / "nope", monkeypatch) == []


def _caddyfile() -> str:
    return (_ROOT / "infra" / "Caddyfile").read_text(encoding="utf-8")


def test_caddy_serves_only_media_files() -> None:
    """reviews.json и всё, что не видео и не обложка, наружу не отдаём."""
    block = _caddyfile().split("handle_path /site-media/* {", 1)[1]
    pattern = re.search(r"path_regexp (\S+)", block)
    assert pattern
    allowed = re.compile(pattern.group(1))
    for name in ("/a.mp4", "/review-1.webm", "/a_b.2.jpg", "/a.jpeg", "/a.png", "/a.webp"):
        assert allowed.search(name), name
    for name in ("/", "/reviews.json", "/.env", "/.a.mp4", "/x/a.mp4", "/a.mp4.html", "/a.svg"):
        assert not allowed.search(name), name
    # Без `file` отсутствующий ролик отдавался бы как 404 с max-age: браузер помнил бы его час.
    matcher = block.split("@site_media {", 1)[1].split("}", 1)[0]
    assert "file" in matcher.split()
    assert "file_server" in block
    assert "file_server browse" not in block
    assert "media-src 'self'" in _caddyfile()


def test_media_folder_is_mounted_read_only_for_api_and_caddy() -> None:
    compose = yaml.safe_load((_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    api, caddy = compose["services"]["api"], compose["services"]["caddy"]
    source = "${SITE_MEDIA_DIR:-./site-media}"
    assert f"{source}:/data/site-media:ro" in api["volumes"]
    assert f"{source}:/srv/site-media:ro" in caddy["volumes"]
    # В .env лежит путь на сервере: без явного значения ядро искало бы его у себя.
    assert api["environment"]["SITE_MEDIA_DIR"] == "/data/site-media"
