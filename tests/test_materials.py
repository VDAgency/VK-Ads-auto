"""Материалы клиента: загрузка, доступ, удаление, выбор в креатив (spec 2027-01-02, У16)."""

from __future__ import annotations

import asyncio
import io
import struct
import zlib
from collections import namedtuple
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import services.creative_intake as creative_intake
import services.materials as materials
from config.settings import get_settings
from core.app import create_app
from db.models import Brief, BriefInvite, Campaign, Client, ClientMaterial, Creative, Operator
from db.session import get_session
from httpx import AsyncClient, Response
from PIL import Image
from services.clients import archive_client, delete_client, merge_clients
from services.launch_service import LaunchOutcome
from services.materials import MaterialError, generate_upload_token, upload_material
from services.session_token import generate_session
from sqlalchemy import func, select

from tests._clients_db import Maker, database, with_api

MP4 = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2" + bytes(range(256)) * 20
BRIEF = {
    "full_name": "Анна",
    "object_url": "https://vk.com/id1",
    "email": "new@example.com",
    "phone": "+70000000001",
    "audience_description": "соседи",
    "geo": "Самара",
    "budget": "30000",
    "term": "1 месяц",
    "target_type": "личная страница",
    "tax_id": "500100732259",
}


def _photo(side: int = 800, fmt: str = "JPEG") -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (side, side), (10, 20, 30)).save(out, format=fmt)
    return out.getvalue()


@pytest.fixture(autouse=True)
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setattr(get_settings(), "creatives_dir", str(tmp_path))
    # Диск машины, на которой идут тесты, может быть почти полон.
    _free(monkeypatch, 100 * 1024**3)
    materials._last_notice.clear()
    yield tmp_path
    materials._last_notice.clear()


