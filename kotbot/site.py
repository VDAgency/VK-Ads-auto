"""Вход на kotbot.ru по почте и проверка сессии обычными HTTP-запросами.

По разведке 2026 года вход по почте обходится без капчи и кода, итог: кука
`SESSION_JWT`. Имена полей берём из самой формы, а не зашиваем. Отправка формы этим
кодом не проверена вживую.

В журнал пишем только шаг и тип сбоя: ни пароля, ни куки, ни разметки страниц.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin

import httpx

from kotbot.backend import LoginOutcome, SessionCheck
from kotbot.markup import Node, parse_html
from kotbot.selectors import (
    CAPTCHA_MARKER_TEXT,
    KOTBOT_CABINETS_PATH,
    KOTBOT_LOGIN_PATH,
    KOTBOT_LOGOUT_MARKER,
    KOTBOT_SESSION_COOKIE,
)

logger = logging.getLogger(__name__)

HTTP_TIMEOUT = httpx.Timeout(30.0)
_MAX_REDIRECTS = 5
# Ответы, при которых форма обработана, но вход не дан: значит, неверны почта или пароль.
_REFUSED_STATUSES = frozenset({200, 400, 401, 422})


# Запись куки в том виде, в каком её хранит Playwright.
Cookie = dict[str, Any]


def session_cookie(state: bytes, host: str, now: float) -> Cookie | None:
    """Живая кука входа для `host` из storage_state; `None`, если её нет."""
    for cookie in json.loads(state.decode("utf-8")).get("cookies", []):
        domain = str(cookie.get("domain", "")).lstrip(".")
        expires = cookie.get("expires", -1)
        if (
            cookie.get("name") == KOTBOT_SESSION_COOKIE
            and domain
            and (host == domain or host.endswith(f".{domain}"))
            and (expires <= 0 or expires > now)
        ):
            return dict(cookie)
    return None


def client_cookies(cookie: Cookie) -> httpx.Cookies:
    """Куки клиента с исходным доменом: без него новая кука легла бы рядом со старой."""
    jar = httpx.Cookies()
    jar.set(KOTBOT_SESSION_COOKIE, str(cookie["value"]), domain=str(cookie["domain"]))
    return jar


def _received_cookie(client: httpx.AsyncClient, previous: str = "") -> Cookie | None:
    """Кука входа, выданная сайтом; `previous` не считается выданной заново."""
    for cookie in client.cookies.jar:
        if cookie.name == KOTBOT_SESSION_COOKIE and cookie.value and cookie.value != previous:
            return {
                "name": cookie.name,
                "value": cookie.value,
                "domain": cookie.domain,
                "path": cookie.path,
                "expires": cookie.expires if cookie.expires is not None else -1,
                "httpOnly": True,
                "secure": cookie.secure,
                "sameSite": "Lax",
            }
    return None


def rotated_state(
    state: bytes, cookie: Cookie, client: httpx.AsyncClient
) -> tuple[bytes, Cookie] | None:
    """Сессия с новой кукой, если сайт её сменил; остальные куки остаются."""
    received = _received_cookie(client, str(cookie["value"]))
    if received is None:
        return None
    data = json.loads(state.decode("utf-8"))
    data["cookies"] = [item for item in data["cookies"] if item != cookie] + [received]
    return json.dumps(data).encode("utf-8"), received


def is_anonymous(response: httpx.Response) -> bool:
    """kotbot отправил на вход: перенаправлением или самой страницей входа."""
    return KOTBOT_LOGIN_PATH in response.headers.get("location", "") or (
        KOTBOT_LOGIN_PATH in response.text and KOTBOT_LOGOUT_MARKER not in response.text
    )


def _is_logged_in(response: httpx.Response) -> bool:
    return response.status_code == 200 and KOTBOT_LOGOUT_MARKER in response.text


def _has_captcha(html: str) -> bool:
    """Капча как элемент страницы; одно упоминание в скриптах ещё не капча."""
    return CAPTCHA_MARKER_TEXT in html or any(
        "captcha" in " ".join(node.attrs.values()).lower()
        for node in parse_html(html).walk()
        if node.tag != "script"
    )


class _FormError(Exception):
    """Форма входа не распознана: пароль никуда не отправлен."""


@dataclass(frozen=True, slots=True)
class _LoginForm:
    url: str
    login_field: str
    password_field: str
    extra: dict[str, str]


def _input_type(node: Node) -> str:
    return node.attrs.get("type", "").lower() or "text"


def parse_login_form(html: str, page_url: str) -> _LoginForm:
    """Найти форму с паролем и понять её поля; любая неоднозначность: отказ."""
    found = []
    for form in parse_html(html).walk():
        inputs = [node for node in form.walk() if node.tag == "input"]
        if form.tag == "form" and any(_input_type(node) == "password" for node in inputs):
            found.append((form, inputs))
    if len(found) != 1:
        raise _FormError("password form")
    form, inputs = found[0]
    # GET унёс бы пароль в адрес, а адреса попадают в журналы.
    if form.attrs.get("method", "").lower() != "post":
        raise _FormError("method")
    url = httpx.URL(urljoin(page_url, form.attrs.get("action", "")))
    if _origin(url) != _origin(httpx.URL(page_url)):
        raise _FormError("action host")

    logins = [node for node in inputs if _input_type(node) in ("email", "text")]
    passwords = [node for node in inputs if _input_type(node) == "password"]
    if len(logins) != 1 or len(passwords) != 1:
        raise _FormError("fields")
    login_field = logins[0].attrs.get("name", "")
    password_field = passwords[0].attrs.get("name", "")
    if not login_field or not password_field:
        raise _FormError("field names")
    extra = {
        node.attrs["name"]: node.attrs.get("value", "")
        for node in inputs
        if _input_type(node) in ("hidden", "submit") and node.attrs.get("name")
    }
    return _LoginForm(str(url), login_field, password_field, extra)


def _origin(url: httpx.URL) -> tuple[str, str, int | None]:
    return url.scheme, url.host, url.port


class KotbotSite:
    """Сессия личного кабинета kotbot.ru (стратегия `email`)."""

    def __init__(self, site_url: str, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._site_url = site_url
        self._transport = transport

    def _client(self, cookies: httpx.Cookies | None = None) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self._site_url,
            cookies=cookies,
            timeout=HTTP_TIMEOUT,
            transport=self._transport,
        )

    async def check(self, state: bytes, now: float) -> SessionCheck:
        """Пускает ли kotbot в кабинет с этой сессией; сменённую куку вернуть для записи."""
        cookie = session_cookie(state, httpx.URL(self._site_url).host, now)
        if cookie is None:
            return SessionCheck(logged_in=False)
        try:
            async with self._client(client_cookies(cookie)) as client:
                if not _is_logged_in(await client.get(KOTBOT_CABINETS_PATH)):
                    return SessionCheck(logged_in=False)
                renewed = rotated_state(state, cookie, client)
                return SessionCheck(logged_in=True, storage_state=renewed[0] if renewed else None)
        except httpx.HTTPError as exc:
            logger.warning("kotbot: проверка сессии не выполнена (%s)", type(exc).__name__)
            return SessionCheck(logged_in=False)

    async def login(self, login: str, password: str) -> LoginOutcome:
        """Войти по почте; при успехе отдать сессию в виде storage_state."""
        try:
            async with self._client() as client:
                return await self._login(client, login, password)
        except (_FormError, httpx.HTTPError, httpx.InvalidURL) as exc:
            logger.warning("kotbot: вход по почте не выполнен (%s)", type(exc).__name__)
            return LoginOutcome(status="error", error_code="flow_failed")

    async def _login(self, client: httpx.AsyncClient, login: str, password: str) -> LoginOutcome:
        page = await self._follow(client, await client.get(KOTBOT_LOGIN_PATH))
        if _has_captcha(page.text):
            return LoginOutcome(status="error", error_code="captcha_required")
        if page.status_code != 200:
            raise _FormError("status")
        form = parse_login_form(page.text, str(page.url))
        answer = await self._follow(
            client,
            await client.post(
                form.url,
                data={**form.extra, form.login_field: login, form.password_field: password},
            ),
        )
        # Кука бывает и у анонима, поэтому решает только сам кабинет.
        cabinet = await client.get(KOTBOT_CABINETS_PATH)
        cookie = _received_cookie(client)
        if cookie is not None and _is_logged_in(cabinet):
            logger.info("kotbot: вход по почте выполнен")
            return LoginOutcome(
                status="ok",
                storage_state=json.dumps({"cookies": [cookie], "origins": []}).encode("utf-8"),
            )
        if _has_captcha(answer.text):
            code = "captcha_required"
        elif max(answer.status_code, cabinet.status_code) >= 500:
            code = "flow_failed"
        elif answer.status_code in _REFUSED_STATUSES and is_anonymous(cabinet):
            code = "invalid_credentials"
        else:
            code = "login_failed"
        logger.warning("kotbot: вход по почте отклонён (%s)", code)
        return LoginOutcome(status="error", error_code=code)

    @staticmethod
    async def _follow(client: httpx.AsyncClient, response: httpx.Response) -> httpx.Response:
        """Пройти перенаправления в пределах того же сайта, всегда методом GET.

        307 и 308 требуют повторить тело, то есть пароль: по ним не идём.
        """
        for _ in range(_MAX_REDIRECTS):
            if response.status_code not in (301, 302, 303):
                break
            target = response.url.join(response.headers.get("location", ""))
            if _origin(target) != _origin(response.url):
                break
            response = await client.get(target)
        return response
