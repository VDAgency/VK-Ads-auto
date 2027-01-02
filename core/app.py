"""Фабрика FastAPI-приложения — единая точка сборки headless-ядра.

Вся бизнес-логика живёт в `core`/`services`; каналы (бот, веб) — тонкие клиенты
поверх внутреннего API. Здесь только сборка приложения и подключение роутеров.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from config.settings import get_settings
from db.session import get_sessionmaker
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from services.ad_accounts import seed_from_env
from services.notifier_max import register_max_notifier
from services.notifier_telegram import register_telegram_notifier
from starlette.responses import JSONResponse, Response
from starlette.types import Scope

from core.api import health
from core.api.v1 import router as v1_router
from core.api.v1.ad_accounts import DEFAULT_ACCOUNT_ID

logger = logging.getLogger(__name__)

# Каталог собранного фронта Блока 2 (Next.js static export). Корень репозитория /
# web / out. Наполняется `npm run build`; в образ кладётся отдельной стадией
# Dockerfile. Локально появляется после `cd web && npm run build`.
_STATIC_DIR = Path(__file__).resolve().parent.parent / "web" / "out"


class _WebStaticFiles(StaticFiles):
    """StaticFiles с кэш-политикой по типу файла и фолбэком на `.html`.

    HTML — `no-cache`: браузер всегда перепроверяет свежесть. Без этого он
    отдавал старую форму брифа без токена `?t=`, из-за чего инвайт не метился
    received. ETag/Last-Modified делают перепроверку дешёвой (304, если файл
    не менялся).

    Ассеты Next под `/_next/static/` несут хеш содержимого в имени, поэтому
    кешируются надолго: изменилось содержимое — изменилось имя файла. Прежний
    сплошной `no-cache` заставлял браузер перепроверять около двадцати файлов
    ассетов при каждом заходе.

    Фолбэк `.html` — следствие статического экспорта Next: роут `/cabinet`
    экспортируется в файл `cabinet.html`. Разосланные клиентам ссылки ведут на
    `/cabinet.html?token=...`, внутренняя навигация Next — на `/cabinet`; оба
    пути обязаны отдавать один и тот же файл.
    """

    _IMMUTABLE_PREFIX = "/_next/static/"

    async def get_response(self, path: str, scope: Scope) -> Response:
        if not Path(path).suffix:
            _, stat_result = self.lookup_path(f"{path}.html")
            if stat_result is not None:
                path = f"{path}.html"
        response = await super().get_response(path, scope)
        request_path = scope.get("path", "")
        if isinstance(request_path, str) and request_path.startswith(self._IMMUTABLE_PREFIX):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            response.headers["Cache-Control"] = "no-cache"
        return response


async def _seed_ad_account_from_env() -> None:
    """Перевести токен из `.env` в таблицу кабинетов (spec 2026-07-27 §8.4).

    Переезд без простоя: пока кабинетов нет, запуск работает по токену из
    окружения, как раньше; на первом старте с ключом шифрования кабинет
    заводится сам, и дальше источник правды — база.

    Посев одноразовый (только при пустой таблице) — иначе он воскрешал бы
    кабинет, который оператор сознательно удалил. Любая ошибка не должна
    ронять старт ядра: попробуем на следующем.
    """
    try:
        async with get_sessionmaker()() as session:
            if await seed_from_env(session, DEFAULT_ACCOUNT_ID) is not None:
                await session.commit()
    except Exception:  # noqa: BLE001 — старт ядра важнее посева
        logger.warning("ad account seeding from environment failed", exc_info=True)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Старт процесса ядра: подключить транспорты, живущие в процессе api."""
    # Регистрируем транспорт уведомлений оператору (см. services/notifier_telegram.py):
    # POST /briefs обрабатывается здесь, в процессе api, а бот — отдельный процесс.
    register_telegram_notifier()
    register_max_notifier()
    await _seed_ad_account_from_env()
    yield


# Текст этих ошибок пишут наши валидаторы, и в него может попасть само значение.
_OWN_VALIDATOR_ERRORS = ("value_error", "assertion_error")


async def _validation_error(_request: Request, exc: Exception) -> JSONResponse:
    """422 без введённых значений: в телах запросов бывают токены, ключи и пароли.

    Стандартный обработчик FastAPI возвращает их в `input` и `ctx`.
    """
    assert isinstance(exc, RequestValidationError)
    detail = [
        {
            "type": error["type"],
            "loc": error["loc"],
            "msg": "Invalid value" if error["type"] in _OWN_VALIDATOR_ERRORS else error["msg"],
        }
        for error in exc.errors()
    ]
    return JSONResponse({"detail": detail}, status_code=422)


def create_app() -> FastAPI:
    """Собрать и вернуть экземпляр FastAPI-приложения."""
    # Интерактивная документация и схема OpenAPI — только вне продакшена.
    # Аудит 2026-09-01: на проде `/docs`, `/redoc` и `/openapi.json` отвечали 200 и
    # отдавали все 52 эндпоинта с параметрами и телами запросов, включая
    # операторские (`/invites`, `/ad-accounts`, `/senler`). Сами они закрыты
    # периметром и отдают 404 — но схема раскрывала и факт их существования, и
    # точную форму вызова, то есть готовую карту для атаки.
    in_production = get_settings().app_env == "production"
    app = FastAPI(
        title="VK-Ads-auto",
        version="0.0.0",
        lifespan=lifespan,
        docs_url=None if in_production else "/docs",
        redoc_url=None if in_production else "/redoc",
        openapi_url=None if in_production else "/openapi.json",
    )
    app.add_exception_handler(RequestValidationError, _validation_error)
    # Сжатие текстовых ответов. StaticFiles ничего не сжимает сам, а фронт
    # Блока 2 — сотни килобайт JS и CSS: замер прод-сборки дал 421 КБ лишнего
    # трафика на один визит лендинга (по всей сборке 736.7 → 208.0 КБ).
    app.add_middleware(GZipMiddleware, minimum_size=500)
    app.include_router(health.router)
    app.include_router(v1_router.router)
    # Статику монтируем ПОСЛЕ API — /health и /api/v1 имеют приоритет.
    if _STATIC_DIR.is_dir():
        app.mount("/", _WebStaticFiles(directory=_STATIC_DIR, html=True), name="web")
    return app


app = create_app()