@pytest.fixture(autouse=True)
def notices(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    sent: list[str] = []

    async def notify(text: str, buttons: object = ()) -> None:
        sent.append(text)

    monkeypatch.setattr(materials, "notify_operator", notify)
    return sent


def _free(monkeypatch: pytest.MonkeyPatch, free: int) -> None:
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr("services.materials.shutil.disk_usage", lambda _path: usage(free, 0, free))


def _files(root: Path) -> list[Path]:
    return [path for path in root.rglob("*") if path.is_file()]


async def _seed(maker: Maker) -> None:
    async with maker() as session:
        session.add_all(
            [
                Client(id=1, account_id=1, full_name="Анна", email="a@example.com"),
                Client(id=2, account_id=1, full_name="Борис", email="b@example.com"),
                Client(id=3, account_id=2, full_name="Чужой тенант"),
            ]
        )
        await session.flush()
        session.add_all(
            [
                Brief(id=1, account_id=1, client_id=1, variant="individual", payload=BRIEF),
                Brief(id=2, account_id=1, client_id=2, variant="individual", payload=BRIEF),
            ]
        )
        await session.commit()


def _login(http: AsyncClient, client_id: int) -> None:
    secret = get_settings().secret_key.get_secret_value()
    http.cookies.set("cabinet_session", generate_session(client_id, secret))


async def _rows(maker: Maker) -> int:
    async with maker() as session:
        return (
            await session.execute(select(func.count()).select_from(ClientMaterial))
        ).scalar_one()


async def _post(http: AsyncClient, body: bytes, url: str = "/api/v1/cabinet/materials") -> Response:
    return await http.post(url, params={"name": "фото.jpg"}, content=body)


def test_client_uploads_lists_opens_and_deletes_own_file(root: Path, notices: list[str]) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _seed(maker)
        _login(http, 1)
        body = _photo()
        created = await http.post(
            "/api/v1/cabinet/materials",
            params={"name": "C:\\docs\\..\\мой\u202e кот.exe", "brief_id": 1},
            content=body,
        )
        assert created.status_code == 201, created.text
        item = created.json()
        assert item.pop("created_at")
        assert item == {
            "id": 1,
            "media_type": "photo",
            "name": "мой кот.exe",
            "size_bytes": len(body),
            "brief_id": 1,
            "used": False,
        }
        # Имя на диске создал сервер.
        (stored,) = _files(root)
        assert stored.parent == root / "materials" / "1"
        assert stored.suffix == ".jpg" and "кот" not in stored.name

        listed = (await http.get("/api/v1/cabinet/materials")).json()
        assert [row["id"] for row in listed["items"]] == [1]
        assert listed["used_bytes"] == len(body)
        assert listed["limit_bytes"] == 1024**3

        file = await http.get("/api/v1/cabinet/materials/1/file")
        assert file.content == body
        assert file.headers["content-type"] == "image/jpeg"
        assert file.headers["x-content-type-options"] == "nosniff"
        assert file.headers["cache-control"] == "private, no-cache"
        # Повтор сверяется с сервером: файл не едет заново, а после выхода не открывается.
        known = {"If-None-Match": f'"other", W/{file.headers["etag"]}'}
        same = await http.get("/api/v1/cabinet/materials/1/file", headers=known)
        assert (same.status_code, same.content) == (304, b"")
        assert same.headers["cache-control"] == "private, no-cache"
        assert same.headers["etag"] == file.headers["etag"]
        http.cookies.clear()
        gone = await http.get("/api/v1/cabinet/materials/1/file", headers=known)
        assert gone.status_code == 401
        _login(http, 1)
        assert ".exe" not in file.headers["content-disposition"]

        assert (await http.delete("/api/v1/cabinet/materials/1")).json() == {"ok": True}
        assert _files(root) == []
        assert (await http.delete("/api/v1/cabinet/materials/1")).status_code == 404

    asyncio.run(with_api(scenario))
    assert len(notices) == 1 and "Анна" in notices[0]


def test_video_supports_range_and_is_not_gzipped() -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _seed(maker)
        _login(http, 1)
        assert (await _post(http, MP4)).json()["media_type"] == "video"
        part = await http.get(
            "/api/v1/cabinet/materials/1/file",
            headers={"Range": "bytes=100-2099", "Accept-Encoding": "gzip"},
        )
        assert part.status_code == 206
        assert part.headers["content-range"] == f"bytes 100-2099/{len(MP4)}"
        assert part.headers["content-length"] == "2000"
        assert part.headers.get("content-encoding") == "identity"
        assert part.content == MP4[100:2100]

    asyncio.run(with_api(scenario))


def test_foreign_material_is_not_found() -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _seed(maker)
        _login(http, 1)
        assert (await _post(http, _photo())).status_code == 201
        _login(http, 2)
        assert (await http.get("/api/v1/cabinet/materials")).json()["items"] == []
        assert (await http.get("/api/v1/cabinet/materials/1/file")).status_code == 404
        assert (await http.delete("/api/v1/cabinet/materials/1")).status_code == 404
        foreign = await http.post(
            "/api/v1/cabinet/materials", params={"brief_id": 1}, content=_photo()
        )
        assert (foreign.status_code, foreign.json()["detail"]) == (404, "brief_not_found")
        # Оператор: материал существует, но у другого клиента; клиент чужого тенанта.
        assert (await http.get("/api/v1/clients/2/materials/1/file")).status_code == 404
        assert (await http.get("/api/v1/clients/1/materials/1/file")).status_code == 200
        assert (await http.get("/api/v1/clients/3/materials")).status_code == 404
        assert (await _post(http, _photo(), "/api/v1/clients/3/materials")).status_code == 404

    asyncio.run(with_api(scenario))


def test_routes_need_a_session() -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _seed(maker)
        for prefix in ("/api/v1/cabinet/materials", "/api/v1/admin/clients/1/materials"):
            assert (await http.get(prefix)).status_code == 401
            assert (await http.get(f"{prefix}/1/file")).status_code == 401
            assert (await http.delete(f"{prefix}/1")).status_code == 401
            assert (await _post(http, _photo(), prefix)).status_code == 401
        for path in ("/api/v1/cabinet/progress", "/api/v1/cabinet/briefs"):
            assert (await http.get(path)).status_code == 401

    asyncio.run(with_api(scenario))


def test_admin_uploads_without_notice(notices: list[str]) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _seed(maker)
        url = "/api/v1/admin/clients/1/materials"
        assert (await _post(http, _photo(fmt="PNG"), url)).status_code == 201
        assert (await http.get(f"{url}/1/file")).headers["content-type"] == "image/png"
        assert (await http.delete(f"{url}/1")).status_code == 200

    asyncio.run(with_api(scenario, admin=True))
    assert notices == []


@pytest.mark.parametrize(
    ("body", "status", "detail"),
    [
        (b"", 422, "empty_file"),
        (b"<html><script>alert(1)</script></html>", 415, "unsupported_type"),
        (b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic", 415, "unsupported_type"),
        (b"\x00\x00\x00\x18ftypM4A \x00\x00\x00\x00M4A mp42", 415, "unsupported_type"),
        (b"\xff\xd8\xff" + b"garbage" * 10, 415, "unsupported_type"),
    ],
)
def test_bad_content_leaves_nothing(root: Path, body: bytes, status: int, detail: str) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _seed(maker)
        _login(http, 1)
        response = await _post(http, body)
        assert (response.status_code, response.json()["detail"]) == (status, detail)
        assert await _rows(maker) == 0

    asyncio.run(with_api(scenario))
    assert _files(root) == []


def test_small_photo_is_refused_with_reason(root: Path) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _seed(maker)
        _login(http, 1)
        response = await _post(http, _photo(300))
        assert response.status_code == 422
        detail = response.json()["detail"]
        assert detail["code"] == "invalid_photo" and "600" in detail["issues"][0]

    asyncio.run(with_api(scenario))
    assert _files(root) == []


def _png(side: int) -> bytes:
    """PNG, у которого огромный размер записан только в заголовке."""
    ihdr = b"IHDR" + struct.pack(">IIBBBBB", side, side, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", 13)
        + ihdr
        + struct.pack(">I", zlib.crc32(ihdr))
        + _photo(fmt="PNG")[33:]
    )


@pytest.mark.parametrize("side", [6400, 30000])
def test_huge_picture_is_refused_before_decoding(
    root: Path, monkeypatch: pytest.MonkeyPatch, side: int
) -> None:
    def decoded(*_: object, **__: object) -> None:
        raise AssertionError("picture was decoded")

    monkeypatch.setattr("PIL.ImageFile.ImageFile.load", decoded)

    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _seed(maker)
        _login(http, 1)
        response = await _post(http, _png(side))
        assert response.status_code == 422, response.text
        detail = response.json()["detail"]
        assert detail["code"] == "invalid_photo" and "40 мегапикселей" in detail["issues"][0]

    asyncio.run(with_api(scenario))
    assert _files(root) == []


@pytest.mark.parametrize("fmt", ["JPEG", "PNG"])
def test_truncated_picture_is_refused(root: Path, fmt: str) -> None:
    body = _photo(fmt=fmt)

    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _seed(maker)
        _login(http, 1)
        response = await _post(http, body[: len(body) // 2])
        assert (response.status_code, response.json()["detail"]) == (415, "unsupported_type")

    asyncio.run(with_api(scenario))
    assert _files(root) == []


def test_whole_upload_has_a_deadline(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Файл по байту: пауз нет, но и конца нет."""
    monkeypatch.setattr(materials, "_UPLOAD_SECONDS", 0.3)

    async def scenario() -> None:
        async with database() as maker:
            await _seed(maker)

            async def drip() -> AsyncIterator[bytes]:
                yield MP4
                for _ in range(300):
                    await asyncio.sleep(0.01)
                    yield b"x"

            async with maker() as session:
                with pytest.raises(MaterialError, match="upload_interrupted"):
                    await upload_material(session, 1, drip(), name="", client_id=1)
            assert await _rows(maker) == 0

    asyncio.run(scenario())
    assert _files(root) == []


def test_operator_hears_about_full_disk_once_an_hour(
    notices: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _free(monkeypatch, 0)

    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _seed(maker)
        for client_id in (1, 2, 1):
            _login(http, client_id)
            assert (await _post(http, MP4)).status_code == 507
        assert len(notices) == 1 and "место" in notices[0]
        monkeypatch.setattr(materials, "_NO_SPACE_WINDOW_SECONDS", 0)
        assert (await _post(http, MP4)).status_code == 507
        assert len(notices) == 2

    asyncio.run(with_api(scenario))


@pytest.mark.parametrize("big", [2**31, 2**63, 10**30])
def test_numbers_beyond_the_column_are_refused(big: int) -> None:
    """PostgreSQL на таком номере отвечает ошибкой, поэтому до базы он не доходит."""

    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _seed(maker)
        _login(http, 1)
        mine = "/api/v1/cabinet/materials"
        calls = [
            ("POST", f"{mine}?brief_id={big}"),
            ("GET", f"{mine}/{big}/file"),
            ("DELETE", f"{mine}/{big}"),
            ("GET", f"/api/v1/campaigns?client_id={big}"),
            ("GET", f"/api/v1/admin/campaigns?client_id={big}"),
        ]
        for prefix in ("/api/v1", "/api/v1/admin"):
            calls += [
                ("GET", f"{prefix}/clients/{big}/progress"),
                ("GET", f"{prefix}/clients/{big}/materials"),
                ("POST", f"{prefix}/clients/{big}/materials"),
                ("POST", f"{prefix}/clients/1/materials?brief_id={big}"),
                ("GET", f"{prefix}/clients/{big}/materials/1/file"),
                ("GET", f"{prefix}/clients/1/materials/{big}/file"),
                ("DELETE", f"{prefix}/clients/1/materials/{big}"),
            ]
        for method, url in calls:
            response = await http.request(method, url, content=MP4 if method == "POST" else None)
            assert response.status_code == 422, (method, url, response.text)
        for prefix in ("/api/v1", "/api/v1/admin"):
            for brief_id, material_id in ((1, big), (big, 1)):
                response = await http.post(
                    f"{prefix}/briefs/{brief_id}/creative", json={"material_id": material_id}
                )
                assert response.status_code == 422, response.text

    asyncio.run(with_api(scenario, admin=True))


def test_limits(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _seed(maker)
        _login(http, 1)

        async def refused(body: bytes, status: int, detail: str) -> None:
            response = await _post(http, body)
            assert (response.status_code, response.json()["detail"]) == (status, detail)

        async def unsized() -> AsyncIterator[bytes]:
            yield MP4

        with monkeypatch.context() as patch:
            patch.setitem(materials._LIMITS, "photo", 100)
            await refused(_photo(), 413, "too_large")
            assert (await _post(http, MP4)).status_code == 201
        with monkeypatch.context() as patch:
            patch.setattr(materials, "MAX_VIDEO_BYTES", 100)
            await refused(MP4, 413, "too_large")
        with monkeypatch.context() as patch:
            patch.setattr(materials, "MAX_CLIENT_BYTES", len(MP4) * 2 - 1)
            await refused(MP4, 409, "client_quota")
            # Без заявленной длины решает проверка после записи.
            response = await http.post("/api/v1/cabinet/materials", content=unsized())
            assert response.json()["detail"] == "client_quota"
        with monkeypatch.context() as patch:
            _free(patch, materials.MIN_FREE_BYTES - 1)
            await refused(MP4, 507, "no_space")
        assert await _rows(maker) == 1

    asyncio.run(with_api(scenario))
    assert len(_files(root)) == 1


def test_disk_filling_up_during_upload_is_noticed(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        async with database() as maker:
            await _seed(maker)

            async def stream() -> AsyncIterator[bytes]:
                yield MP4
                _free(monkeypatch, 0)
                yield b"x" * (2 * 1024**2)

            async with maker() as session:
                with pytest.raises(MaterialError, match="no_space"):
                    await upload_material(session, 1, stream(), name="", client_id=1)
            assert await _rows(maker) == 0

    asyncio.run(scenario())
    assert _files(root) == []


@pytest.mark.parametrize("failure", ["disconnect", "stall", "short"])
def test_cut_off_upload_leaves_nothing(
    root: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """Настоящий путь запроса ASGI: часть тела пришла, дальше обрыв, тишина или конец."""
    monkeypatch.setattr(materials, "_IDLE_SECONDS", 0.2)

    async def scenario() -> int:
        async with database() as maker:
            await _seed(maker)

            async def override() -> Any:
                async with maker() as session:
                    yield session

            app = create_app()
            app.dependency_overrides[get_session] = override
            secret = get_settings().secret_key.get_secret_value()
            scope = {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": "POST",
                "scheme": "http",
                "path": "/api/v1/cabinet/materials",
                "raw_path": b"/api/v1/cabinet/materials",
                "root_path": "",
                "query_string": b"name=a.mp4",
                "headers": [
                    (b"content-length", b"9000000"),
                    (b"cookie", f"cabinet_session={generate_session(1, secret)}".encode()),
                ],
                "client": ("127.0.0.1", 1),
                "server": ("test", 80),
            }
            more = failure != "short"
            parts = [{"type": "http.request", "body": MP4 + b"x" * 2_000_000, "more_body": more}]

            async def receive() -> Any:
                if parts:
                    return parts.pop()
                if failure == "stall":
                    await asyncio.sleep(30)
                return {"type": "http.disconnect"}

            sent: list[Any] = []

            async def send(message: Any) -> None:
                sent.append(message)

            await app(scope, receive, send)
            assert await _rows(maker) == 0
            return int(sent[0]["status"])

    assert asyncio.run(scenario()) in (400, 422)
    assert _files(root) == []


def test_failed_commit_removes_file(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        async with database() as maker:
            await _seed(maker)

            async def stream() -> AsyncIterator[bytes]:
                yield MP4

            async with maker() as session:

                async def broken(*_: object, **__: object) -> None:
                    raise RuntimeError("database is gone")

                monkeypatch.setattr(session, "flush", broken)
                with pytest.raises(RuntimeError):
                    await upload_material(session, 1, stream(), name="", client_id=1)
            assert await _rows(maker) == 0

    asyncio.run(scenario())
    assert _files(root) == []


def test_stale_parts_are_swept(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    incoming = root / "materials" / "incoming"
    incoming.mkdir(parents=True)
    (incoming / "dead").write_bytes(b"x")
    monkeypatch.setattr(materials, "_STALE_SECONDS", -1)
    materials._prepare_part(0)
    assert _files(root) == []


def test_rate_limit_by_ip() -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _seed(maker)
        _login(http, 1)
        codes = [(await _post(http, b"")).status_code for _ in range(61)]
        assert codes[59] == 422 and codes[60] == 429

    asyncio.run(with_api(scenario))


def test_one_notice_per_window(notices: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _seed(maker)
        for client_id in (1, 1, 2, 1):
            _login(http, client_id)
            assert (await _post(http, MP4)).status_code == 201
        assert len(notices) == 2
        monkeypatch.setattr(materials, "_NOTICE_WINDOW_SECONDS", 0)
        assert (await _post(http, MP4)).status_code == 201
        assert len(notices) == 3

    asyncio.run(with_api(scenario))


# --- пропуск из анкеты --------------------------------------------------------


@pytest.fixture
def quiet_intake(monkeypatch: pytest.MonkeyPatch) -> None:
    async def no_mail(*_: object, **__: object) -> bool:
        return True

    monkeypatch.setattr("services.client_access.send_login_link", no_mail)


def _submit(http: AsyncClient, **extra: Any) -> Any:
    payload = {**BRIEF, **extra.pop("fields", {})}
    return http.post("/api/v1/briefs", json={"variant": "individual", "payload": payload, **extra})


@pytest.mark.usefixtures("quiet_intake")
def test_new_client_attaches_up_to_ten_files() -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        brief = (await _submit(http)).json()
        url, headers = "/api/v1/briefs/materials", {"X-Upload-Token": brief["upload_token"]}
        for _ in range(10):
            response = await http.post(url, content=MP4, headers=headers)
            assert response.status_code == 201, response.text
            assert response.json()["brief_id"] == brief["brief_id"]
        extra = await http.post(url, content=MP4, headers=headers)
        assert (extra.status_code, extra.json()["detail"]) == (409, "brief_limit")
        # Пропуск принимается только заголовком.
        in_url = await http.post(url, params={"upload_token": brief["upload_token"]}, content=MP4)
        assert in_url.status_code == 401

    asyncio.run(with_api(scenario))


@pytest.mark.usefixtures("quiet_intake")
def test_email_match_gets_no_upload_token() -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _seed(maker)
        matched = (await _submit(http, fields={"email": "A@example.com"})).json()
        assert matched["client_id"] == 1
        assert matched["upload_token"] is None

        async with maker() as session:
            session.add(Operator(id=1, account_id=1, telegram_id=555))
            await session.flush()
            session.add_all(
                [
                    # Приглашение без клиента совпало по почте: тоже не доказательство.
                    _invite(1, "loose", None),
                    _invite(2, "bound", 2),
                ]
            )
            await session.commit()
        loose = (await _submit(http, token="loose", fields={"email": "a@example.com"})).json()
        assert loose["client_id"] == 1 and loose["upload_token"] is None
        bound = (await _submit(http, token="bound", fields={"email": "b@example.com"})).json()
        assert bound["client_id"] == 2 and bound["cabinet_url"] is None
        assert bound["upload_token"]

    asyncio.run(with_api(scenario))


def _invite(invite_id: int, token: str, client_id: int | None) -> BriefInvite:
    return BriefInvite(
        id=invite_id,
        account_id=1,
        operator_id=1,
        token=token,
        variant="individual",
        contact_type="email",
        contact_value=f"{token}@example.com",
        channel="email",
        status="sent",
        client_id=client_id,
    )


def test_upload_token_cannot_be_forged_or_outlive_an_hour() -> None:
    good = generate_upload_token(7)
    brief_id, expires, signature = good.split(".")
    assert materials.verify_upload_token(good) == 7
    for bad in (
        "",
        "a.b.c",
        "ы.ы.ы",
        f"8.{expires}.{signature}",
        f"{brief_id}.{int(expires) + 1}.{signature}",
        good + "0",
        generate_upload_token(7, ttl_seconds=-1),
    ):
        assert materials.verify_upload_token(bad) is None
    assert materials.UPLOAD_TOKEN_TTL_SECONDS == 3600


def test_token_follows_merge_and_stops_at_archive() -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _seed(maker)
        headers = {"X-Upload-Token": generate_upload_token(1)}
        url = "/api/v1/briefs/materials"
        async with maker() as session:
            await merge_clients(session, 1, 2, 1)
            await session.commit()
        assert (await http.post(url, content=MP4, headers=headers)).status_code == 201
        assert len((await http.get("/api/v1/clients/2/materials")).json()["items"]) == 1
        async with maker() as session:
            await archive_client(session, 1, 2)
            await session.commit()
        refused = await http.post(url, content=MP4, headers=headers)
        assert (refused.status_code, refused.json()["detail"]) == (409, "client_archived")

    asyncio.run(with_api(scenario))


# --- объединение, удаление, креатив -------------------------------------------


def test_merge_keeps_and_delete_removes_files(root: Path) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _seed(maker)
        _login(http, 1)
        assert (await _post(http, MP4)).status_code == 201
        async with maker() as session:
            row = (await session.execute(select(ClientMaterial))).scalar_one()
            session.add(
                Creative(
                    account_id=1,
                    brief_id=1,
                    media_type="video",
                    file_path=row.file_path,
                    material_id=row.id,
                )
            )
            await merge_clients(session, 1, 2, 1)
            await session.commit()
        moved = await http.get("/api/v1/clients/2/materials/1/file")
        assert moved.content == MP4
        async with maker() as session:
            await archive_client(session, 1, 2)
            await session.commit()
            await delete_client(session, 1, 2)
        assert await _rows(maker) == 0

    asyncio.run(with_api(scenario))
    assert _files(root) == []


@pytest.fixture
def launches(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Запуск подменён; `Creative` пишем, как настоящий."""
    calls: list[dict[str, Any]] = []

    async def launch(session: Any, account_id: int, brief_id: int, **kwargs: Any) -> LaunchOutcome:
        calls.append(kwargs)
        session.add(
            Creative(
                account_id=account_id,
                brief_id=brief_id,
                media_type=kwargs["media_type"],
                file_path=kwargs["file_path"],
                material_id=kwargs["material_id"],
            )
        )
        return LaunchOutcome(campaign_status="prepared", campaign_id=1, message="ok")

    monkeypatch.setattr(creative_intake, "launch_from_creative", launch)
    return calls


def test_operator_launches_with_material(root: Path, launches: list[dict[str, Any]]) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _seed(maker)
        _login(http, 1)
        assert (await _post(http, _photo())).status_code == 201
        body = {"material_id": 1, "title": "Заголовок", "body": "Текст"}
        foreign = await http.post("/api/v1/admin/briefs/2/creative", json=body)
        assert (foreign.status_code, foreign.json()["detail"]) == (404, "material_not_found")
        missing = await http.post("/api/v1/briefs/99/creative", json=body)
        assert (missing.status_code, missing.json()["detail"]) == (404, "brief_not_found")
        long_title = await http.post("/api/v1/briefs/1/creative", json={**body, "title": "x" * 41})
        assert long_title.status_code == 422
        assert launches == []

        done = await http.post("/api/v1/admin/briefs/1/creative", json=body)
        assert done.status_code == 201, done.text
        (stored,) = _files(root)
        assert launches[0]["file_path"] == str(stored) and launches[0]["media_type"] == "photo"

        for prefix in ("/api/v1/cabinet/materials", "/api/v1/clients/1/materials"):
            assert (await http.get(prefix)).json()["items"][0]["used"] is True
            refused = await http.delete(f"{prefix}/1")
            assert (refused.status_code, refused.json()["detail"]) == (409, "material_used")
        assert stored.exists()

    asyncio.run(with_api(scenario, admin=True))


def test_creative_rules_apply_to_material(
    launches: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _seed(maker)
        _login(http, 1)
        assert (await _post(http, _photo())).status_code == 201
        monkeypatch.setattr("services.creative_validate.MAX_IMAGE_BYTES", 10)
        response = await http.post("/api/v1/briefs/1/creative", json={"material_id": 1})
        assert response.status_code == 422
        assert "10 МБ" in response.json()["detail"]["issues"][0]

    asyncio.run(with_api(scenario))
    assert launches == []


@pytest.mark.parametrize(
    "body",
    [{}, {"media_b64": "AA=="}, {"media_b64": "AA==", "media_type": "photo", "material_id": 1}],
)
def test_creative_needs_exactly_one_source(body: dict[str, Any]) -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _seed(maker)
        assert (await http.post("/api/v1/briefs/1/creative", json=body)).status_code == 422

    asyncio.run(with_api(scenario))


# --- список кампаний ----------------------------------------------------------


def test_campaign_pages_and_filters() -> None:
    async def scenario(http: AsyncClient, maker: Maker) -> None:
        await _seed(maker)
        async with maker() as session:
            for n in range(1, 11):
                session.add(
                    Campaign(
                        id=n,
                        account_id=1,
                        brief_id=1,
                        # Старые кампании записаны без клиента, он виден по анкете.
                        client_id=None if n == 1 else 1,
                        status="launched" if n <= 2 else "stopped",
                        objective="subscribers",
                        created_at=datetime.now(UTC),
                    )
                )
            session.add(
                Campaign(id=11, account_id=1, brief_id=2, client_id=2, objective="subscribers")
            )
            await session.commit()

        async def page(url: str) -> tuple[list[int], int, int, int]:
            data = (await http.get(url)).json()
            ids = [row["id"] for row in data["items"]]
            return ids, data["total"], data["page"], data["pages"]

        bot, panel = "/api/v1/campaigns", "/api/v1/admin/campaigns"
        assert await page(bot) == (list(range(11, 3, -1)), 11, 1, 2)
        assert await page(f"{panel}?page=2") == ([3, 2, 1], 11, 2, 2)
        # Нынешние панель и бот читают список целиком.
        assert await page(panel) == (list(range(11, 0, -1)), 11, 1, 1)
        for url in (bot, panel):
            assert await page(f"{url}?client_id=2&page=1") == ([11], 1, 1, 1)
            running = await page(f"{url}?client_id=1&status=launched&status=moderation&page=1")
            assert running == ([2, 1], 2, 1, 1)
            assert (await http.get(f"{url}?status=nope")).status_code == 422

    asyncio.run(with_api(scenario, admin=True))
