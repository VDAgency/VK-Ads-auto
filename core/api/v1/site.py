"""Публичное API сайта. Открыто наружу поимённо в `infra/Caddyfile`."""

from __future__ import annotations

from config.settings import get_settings
from fastapi import APIRouter
from pydantic import BaseModel
from services.site_reviews import list_site_reviews

router = APIRouter(prefix="/site", tags=["site"])


class SiteReviewOut(BaseModel):
    title: str
    video_url: str
    poster_url: str | None


@router.get("/reviews")
def site_reviews() -> list[SiteReviewOut]:
    """Ролики-отзывы. Пустой список: раздел на сайте скрыт."""
    return [
        SiteReviewOut(title=r.title, video_url=r.video_url, poster_url=r.poster_url)
        for r in list_site_reviews(get_settings().site_media_dir)
    ]
