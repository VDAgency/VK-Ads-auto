"""Ролики-отзывы публичного сайта: список из `reviews.json` в `SITE_MEDIA_DIR`.

Папка лежит на сервере вне git и образа, поэтому ролик добавляется без пересборки.
Сами файлы отдаёт Caddy по `/site-media/*` (infra/SITE_MEDIA.md), ядро их не читает.
Ошибка в описании одного ролика не должна прятать остальные.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

MEDIA_URL_PREFIX = "/site-media/"

# Те же имена пропускает Caddy. Без `/`, `\` и точки в начале выйти из папки нельзя.
_SAFE_NAME = r"[A-Za-z0-9_-][A-Za-z0-9._-]*"
_VIDEO_RE = re.compile(rf"{_SAFE_NAME}\.(?:mp4|webm)")
_POSTER_RE = re.compile(rf"{_SAFE_NAME}\.(?:jpg|jpeg|png|webp)")
_MAX_TITLE = 200


@dataclass(frozen=True)
class SiteReview:
    title: str
    video_url: str
    poster_url: str | None


def _media_url(base: Path, name: object, pattern: re.Pattern[str]) -> str | None:
    """Адрес файла или None: имя небезопасно, формат не тот, файла нет."""
    if not isinstance(name, str) or not pattern.fullmatch(name):
        return None
    return f"{MEDIA_URL_PREFIX}{name}" if (base / name).is_file() else None


def list_site_reviews(media_dir: str) -> list[SiteReview]:
    """Ролики в порядке `order`. Нет папки, файла или он испорчен: пустой список."""
    base = Path(media_dir)
    try:
        # utf-8-sig: Блокнот Windows сохраняет UTF-8 с BOM.
        raw = json.loads((base / "reviews.json").read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError, RecursionError):
        logger.warning("reviews.json is unreadable, site reviews are hidden")
        return []
    if not isinstance(raw, list):
        logger.warning("reviews.json must contain a list, site reviews are hidden")
        return []

    found: list[tuple[float, SiteReview]] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        title = item.get("title")
        video_url = _media_url(base, item.get("file"), _VIDEO_RE)
        if video_url is None or not isinstance(title, str) or not title.strip():
            logger.warning("site review #%d is skipped: check file name and title", index + 1)
            continue
        order = item.get("order")
        found.append(
            (
                order if isinstance(order, int | float) else float("inf"),
                SiteReview(
                    title=title.strip()[:_MAX_TITLE],
                    video_url=video_url,
                    poster_url=_media_url(base, item.get("poster"), _POSTER_RE),
                ),
            )
        )
    return [review for _, review in sorted(found, key=lambda pair: pair[0])]
