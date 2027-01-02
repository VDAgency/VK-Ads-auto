"""Материалы клиента: загрузка, показ, удаление (spec 2027-01-02 §11.2, У16).

Файл пишется на диск по частям, во временную папку. Строка в базе и окончательное имя
появляются только после всех проверок, поэтому оборванная или отклонённая загрузка не
оставляет следов. Файлы лежат рядом с креативами (`CREATIVES_DIR`, том сервера в РФ).
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import shutil
import time
import unicodedata
import uuid
from collections.abc import AsyncIterable, AsyncIterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath

from config.settings import get_settings
from db.clients import lock_client
from db.materials import (
    brief_client_id,
    count_brief_materials,
    get_material,
    is_material_used,
    list_materials,
    lock_material,
    used_bytes,
)
from db.models import Brief, BriefInvite, Client, ClientMaterial
from db.repositories import get_client
from PIL import Image
from sqlalchemy.ext.asyncio import AsyncSession

from services.client_access import can_log_in
from services.clients import display_name
from services.creative_validate import MAX_IMAGE_BYTES, ImageCreative, validate_image
from services.notifier import NotifyButton, notify_operator

logger = logging.getLogger(__name__)

_MB = 1024 * 1024
# Больше VK в рекламу не возьмёт: тяжёлое фото отклоняем сразу, а не при запуске.
MAX_PHOTO_BYTES = MAX_IMAGE_BYTES
MAX_VIDEO_BYTES = 150 * _MB
MAX_CLIENT_BYTES = 1024 * _MB
MAX_BRIEF_FILES = 10
MIN_FREE_BYTES = 3 * 1024 * _MB

UPLOAD_TOKEN_TTL_SECONDS = 3600
_TOKEN_PURPOSE = "upload"

_BUFFER_BYTES = _MB
# Столько ждём очередную часть файла, прежде чем считать загрузку оборванной.
_IDLE_SECONDS = 60
# Временный файл старше этого остался от остановленного сервера.
_STALE_SECONDS = 3600
_NOTICE_WINDOW_SECONDS = 600
_MAX_NAME = 255

_PHOTO = "photo"
_VIDEO = "video"
_CONTENT_TYPES = {
    ".jpg": "image/jpeg",
    ".png": "image/png",
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
}
_LIMITS = {_PHOTO: MAX_PHOTO_BYTES, _VIDEO: MAX_VIDEO_BYTES}
# Разновидности MP4. Списком разрешённых: у HEIC, AVIF и M4A начало файла такое же.
_MP4_BRANDS = (b"iso", b"mp4", b"avc1", b"M4V", b"MSNV", b"dash", b"3g", b"mmp4", b"XAVC")

# Когда оператору последний раз писали о материалах клиента. Ядро работает одним
# процессом; после перезапуска лишнее сообщение не мешает.
_last_notice: dict[tuple[int, int], float] = {}


class MaterialError(Exception):
    """Отказ с кодом для интерфейса. `issues` — понятные человеку причины."""

    def __init__(self, code: str, issues: list[str] | None = None) -> None:
        self.code = code
        self.issues = issues or []
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class MaterialView:
    id: int
    media_type: str
    name: str
    size_bytes: int
    created_at: datetime
    brief_id: int | None
    used: bool


@dataclass(frozen=True, slots=True)
class MaterialList:
    items: list[MaterialView]
    used_bytes: int
    limit_bytes: int


@dataclass(frozen=True, slots=True)
class MaterialFile:
    path: str
    content_type: str
    download_name: str


# --- пропуск для загрузки из анкеты -------------------------------------------


def _token_signature(brief_id: str, expires: str) -> str:
    secret = get_settings().secret_key.get_secret_value()
    message = f"{_TOKEN_PURPOSE}:{brief_id}:{expires}"
    return hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()


def generate_upload_token(brief_id: int, ttl_seconds: int = UPLOAD_TOKEN_TTL_SECONDS) -> str:
    expires = str(int(time.time()) + ttl_seconds)
    return f"{brief_id}.{expires}.{_token_signature(str(brief_id), expires)}"


def verify_upload_token(token: str) -> int | None:
    """Номер анкеты, к которой можно приложить файлы, или `None`."""
    parts = token.split(".")
    if len(parts) != 3:
        return None
    brief_id, expires, signature = parts
    if not hmac.compare_digest(signature.encode(), _token_signature(brief_id, expires).encode()):
        return None
    return int(brief_id) if int(expires) >= time.time() else None


async def upload_token_for(session: AsyncSession, brief: Brief, *, is_new: bool) -> str | None:
    """Пропуск отправителю анкеты: он завёл нового клиента или пришёл по своему приглашению.

    Совпала только почта — отправитель не доказал, что он этот клиент: пропуска нет (У16).
    """
    if brief.client_id is None:
        return None
    client = await get_client(session, brief.account_id, brief.client_id)
    if client is None or not can_log_in(client):
        return None
    if not is_new:
        invite = await session.get(BriefInvite, brief.invite_id) if brief.invite_id else None
        if invite is None or invite.client_id != brief.client_id:
            return None
    return generate_upload_token(brief.id)


# --- загрузка -----------------------------------------------------------------


def _root() -> Path:
    return Path(get_settings().creatives_dir) / "materials"


def _display_name(raw: str) -> str:
    """Имя файла для показа. В пути на диске не участвует."""
    name = raw.replace("\\", "/").rsplit("/", 1)[-1]
    visible = "".join(ch for ch in name if not unicodedata.category(ch).startswith("C"))
    return visible.strip()[:_MAX_NAME] or "Без названия"


def _detect(head: bytes) -> tuple[str, str] | None:
    """Вид и расширение по началу содержимого. Имени и заголовкам запроса не верим."""
    if head.startswith(b"\xff\xd8\xff"):
        return _PHOTO, ".jpg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return _PHOTO, ".png"
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand == b"qt  ":
            return _VIDEO, ".mov"
        if brand.startswith(_MP4_BRANDS):
            return _VIDEO, ".mp4"
    return None


def _ensure_free_space(extra: int = 0) -> None:
    if shutil.disk_usage(_root()).free - extra < MIN_FREE_BYTES:
        logger.error("material upload refused: low disk space")
        raise MaterialError("no_space")


def _prepare_part(declared: int) -> Path:
    incoming = _root() / "incoming"
    incoming.mkdir(parents=True, exist_ok=True)
    for stale in incoming.iterdir():
        try:
            if time.time() - stale.stat().st_mtime > _STALE_SECONDS:
                stale.unlink()
        except OSError:
            continue  # Файл уже убрала параллельная загрузка.
    _ensure_free_space(declared)
    return incoming / uuid.uuid4().hex


async def _chunks(stream: AsyncIterable[bytes]) -> AsyncIterator[bytes]:
    iterator = aiter(stream)
    while True:
        try:
            async with asyncio.timeout(_IDLE_SECONDS):
                chunk = await anext(iterator)
        except StopAsyncIteration:
            return
        except TimeoutError as exc:
            raise MaterialError("upload_interrupted") from exc
        yield chunk


async def _receive(
    stream: AsyncIterable[bytes], part: Path, declared: int | None
) -> tuple[str, str, int]:
    """Записать тело запроса в `part`. Возвращает вид, расширение и размер."""
    kind: tuple[str, str] | None = None
    buffer = bytearray()
    size = 0
    file = await asyncio.to_thread(part.open, "xb")

    def write(data: bytes) -> None:
        _ensure_free_space(len(data))
        file.write(data)

    async def flush() -> None:
        nonlocal kind, size
        kind = kind or _detect(bytes(buffer[:16]))
        if kind is None:
            raise MaterialError("unsupported_type")
        size += len(buffer)
        if size > _LIMITS[kind[0]]:
            raise MaterialError("too_large")
        await asyncio.to_thread(write, bytes(buffer))
        buffer.clear()

    try:
        async for chunk in _chunks(stream):
            buffer += chunk
            if len(buffer) >= _BUFFER_BYTES:
                await flush()
        if buffer:
            await flush()
    finally:
        await asyncio.to_thread(file.close)
    if kind is None:
        raise MaterialError("empty_file")
    if declared is not None and size != declared:
        raise MaterialError("upload_interrupted")
    return *kind, size


def photo_issues(path: str | Path, size_bytes: int) -> list[str]:
    """Проверить фото правилами креатива. Битый файл — `MaterialError`."""
    try:
        with Image.open(path, formats=("JPEG", "PNG")) as image:
            width, height = image.size
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise MaterialError("unsupported_type") from exc
    fmt = Path(path).suffix.lstrip(".") or "jpg"
    return validate_image(ImageCreative(fmt=fmt, width=width, height=height, size_bytes=size_bytes))


async def _admit(
    session: AsyncSession,
    account_id: int,
    client_id: int | None,
    brief_id: int | None,
    size: int,
) -> Client:
    """Можно ли принять ещё `size` байт. Строка клиента остаётся заблокированной.

    Из-за блокировки параллельные загрузки считают место по очереди.
    """
    if brief_id is not None:
        owner_id = await brief_client_id(session, account_id, brief_id)
        if owner_id is None or client_id not in (None, owner_id):
            raise MaterialError("brief_not_found")
        client_id = owner_id
    client = await lock_client(session, account_id, client_id) if client_id is not None else None
    if client is None:
        raise MaterialError("client_not_found")
    if client.archived_at is not None:
        raise MaterialError("client_archived")
    if (
        brief_id is not None
        and await count_brief_materials(session, account_id, brief_id) >= MAX_BRIEF_FILES
    ):
        raise MaterialError("brief_limit")
    if await used_bytes(session, account_id, client.id) + size > MAX_CLIENT_BYTES:
        raise MaterialError("client_quota")
    return client


async def upload_material(
    session: AsyncSession,
    account_id: int,
    stream: AsyncIterable[bytes],
    *,
    name: str,
    client_id: int | None = None,
    brief_id: int | None = None,
    declared_size: int | None = None,
    by_operator: bool = False,
) -> MaterialView:
    """Принять файл. Коммитит сама. Отказ — `MaterialError`.

    Владелец — `client_id`, а без него клиент анкеты `brief_id`. `declared_size` — длина
    тела из заголовка: заведомо лишнее отклоняем, не читая.
    """
    declared = declared_size or 0
    if declared > MAX_VIDEO_BYTES:
        raise MaterialError("too_large")
    try:
        await _admit(session, account_id, client_id, brief_id, declared)
    finally:
        # Загрузка длится минуты: соединение с базой и блокировку на это время отпускаем.
        await session.commit()

    part = await asyncio.to_thread(_prepare_part, declared)
    target: Path | None = None
    try:
        media_type, extension, size = await _receive(stream, part, declared_size)
        if media_type == _PHOTO:
            # Вес материала ограничен выше (У16), поэтому здесь его не проверяем.
            issues = await asyncio.to_thread(photo_issues, part, 0)
            if issues:
                raise MaterialError("invalid_photo", issues)

        client = await _admit(session, account_id, client_id, brief_id, size)
        target = _root() / str(client.id) / f"{uuid.uuid4().hex}{extension}"
        await asyncio.to_thread(_move, part, target)
        row = ClientMaterial(
            account_id=account_id,
            client_id=client.id,
            brief_id=brief_id,
            media_type=media_type,
            file_path=str(target),
            original_name=_display_name(name),
            size_bytes=size,
        )
        session.add(row)
        await session.flush()
        await session.refresh(row)
        view = _view(row, used=False)
        await session.commit()
    except BaseException:
        # Сюда же попадает обрыв соединения.
        await session.rollback()
        if target is not None:
            _remove_file(target)
        raise
    finally:
        _remove_file(part)
    logger.info("material saved: id=%s client=%s bytes=%s", view.id, client.id, size)
    if not by_operator:
        await _notify(client)
    return view


def _move(part: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    part.replace(target)


def _remove_file(path: str | Path) -> None:
    try:
        Path(path).unlink(missing_ok=True)
    except OSError:
        logger.exception("material file was not removed: %s", path)


async def _notify(client: Client) -> None:
    """Одно сообщение на пачку файлов: следующие 10 минут об этом клиенте молчим."""
    now = time.monotonic()
    for key, sent_at in list(_last_notice.items()):
        if now - sent_at >= _NOTICE_WINDOW_SECONDS:
            del _last_notice[key]
    key = (client.account_id, client.id)
    if key in _last_notice:
        return
    _last_notice[key] = now
    await notify_operator(
        f"📎 Клиент «{display_name(client)}» загружает материалы для рекламы. "
        "Они в карточке клиента, раздел «Материалы».",
        [NotifyButton("👤 Открыть клиента", "client", client.id)],
    )


# --- показ и удаление ---------------------------------------------------------


def _view(row: ClientMaterial, *, used: bool) -> MaterialView:
    return MaterialView(
        id=row.id,
        media_type=row.media_type,
        name=row.original_name,
        size_bytes=row.size_bytes,
        created_at=row.created_at,
        brief_id=row.brief_id,
        used=used,
    )


async def get_materials(session: AsyncSession, account_id: int, client_id: int) -> MaterialList:
    if await get_client(session, account_id, client_id) is None:
        raise MaterialError("client_not_found")
    rows = await list_materials(session, account_id, client_id)
    return MaterialList(
        items=[_view(row, used=used) for row, used in rows],
        used_bytes=sum(row.size_bytes for row, _ in rows),
        limit_bytes=MAX_CLIENT_BYTES,
    )


async def get_material_file(
    session: AsyncSession, account_id: int, client_id: int, material_id: int
) -> MaterialFile:
    """Файл материала этого клиента. Чужой номер и пропавший файл — `material_not_found`."""
    row = await get_material(session, account_id, client_id, material_id)
    if row is None or not await asyncio.to_thread(Path(row.file_path).is_file):
        raise MaterialError("material_not_found")
    extension = Path(row.file_path).suffix
    return MaterialFile(
        path=row.file_path,
        content_type=_CONTENT_TYPES[extension],
        # Расширение от настоящего типа: имя клиента может быть любым.
        download_name=f"{PurePosixPath(row.original_name).stem}{extension}",
    )


async def delete_material(
    session: AsyncSession, account_id: int, client_id: int, material_id: int
) -> None:
    """Удалить материал, пока он не использован в рекламе. Коммитит сама."""
    row = await lock_material(session, account_id, client_id, material_id, for_use=False)
    if row is None:
        raise MaterialError("material_not_found")
    if await is_material_used(session, material_id):
        raise MaterialError("material_used")
    path = row.file_path
    await session.delete(row)
    await session.commit()
    await asyncio.to_thread(_remove_file, path)


async def take_for_creative(
    session: AsyncSession, account_id: int, client_id: int | None, material_id: int
) -> ClientMaterial:
    """Материал для креатива анкеты этого клиента. До конца транзакции его не удалить."""
    row = (
        await lock_material(session, account_id, client_id, material_id, for_use=True)
        if client_id is not None
        else None
    )
    if row is None or not await asyncio.to_thread(Path(row.file_path).is_file):
        raise MaterialError("material_not_found")
    return row
