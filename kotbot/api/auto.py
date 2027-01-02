"""Кабинеты kotbot и личный чат VK для ядра (spec 2027-01-02, У4).

Флаг `KOTBOT_AUTO_ENABLED` выключен: сервисы не собраны, каждый маршрут отвечает
503 `auto_disabled`. Именно 503: 404 у поиска означает «кабинета ещё нет».
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from kotbot.adsvk_flow import FlowError
from kotbot.advertisers import CABINET_REF_PATTERN, AdvertiserService, ConfirmCabinet
from kotbot.service import ReauthRequired
from kotbot.store import NotConfiguredError
from kotbot.vkchat import RequestRefused, VkChat


@dataclass(frozen=True, slots=True)
class AutoServices:
    """Сервисы автомата; существуют только при включённом флаге."""

    advertisers: AdvertiserService
    chat: VkChat


def get_auto(request: Request) -> AutoServices:
    auto: AutoServices | None = getattr(request.app.state, "auto", None)
    if auto is None:
        raise HTTPException(status_code=503, detail="auto_disabled")
    return auto


Auto = Annotated[AutoServices, Depends(get_auto)]
router = APIRouter(tags=["auto"], dependencies=[Depends(get_auto)])

# kotbot отклоняет имена с пробелами и знаками.
CabinetName = Annotated[str, Field(pattern=r"^[0-9A-Za-zА-Яа-яЁё]+$", max_length=100)]

CabinetRef = Annotated[str, Field(pattern=CABINET_REF_PATTERN, max_length=100)]


class AdvertiserIn(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    tax_id: str = Field(pattern=r"^([0-9]{10}|[0-9]{12})$")
    cabinet_name: CabinetName
    # Номер, выбранный оператором из ответа 409 `confirm_cabinet`.
    confirm_ref: CabinetRef | None = None
    # Номера, про которые оператор ответил «не наш кабинет».
    reject_refs: list[CabinetRef] = Field(default=[], max_length=50)


class AdvertiserOut(BaseModel):
    external_ref: str
    title: str


class MessageIn(BaseModel):
    peer_id: int
    text: str = Field(pattern=r"\S", max_length=4096)


class MessageSentOut(BaseModel):
    cmid: int


class DocumentOut(BaseModel):
    id: str
    title: str


class MessageOut(BaseModel):
    cmid: int
    outgoing: bool
    text: str
    reply_cmid: int | None
    documents: list[DocumentOut]


class ChatHealthOut(BaseModel):
    authorized: bool


@router.post("/advertisers")
async def create_advertiser(body: AdvertiserIn, auto: Auto) -> AdvertiserOut:
    result = await auto.advertisers.create(
        body.name, body.tax_id, body.cabinet_name, body.confirm_ref, body.reject_refs
    )
    return AdvertiserOut(external_ref=result.external_ref, title=result.title)


@router.get("/advertisers")
async def find_advertiser(name: Annotated[CabinetName, Query()], auto: Auto) -> AdvertiserOut:
    result = await auto.advertisers.find(name)
    if result is None:
        raise HTTPException(status_code=404, detail="advertiser_not_found")
    return AdvertiserOut(external_ref=result.external_ref, title=result.title)


@router.post("/vk-chat/messages")
async def send_message(body: MessageIn, auto: Auto) -> MessageSentOut:
    return MessageSentOut(cmid=await auto.chat.send(body.peer_id, body.text))


@router.get("/vk-chat/messages")
async def read_messages(
    peer_id: int, auto: Auto, after_cmid: Annotated[int, Query(ge=0)] = 0
) -> list[MessageOut]:
    """Сообщения новее `after_cmid`, полностью или ошибкой.

    502 `flow_failed:history_gap`: до `after_cmid` не долистать. Чтобы продолжить, ядро
    читает видимый конец чата с `after_cmid=0` и предупреждает оператора о пропуске.
    """
    return [
        MessageOut(
            cmid=message.cmid,
            outgoing=message.outgoing,
            text=message.text,
            reply_cmid=message.reply_cmid,
            documents=[DocumentOut(id=doc.id, title=doc.title) for doc in message.documents],
        )
        for message in await auto.chat.read(peer_id, after_cmid)
    ]


@router.get("/vk-chat/documents/{document_id}")
async def download_document(document_id: str, auto: Auto) -> Response:
    return Response(await auto.chat.document(document_id), media_type="application/octet-stream")


@router.get("/vk-chat/health")
async def chat_health(auto: Auto) -> ChatHealthOut:
    return ChatHealthOut(authorized=await auto.chat.authorized())


def add_error_handlers(app: FastAPI) -> None:
    """Ошибки сервисов → коды контракта."""

    @app.exception_handler(ReauthRequired)
    async def reauth(_: Request, exc: ReauthRequired) -> JSONResponse:
        return JSONResponse({"detail": "reauth_required"}, status_code=409)

    @app.exception_handler(ConfirmCabinet)
    async def confirm(_: Request, exc: ConfirmCabinet) -> JSONResponse:
        candidates = [
            {"external_ref": item.external_ref, "title": item.title} for item in exc.candidates
        ]
        return JSONResponse(
            {"detail": "confirm_cabinet", "candidates": candidates}, status_code=409
        )

    @app.exception_handler(FlowError)
    async def flow_failed(_: Request, exc: FlowError) -> JSONResponse:
        return JSONResponse({"detail": f"flow_failed:{exc.step}"}, status_code=502)

    @app.exception_handler(NotConfiguredError)
    async def not_configured(_: Request, exc: NotConfiguredError) -> JSONResponse:
        return JSONResponse({"detail": "not_configured"}, status_code=400)

    @app.exception_handler(RequestRefused)
    async def refused(_: Request, exc: RequestRefused) -> JSONResponse:
        headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after else None
        return JSONResponse({"detail": exc.code}, status_code=exc.status, headers=headers)
