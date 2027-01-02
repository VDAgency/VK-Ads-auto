import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from core.app import create_app
from fastapi.testclient import TestClient

# Стили собираются Next в хешированные чанки под /_next/, поэтому обращаться к
# ним по имени файла (как к прежним /styles.css и /landing.css) больше нельзя.
# Находим их через разметку самой страницы — проверяем то же самое, но не
# завязываемся на имя, которое меняется от сборки к сборке.
_STYLESHEET_RE = re.compile(r'<link rel="stylesheet" href="([^"]+)"')


def stylesheet_hrefs(body: str) -> list[str]:
    """Адреса всех таблиц стилей, подключённых страницей."""
    return _STYLESHEET_RE.findall(body)


def page_css(client: TestClient, path: str) -> str:
    """Весь CSS, который реально получает страница по указанному адресу."""
    body = client.get(path).text
    chunks = []
    for href in stylesheet_hrefs(body):
        resp = client.get(href)
        assert resp.status_code == 200, f"таблица стилей {href} не отдаётся"
        chunks.append(resp.text)
    return "\n".join(chunks)


def test_landing_served() -> None:
    client = TestClient(create_app())
    response = client.get("/")
    assert response.status_code == 200
    assert "ВКонтакте" in response.text


def test_landing_has_brand_and_hero_headline() -> None:
    client = TestClient(create_app())
    body = client.get("/").text
    # Бренд лендинга и заголовок героя.
    assert 'VK Ads <span class="lp-brand__dot">Auto</span>' in body
    assert "Реклама ВКонтакте для новых подписчиков" in body


# Разделы публичного сайта: адреса без `.html`, так они указаны в меню и карте сайта.
_SITE_PAGES = ["/uslugi", "/keisy", "/ob-agentstve", "/kak-rabotaem", "/kontakty"]
_LEGAL_PAGES = ["/politika", "/soglasie", "/oferta", "/vozvrat"]


def _flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("true", "1", "yes", "on")


# Собранный фронт проверяем с теми же переменными, с которыми его собирали.
_LEGAL_ON = _flag("SITE_LEGAL_PUBLISHED")
_LEGAL_PREVIEW = _LEGAL_ON and _flag("SITE_LEGAL_PREVIEW")
_CASES_ON = _flag("SITE_CASES_PUBLISHED")
_OUT = Path(__file__).parent.parent / "web" / "out"

_CLIENT_PAGES = [
    "/",
    *_SITE_PAGES,
    "/brief-individual.html",
    "/brief-community.html",
    "/cabinet.html",
    "/app.html",
    "/instrukciya-vk-cabinet.html",
]


def visible_text(body: str) -> str:
    """Текст, который видит человек: без скриптов, стилей и разметки."""
    body = re.sub(r"<(script|style)\b[^>]*>.*?</\1>", " ", body, flags=re.DOTALL)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", body))


@pytest.mark.parametrize("page", _CLIENT_PAGES)
def test_client_pages_speak_plain_language(page: str) -> None:
    """Клиенту говорим «анкета», а не «бриф»: слово незнакомо обычному человеку.

    Адреса форм остаются прежними (`/brief-*.html`) — по ним ходят ссылки из бота
    и писем, поэтому проверяем видимый текст и заголовок, а не разметку целиком.
    """
    client = TestClient(create_app())
    text = visible_text(client.get(page).text)
    assert len(text) > 50, "страница пустая — проверять нечего"
    assert "бриф" not in text.lower()


def test_client_sources_speak_plain_language() -> None:
    """То же для экранов, которых нет в статике: кабинет после входа, сообщения формы.

    Проверяем исходники без комментариев. Админка не в счёт: «бриф» — слово оператора.
    """
    web = Path(__file__).parent.parent / "web"
    sources = [
        path
        for folder in ("app", "components")
        for path in (web / folder).rglob("*.tsx")
        if "admin" not in path.relative_to(web).parts
    ]
    assert sources
    for path in sources:
        code = re.sub(r"/\*.*?\*/", "", path.read_text(encoding="utf-8"), flags=re.DOTALL)
        code = re.sub(r"(?<!:)//.*", "", code)
        assert "бриф" not in code.lower(), path.name


def test_landing_mentions_payment_step() -> None:
    """Реклама запускается после оплаты — шаг оплаты обязан быть на странице."""
    client = TestClient(create_app())
    text = visible_text(client.get("/").text)
    assert "Четыре простых шага" in text
    assert "Оплачиваете" in text


def test_landing_does_not_promise_what_the_service_lacks() -> None:
    """Обещания, которых сервис не выполняет, уже попадали на сайт — не возвращаем.

    Сроки заполнения никто не замерял, номера полей видит только оператор, цели
    «скоро» давно открыты в анкете, а срок рекламы в кампанию не передаётся.
    """
    client = TestClient(create_app())
    text = visible_text(client.get("/").text).lower()
    for phrase in ("минут", "под номером", "недоступны", "на каком этапе", "как долго"):
        assert phrase not in text, phrase


def test_landing_labels_reviews_as_course_reviews() -> None:
    """Канал отзывов ведут об учениках курса: выдавать их за клиентские нельзя."""
    client = TestClient(create_app())
    assert "Отзывы учеников её курса" in client.get("/").text


@pytest.mark.skipif(_LEGAL_ON, reason="фронт собран с опубликованными документами")
def test_landing_footer_omits_provider_when_not_published() -> None:
    """Без флага в подвале нет ни ИНН, ни пустой строки."""
    client = TestClient(create_app())
    footer = client.get("/").text.split("<footer", 1)[1].split("</footer>", 1)[0]
    assert "Независимый сервис" in footer
    assert "lp-footer__entity" not in footer
    assert "ИНН" not in footer


@pytest.mark.skipif(shutil.which("node") is None, reason="нужен Node")
def test_legal_entity_is_gated_by_the_flag() -> None:
    """Реквизиты видны только при включённом флаге и только целиком.

    Включённый флаг без реквизитов обязан остановить сборку и назвать, чего не хватает.
    Данные вымышленные: репозиторий публичный.
    """
    full = {
        "LEGAL_ENTITY_NAME": " ИП Тестов Тест Тестович ",
        "LEGAL_ENTITY_INN": "000000000000",
        "LEGAL_ENTITY_OGRNIP": "000000000000000",
        "LEGAL_ENTITY_ADDRESS": "г. Тестов",
    }
    on = {"SITE_LEGAL_PUBLISHED": "true"}
    cases = [
        full,
        {**full, "SITE_LEGAL_PUBLISHED": "false"},
        {**full, "SITE_LEGAL_PUBLISHED": ""},
        {**full, **on},
        {**full, "SITE_LEGAL_PUBLISHED": " True "},
        {**full, **on, "LEGAL_ENTITY_INN": "  "},
        on,
        {},
    ]
    module = (Path(__file__).parent.parent / "web/lib/legal.ts").as_uri()
    script = (
        f"const {{ legalEntity, assertLegalConfig }} = await import({json.dumps(module)});"
        f"console.log(JSON.stringify({json.dumps(cases)}.map((env) => {{"
        "try { assertLegalConfig(env); return legalEntity(env); }"
        "catch (error) { return error.message; } })));"
    )
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        check=True,
        timeout=30,
    )
    shown = {
        "name": "ИП Тестов Тест Тестович",
        "inn": "000000000000",
        "ogrnip": "000000000000000",
        "address": "г. Тестов",
    }
    *visible, no_inn, nothing, off = json.loads(result.stdout)
    assert visible == [None, None, None, shown, shown]
    assert "не заданы: LEGAL_ENTITY_INN." in no_inn
    for variable in full:
        assert variable in nothing
    assert off is None


def test_flag_is_wired_to_build_and_core() -> None:
    """Сборка фронта и ядро читают один флаг: иначе анкета и документы разойдутся."""
    from config.settings import Settings

    root = Path(__file__).parent.parent
    config = (root / "web/next.config.ts").read_text(encoding="utf-8")
    assert "assertLegalConfig(process.env, clarifyMarkers(" in config
    assert "pageExtensions: legalPublished()" in config

    dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
    web_stage = dockerfile.split("RUN npm run build", 1)[0]
    compose = (root / "docker-compose.yml").read_text(encoding="utf-8")
    for variable in (
        "SITE_LEGAL_PUBLISHED",
        "SITE_CASES_PUBLISHED",
        "LEGAL_ENTITY_NAME",
        "LEGAL_ENTITY_INN",
        "LEGAL_ENTITY_OGRNIP",
        "LEGAL_ENTITY_ADDRESS",
    ):
        assert f"ARG {variable}=" in web_stage, variable
        assert f"{variable}: ${{{variable}:-" in compose, variable
    # Просмотр черновиков только на своей машине: на сервер эта переменная не передаётся.
    assert "ARG SITE_LEGAL_PREVIEW" not in dockerfile
    assert "SITE_LEGAL_PREVIEW" not in compose
    assert Settings.model_fields["site_legal_published"].default is False


@pytest.mark.parametrize(("value", "expected"), [("", False), ("  ", False), ("true", True)])
def test_blank_site_settings_do_not_crash_the_core(
    value: str, expected: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    from config.settings import Settings

    monkeypatch.setenv("SITE_LEGAL_PUBLISHED", value)
    monkeypatch.setenv("SITE_MEDIA_DIR", "")
    settings = Settings(_env_file=None)
    assert settings.site_legal_published is expected
    assert settings.site_media_dir == "/data/site-media"


def test_env_example_site_block_has_no_comment_as_value() -> None:
    """`КЛЮЧ=   # текст`: часть программ прочитает текст как значение."""
    text = (Path(__file__).parent.parent / ".env.example").read_text(encoding="utf-8")
    block = text.split("# --- Публичный сайт", 1)[1].split("# ---", 1)[0]
    assert not re.search(r"^\w+=[ \t]*#", block, re.MULTILINE)


def test_open_questions_in_documents_stop_the_build(tmp_path: Path) -> None:
    """Черновик нельзя опубликовать: сборка падает и перечисляет, что дописать."""
    lib = Path(__file__).parent.parent / "web/lib"
    (tmp_path / "oferta").mkdir()
    (tmp_path / "oferta/page.legal.tsx").write_text(
        "<p><Clarify>\n  цены и\n  сроки\n</Clarify> [уточнить: налог]</p>", encoding="utf-8"
    )
    (tmp_path / "vozvrat").mkdir()
    (tmp_path / "vozvrat/page.legal.tsx").write_text("<p>Готово</p>", encoding="utf-8")
    entity = {f"LEGAL_ENTITY_{name}": "тест" for name in ("NAME", "INN", "OGRNIP", "ADDRESS")}
    on = {**entity, "SITE_LEGAL_PUBLISHED": "true"}
    cases = [on, {**on, "SITE_LEGAL_PREVIEW": "true"}, entity]
    legal, drafts = (json.dumps((lib / name).as_uri()) for name in ("legal.ts", "legalDrafts.ts"))
    script = (
        f"const {{ assertLegalConfig }} = await import({legal});"
        f"const {{ clarifyMarkers }} = await import({drafts});"
        f"const markers = clarifyMarkers({json.dumps(str(tmp_path))});"
        f"console.log(JSON.stringify({json.dumps(cases)}.map((env) => {{"
        "try { assertLegalConfig(env, markers); return null; }"
        "catch (error) { return error.message; } })));"
    )
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    stopped, preview, off = json.loads(result.stdout)
    assert "- oferta: цены и сроки\n- oferta: налог\n" in stopped
    assert preview is None
    assert off is None


@pytest.mark.skipif(not _LEGAL_ON, reason="фронт собран без документов")
def test_legal_drafts_are_closed_from_search_in_preview() -> None:
    client = TestClient(create_app())
    expected = "noindex, nofollow" if _LEGAL_PREVIEW else "index, follow"
    for page in _LEGAL_PAGES:
        assert f'<meta name="robots" content="{expected}"' in client.get(page).text


def test_refund_is_promised_only_together_with_documents() -> None:
    client = TestClient(create_app())
    body = client.get("/kak-rabotaem").text
    text = visible_text(body)
    assert ("Вернём оплату" in text) is _LEGAL_ON
    assert ("остановим рекламу и обсудим расчёт" in text) is not _LEGAL_ON
    assert "вернуть деньги" not in body


def test_menu_button_precedes_the_menu() -> None:
    """После открытия меню Tab ведёт в его первый пункт, а не мимо."""
    client = TestClient(create_app())
    head = client.get("/").text.split("<main", 1)[0]
    assert head.index('class="st-burger"') < head.index('id="site-nav"')


def test_legal_pages_exist_only_as_gated_files() -> None:
    """Обычный `page.tsx` попал бы в сборку и при выключенном флаге."""
    app = Path(__file__).parent.parent / "web/app"
    for page in _LEGAL_PAGES:
        names = [path.name for path in (app / page.lstrip("/")).iterdir()]
        assert names == ["page.legal.tsx"], page


@pytest.mark.skipif(_LEGAL_ON, reason="фронт собран с опубликованными документами")
def test_unpublished_legal_data_is_absent_from_every_built_file() -> None:
    """AC33: при выключенном флаге документов и данных ИП нет ни в одном файле сборки."""
    client = TestClient(create_app())
    for page in _LEGAL_PAGES:
        assert client.get(page).status_code == 404
        assert client.get(f"{page}.html").status_code == 404

    values = [
        value
        for name in ("NAME", "INN", "OGRNIP", "ADDRESS")
        if (value := os.environ.get(f"LEGAL_ENTITY_{name}", "").strip())
    ]
    files = [path for path in _OUT.rglob("*") if path.suffix in {".html", ".txt", ".js", ".xml"}]
    assert files
    for path in files:
        text = path.read_text(encoding="utf-8")
        for needle in (*_LEGAL_PAGES, "ОГРНИП <", "Исполнитель", "[уточнить", *values):
            assert needle not in text, f"{path.name}: {needle}"


@pytest.mark.parametrize("page", ["/", *_SITE_PAGES, "/instrukciya-vk-cabinet"])
def test_site_page_has_navigation_and_login(page: str) -> None:
    """С любой страницы можно перейти в любой раздел и войти."""
    client = TestClient(create_app())
    response = client.get(page)
    assert response.status_code == 200
    head, footer = response.text.split("<footer", 1)
    for target in _SITE_PAGES:
        assert f'href="{target}"' in head
        assert f'href="{target}"' in footer
    assert 'aria-controls="site-nav"' in head
    assert head.split("<main", 1)[0].count("data-open-login") == 1
    assert 'id="login-modal"' in response.text
    assert response.text.count("<h1") == 1


@pytest.mark.parametrize("page", ["/", *_SITE_PAGES, "/instrukciya-vk-cabinet"])
def test_site_page_is_described_for_search(page: str) -> None:
    client = TestClient(create_app())
    body = client.get(page).text
    title = re.search(r"<title>([^<]+)</title>", body)
    assert title and title.group(1).endswith("| VK Ads Auto")
    assert re.search(r'<meta name="description" content="[^"]{50,}"', body)
    url = "https://vk-ads-auto.ru" + ("" if page == "/" else page)
    assert f'<link rel="canonical" href="{url}"' in body
    assert '<meta name="robots" content="index, follow"' in body
    assert 'property="og:image" content="https://vk-ads-auto.ru/og.png"' in body


@pytest.mark.parametrize(
    "page",
    [
        "/admin.html",
        "/cabinet.html",
        "/app",
        "/app.html",
        "/brief-individual.html",
        "/brief-community.html",
    ],
)
def test_personal_pages_are_closed_from_search(page: str) -> None:
    client = TestClient(create_app())
    body = client.get(page).text
    assert '<meta name="robots" content="noindex, nofollow"' in body
    assert 'content="index, follow"' not in body


def test_robots_sitemap_and_images_are_served() -> None:
    client = TestClient(create_app())
    robots = client.get("/robots.txt")
    assert robots.status_code == 200
    assert "Sitemap: https://vk-ads-auto.ru/sitemap.xml" in robots.text

    listed = re.findall(
        r"<loc>https://vk-ads-auto\.ru([^<]*)</loc>", client.get("/sitemap.xml").text
    )
    expected = ["", *_SITE_PAGES, "/instrukciya-vk-cabinet"]
    assert sorted(listed) == sorted(
        expected + (_LEGAL_PAGES if _LEGAL_ON and not _LEGAL_PREVIEW else [])
    )

    assert client.get("/og.png").headers["content-type"] == "image/png"
    assert client.get("/favicon.ico").status_code == 200
    assert client.get("/icon.svg").status_code == 200


def test_reviews_are_labelled_as_course_reviews() -> None:
    """Отзывы об обучении нельзя показывать как отзывы клиентов рекламы."""
    client = TestClient(create_app())
    text = visible_text(client.get("/keisy").text)
    assert "Отзывы учеников" in text
    assert "отзывы о её курсе, а не о настройке рекламы" in text
    assert "Отзывы клиентов" not in text
    assert "Больше отзывов в Telegram-канале" in text
    assert 'href="https://t.me/zhuk_nastya_otzyvy"' in client.get("/keisy").text


def _case_texts() -> list[str]:
    """Названия, рассказ, оговорки и суммы кейсов из `lib/cases.ts`."""
    source = (_OUT.parent / "lib/cases.ts").read_text(encoding="utf-8").split("CASES: Case[]", 1)[1]
    texts = re.findall(r'(?:title|done|limits|source|value):\s*"([^"]+)"', source)
    # Короткие числа есть и в коде, а 10 000 ₽ стоит в анкете: это минимум для Дзена.
    found = [text for text in texts if len(text) > 5 and text != "10 000 ₽"]
    assert len(found) > 20
    return ["Русский блеск", "fraules", *found]


@pytest.mark.skipif(_CASES_ON, reason="фронт собран с кейсами")
def test_unpublished_cases_are_absent_from_every_built_file() -> None:
    """Без согласия автора цифр и имён клиентов нет ни в одном файле сборки."""
    needles = _case_texts()
    for path in _OUT.rglob("*"):
        if path.suffix in {".html", ".txt", ".js", ".xml"}:
            text = path.read_text(encoding="utf-8")
            for needle in needles:
                assert needle not in text, f"{path.name}: {needle}"

    client = TestClient(create_app())
    article = 'href="https://vk.ru/@target_vk_zhuk-moi-keisy"'
    assert article in client.get("/keisy").text
    assert "<article" not in client.get("/keisy").text
    landing = client.get("/").text
    assert article in landing
    assert "Кейсы с цифрами" not in landing


@pytest.mark.skipif(not _CASES_ON, reason="фронт собран без кейсов")
def test_cases_show_source_and_limits() -> None:
    """У каждого кейса есть ссылка на источник и оговорка, чего цифры не показывают."""
    client = TestClient(create_app())
    articles = client.get("/keisy").text.split("<article")[1:]
    assert articles
    for article in articles:
        assert 'href="https://vk.ru/' in article
        assert "Важно." in article
    text = visible_text(client.get("/keisy").text)
    for foreign in ("Instagram", "Facebook", "Telegram Ads"):
        assert foreign not in text


def test_payment_is_described_without_online_payment() -> None:
    """AC35: оплата по счёту, из цифр только цена со слов специалиста, платить на сайте нельзя."""
    client = TestClient(create_app())
    text = visible_text(client.get("/kak-rabotaem").text)
    assert "По счёту" in text
    assert "Оплаты на самом сайте нет" in text
    assert re.findall(r"\d[\d\s]*(?:₽|руб)", text) == ["40 000 ₽"]


@pytest.mark.skipif(shutil.which("node") is None, reason="нужен Node")
def test_referral_code_survives_navigation() -> None:
    """Код из `/?ref=…` доходит до анкеты, хотя ссылки главной его не несут."""
    module = (Path(__file__).parent.parent / "web/lib/referral.ts").as_uri()
    script = f"""
    const items = new Map();
    globalThis.localStorage = {{
      getItem: (key) => items.get(key) ?? null,
      setItem: (key, value) => items.set(key, value),
      removeItem: (key) => items.delete(key),
    }};
    const {{ rememberRefCode, currentRefCode, forgetRefCode }} = await import({json.dumps(module)});
    const seen = [];
    const visit = (search) => {{
      globalThis.location = {{ search }};
      rememberRefCode();
      seen.push(currentRefCode());
    }};
    visit("");
    visit("?ref=first");
    visit("");
    visit("?t=invite");
    visit("?ref=");
    visit("?ref=second");
    visit("");
    forgetRefCode();
    visit("");
    Object.defineProperty(globalThis, "localStorage", {{
      get() {{ throw new Error("denied"); }},
    }});
    visit("?ref=direct");
    visit("");
    forgetRefCode();
    console.log(JSON.stringify(seen));
    """
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        capture_output=True,
        check=True,
        timeout=30,
    )
    assert json.loads(result.stdout) == [
        None,
        "first",
        "first",
        "first",
        "first",
        "second",
        "second",
        None,
        "direct",
        None,
    ]


def test_landing_links_both_brief_forms() -> None:
    client = TestClient(create_app())
    body = client.get("/").text
    # Обе CTA-ссылки на формы брифа сохранены.
    assert 'href="/brief-individual.html"' in body
    assert 'href="/brief-community.html"' in body


def test_landing_css_served() -> None:
    client = TestClient(create_app())
    body = client.get("/").text
    hrefs = stylesheet_hrefs(body)
    assert hrefs, "лендинг обязан подключать хотя бы одну таблицу стилей"
    for href in hrefs:
        response = client.get(href)
        assert response.status_code == 200
        assert "text/css" in response.headers["content-type"]


def test_landing_respects_reduced_motion() -> None:
    client = TestClient(create_app())
    # Стили уважают системную настройку. JS-часть (scroll-reveal сразу показывает
    # блоки при reduce) переехала в бандл вместе с инлайновым скриптом лендинга,
    # поэтому по HTML она больше не проверяется — см. прогон поведения (спека §7).
    assert "prefers-reduced-motion" in page_css(client, "/")


def test_instruction_page_served() -> None:
    client = TestClient(create_app())
    response = client.get("/instrukciya-vk-cabinet.html")
    assert response.status_code == 200
    # Ключевые ориентиры инструкции по созданию кабинета VK Реклама.
    assert "Создайте новый рекламный кабинет" in response.text
    assert "Рекламодатель" in response.text
    assert "ads.vk.ru" in response.text
    # Поле «ID кабинета VK Реклама» убрано из брифа 2026-08-19, и инструкция больше
    # не должна вести клиента к нему: шаг с копированием ID приводил в тупик.
    assert "ID кабинета" not in response.text


def test_health_still_works_with_static_mount() -> None:
    client = TestClient(create_app())
    assert client.get("/health").json() == {"status": "ok"}


def test_api_ping_still_works_with_static_mount() -> None:
    client = TestClient(create_app())
    assert client.get("/api/v1/ping").json() == {"pong": True}


def test_individual_brief_form_served() -> None:
    client = TestClient(create_app())
    response = client.get("/brief-individual.html")
    assert response.status_code == 200
    assert 'data-variant="individual"' in response.text


def test_community_brief_form_served() -> None:
    client = TestClient(create_app())
    response = client.get("/brief-community.html")
    assert response.status_code == 200
    assert 'data-variant="community"' in response.text


def test_landing_has_cabinet_login_link() -> None:
    client = TestClient(create_app())
    body = client.get("/").text
    assert 'href="/cabinet.html"' in body
    assert "Вход в личный кабинет" in body


# Примечание к двум тестам ниже. Раньше они проверяли адреса эндпоинтов и
# редирект прямо в теле страницы — это работало, пока скрипт кабинета был
# инлайновым. После переноса на Next логика живёт в хешированном JS-чанке, и
# строковый поиск по HTML её больше не видит. Здесь остаётся то, что реально
# присутствует в статике (разметка и тексты экранов), а связка с API и редирект
# неавторизованных проверяются прогоном поведения по чек-листу спеки §7.


def test_cabinet_page_shell_has_header() -> None:
    """Оболочка кабинета отдаётся статикой.

    Кнопка выхода рендерится условно — только когда кабинет загружен, поэтому
    в статическом HTML её нет. Прежде она лежала в разметке всегда и
    проверялась по id. Выход проверяется прогоном по чек-листу спеки §7.
    """
    client = TestClient(create_app())
    body = client.get("/cabinet.html").text
    assert "cab-header" in body
    assert 'VK Ads <span class="cab-brand__dot">Auto</span>' in body


def test_cabinet_page_shell_served() -> None:
    """Оболочка кабинета отдаётся статикой.

    Экран установки пароля теперь рендерится условно — только когда ядро
    ответило `password_set: false` на magic-link. Прежде он лежал в разметке
    скрытым и проверялся строкой; сейчас его в статике нет, и это осознанно:
    незачем отдавать всем разметку экрана, который увидит один клиент из ста.
    Поведение первого входа проверяется прогоном по чек-листу спеки §7.
    """
    client = TestClient(create_app())
    resp = client.get("/cabinet.html")
    assert resp.status_code == 200
    body = resp.text
    assert "cab-brand" in body  # шапка кабинета
    assert "skip-link" in body  # ссылка «к содержимому»


def test_landing_has_login_modal() -> None:
    client = TestClient(create_app())
    body = client.get("/").text
    assert 'id="login-modal"' in body
    assert 'aria-labelledby="lm-title"' in body  # корректная связка dialog↔заголовок
    assert 'role="dialog"' in body
    assert "data-open-login" in body  # ссылки открывают модалку
    assert "form-field" in body  # полноширинные поля ввода
    assert "seg__btn" in body  # сегментный переключатель способов входа
    assert "data-toggle-password" in body  # показать/скрыть пароль
    assert 'id="lm-email"' in body  # поле входа по паролю
    assert "По ссылке на почту" in body  # второй способ входа
    # Вызовы /api/v1/cabinet/{login,request-link} теперь в JS-бандле, а не в
    # разметке: проверяются прогоном поведения по чек-листу спеки §7.


def test_landing_css_has_modal_styles() -> None:
    client = TestClient(create_app())
    css = page_css(client, "/")
    assert ".lp-modal" in css
    assert "backdrop-filter" in css  # стеклянное затемнение
    assert ".seg" in css  # сегментный переключатель (общий компонент, styles.css)
    assert ".lp-eye" in css  # кнопка показа пароля


def test_admin_page_served_with_login_screen() -> None:
    client = TestClient(create_app())
    resp = client.get("/admin.html")
    assert resp.status_code == 200
    body = resp.text
    # В статике лежит только экран входа: разделы кабинета и их данные рисуются
    # после авторизации, уже в браузере. Поэтому проверяем вход, а поведение
    # разделов — прогоном в браузере (§7).
    assert "Почта или Telegram ID" in body  # вход по паролю
    assert "номер в Telegram" not in body  # подпись читали как «номер телефона»
    assert "Как получить логин и пароль" in body  # подсказка у формы
    assert "Забыли пароль?" in body
    assert "Пароль" in body
    assert "/set_password" in body  # подсказка, где взять пароль
    assert "панель управления" in body.lower()


def test_operator_login_lives_in_the_login_window() -> None:
    """Одна кнопка «Войти» на всех: вход администратора внутри окна, не в подвале."""
    client = TestClient(create_app())
    body = client.get("/").text
    head, footer = body.split("<footer", 1)
    assert 'href="/admin.html"' not in head
    footer, modal = footer.split("</footer>", 1)
    assert "администратор" not in footer.lower()
    assert "Вход для администратора" in modal


def test_instruction_explains_where_to_get_keys() -> None:
    """Письмо клиенту обещает, что в личном кабинете написано, где взять ключи."""
    client = TestClient(create_app())
    keys = client.get("/instrukciya-vk-cabinet.html").text.split('id="klyuchi"', 1)[1]
    for phrase in ("client_id", "client_secret", "Доступ к API", "10 минут"):
        assert phrase in keys, phrase


def test_upload_errors_all_have_plain_texts() -> None:
    """У каждого отказа загрузки есть понятный текст, а ограничения в браузере те же."""
    from services import materials

    web = (_OUT.parent / "lib/materialFiles.ts").read_text(encoding="utf-8")
    sources = "".join(
        (_OUT.parent.parent / name).read_text(encoding="utf-8")
        for name in ("services/materials.py", "core/api/v1/materials.py")
    )
    codes = set(re.findall(r'MaterialError\(\s*"(\w+)"', sources))
    assert len(codes) > 8
    for code in codes:
        assert f"{code}:" in web, code
    assert f"MAX_PHOTO_BYTES = {materials.MAX_PHOTO_BYTES // 2**20} * MB" in web
    assert f"MAX_VIDEO_BYTES = {materials.MAX_VIDEO_BYTES // 2**20} * MB" in web
    assert f"MAX_BRIEF_FILES = {materials.MAX_BRIEF_FILES}" in web


def test_admin_page_never_ships_a_token_field_value() -> None:
    """Токен кабинета вводится, но не выводится: в разметке его быть не должно.

    Проверка грубая по построению — именно поэтому и полезная: если кто-то
    добавит показ токена в списке, тест это заметит.
    """
    client = TestClient(create_app())
    body = client.get("/admin.html").text
    assert "access_token=" not in body
    assert "token_encrypted" not in body


_BRIEF_PAGES = {
    "individual": "/brief-individual.html",
    "community": "/brief-community.html",
}


def test_brief_forms_mark_email_and_phone_required() -> None:
    client = TestClient(create_app())
    for form in _BRIEF_PAGES.values():
        body = client.get(form).text
        assert "Почта" in body
        assert "Телефон / WhatsApp" in body
        # Звёздочка обязательности — отдельный span, скрытый от скринридера
        # (обязательность ему сообщает атрибут required на самом поле).
        assert 'class="bf-req" aria-hidden="true"> *</span>' in body
        assert "required" in body


def test_brief_forms_cover_every_canonical_field() -> None:
    """Форма обязана собирать ВСЕ поля канонической карты варианта.

    Расхождение формы и `services/brief_fields.py` — это молчаливая потеря
    данных: поле есть в карточке оператора и в нумерации правок `номер.значение`,
    но клиенту его никто не показал, поэтому оно всегда пустое.
    """
    from services.brief_fields import fields_for

    client = TestClient(create_app())
    for variant, page in _BRIEF_PAGES.items():
        body = client.get(page).text
        missing = [f.key for f in fields_for(variant) if f'name="{f.key}"' not in body]
        assert not missing, f"{variant}: в форме нет полей {missing}"


def test_brief_inputs_are_styled_regardless_of_type_attribute() -> None:
    """Поля ввода нельзя стилизовать только через `[type=...]`.

    Поля возраста рендерятся без атрибута `type` (браузер считает их текстовыми
    по умолчанию), поэтому селектор вида `input[type="text"]` на них не
    срабатывает и поле остаётся без стилей. Такая поломка не роняет ни сборку,
    ни разметку — видна только глазами, поэтому проверяется здесь.
    """
    client = TestClient(create_app())
    for page in _BRIEF_PAGES.values():
        css = page_css(client, page)
        # Селектор по элементу с исключением переключателей (минификатор
        # выкидывает кавычки внутри атрибута, поэтому проверяем обе формы).
        # Поля стилизуются селектором по элементу, без опоры на атрибут type.
        assert ".bf input" in css
        assert "[type=text]" not in css and '[type="text"]' not in css
        # Диапазон возраста — собственная сетка, а не растянутые на всю строку поля.
        assert ".bf-age" in css


def _goal_tab_buttons(body: str) -> list[str]:
    """Все `<button role="tab">…</button>` целиком (открывающий тег + текст)."""
    return re.findall(r'<button[^>]*role="tab"[^>]*>.*?</button>', body, re.DOTALL)


def test_brief_forms_show_five_goal_tabs_all_unlocked() -> None:
    """Обе формы брифа задают вопрос вкладками: сначала цель, потом площадка внутри неё.

    Раньше был один вопрос «Куда привлекаем подписчиков?» на все 15 площадок сразу —
    половина из них (лид-форма, сообщения) подписчиков не привлекает. Пять вкладок,
    порядок и подписи — требование §1 спеки 2026-08-23-brief-goal-tabs-design.md.

    Доступность вкладки — общее правило, а не список исключений по имени цели:
    вкладка заблокирована, если ни одна площадка внутри неё ещё не прошла боевую
    проверку (`web/lib/briefGoals.ts::isGoalTabEnabled`). До 2026-08-24 «Заявка через
    Senler» была единственной полностью заблокированной вкладкой — её единственная
    площадка ещё не прошла боевой прогон. Прогон проведён 2026-08-24
    (`integrations.vk_surfaces.VK_SENLER.verified=True`), и по тому же общему
    правилу вкладка открылась сама, без спецкейса по имени. Теперь у каждой из
    пяти целей есть хотя бы одна доступная площадка, поэтому ни одна вкладка не
    заблокирована — то же правило продолжает работать на уровне отдельной площадки:
    «Вовлечение в готовый объект» держит «клип» заблокированным, но вкладка
    остаётся открытой, потому что остальные четыре площадки доступны
    (`test_engagement_panel_keeps_the_clip_surface_locked` ниже).
    """
    client = TestClient(create_app())
    for page in _BRIEF_PAGES.values():
        body = client.get(page).text
        tabs = _goal_tab_buttons(body)
        assert len(tabs) == 5, f"{page}: ожидалось 5 вкладок цели, получено {len(tabs)}"

        labels = [
            "Подписчики",
            "Вовлечение в готовый объект",
            "Сообщения сообществу",
            "Заявки — лид-форма",
            "Заявка через Senler",
        ]
        for tab, label in zip(tabs, labels, strict=True):
            assert label in tab, f"{page}: вкладка {label!r} не найдена по порядку"

        by_label = dict(zip(labels, tabs, strict=True))
        for label in labels:
            assert "disabled" not in by_label[label], (
                f"{page}: вкладка {label!r} не должна быть заблокирована — у цели есть "
                "доступная площадка"
            )
            assert 'class="bf-choice__soon"' not in by_label[label], (
                f"{page}: открытая вкладка {label!r} не должна быть помечена «скоро»"
            )


def test_senler_panel_auto_selects_its_only_surface() -> None:
    """Внутри вкладки «Заявка через Senler» — одна площадка, и теперь она доступна.

    Собственный боевой прогон под именем Senler проведён 2026-08-24
    (`integrations.vk_surfaces.VK_SENLER.verified=True`). Панель с единственной
    доступной площадкой не рендерит радио-выбор вовсе (`BriefGoalSurface.tsx`,
    `soleSurface`) — площадка подставляется автоматически скрытым полем, клиенту
    нечего выбирать. Регрессия на прежнее поведение: до прогона здесь была ровно
    одна заблокированная радиокнопка с пометкой «скоро».
    """
    client = TestClient(create_app())
    for page in _BRIEF_PAGES.values():
        body = client.get(page).text
        panel = _goal_panel_html(body, "senler")
        radios = re.findall(r'<input type="radio"[^>]*name="target_type"[^>]*>', panel)
        assert radios == [], f"{page}: единственная доступная площадка не должна быть радио"
        assert 'class="bf-choice__soon"' not in panel, (
            f"{page}: доступная площадка Senler не должна быть помечена «скоро»"
        )
        hidden = re.findall(r'<input type="hidden"[^>]*name="target_type"[^>]*>', panel)
        assert len(hidden) == 1, f"{page}: площадка Senler обязана подставляться автоматически"
        assert "заявка через senler" in hidden[0], f"{page}: не то значение подставлено"
        assert "Заявка через Senler" in panel, f"{page}: название площадки должно быть видно"


def test_engagement_panel_keeps_the_clip_surface_locked() -> None:
    """«Клип ВКонтакте» — единственная всё ещё непроверенная площадка каталога.

    Внутри вкладки «Вовлечение в готовый объект» пять площадок (не одна, поэтому
    авто-подстановка `soleSurface` здесь не срабатывает и рендерится обычный
    список радиокнопок): клип ждёт настоящей ссылки, доступной кабинету, и
    остаётся заблокированным, а остальные четыре — доступны. Та же проверка
    правила «заблокирована площадка, а не вся вкладка», что раньше стояла на
    примере Senler (`test_senler_panel_auto_selects_its_only_surface` выше),
    здесь — на клипе, единственной площадке, которая правило всё ещё демонстрирует.
    """
    client = TestClient(create_app())
    for page in _BRIEF_PAGES.values():
        body = client.get(page).text
        panel = _goal_panel_html(body, "engagement")
        radios = re.findall(r'<input type="radio"[^>]*name="target_type"[^>]*>', panel)
        assert len(radios) == 5, f"{page}: у цели «вовлечение» должно быть 5 площадок"

        locked = [radio for radio in radios if "disabled" in radio]
        assert len(locked) == 1, f"{page}: заблокирована должна быть ровно одна площадка"
        assert 'value="клип"' in locked[0], f"{page}: заблокированной обязана быть площадка клипа"
        assert 'class="bf-choice__soon"' in panel, "заблокированная площадка помечена «скоро»"

        # У самой вкладки «Вовлечение» правило про доступность живёт на кнопке
        # role="tab" (test_brief_forms_show_five_goal_tabs_all_unlocked), а не на
        # атрибутах этого <fieldset> — те переключаются активностью вкладки в UI
        # (hidden/disabled = !isActive), не наличием доступной площадки внутри.
        tab = next(t for t in _goal_tab_buttons(body) if "Вовлечение в готовый объект" in t)
        assert "disabled" not in tab, f"{page}: вкладка «Вовлечение» не должна быть заблокирована"


def _goal_panel_html(body: str, key: str) -> str:
    """Разметка одной панели вкладки: `<fieldset id="goal-panel-{key}" …>…</fieldset>`.

    Панели всех вкладок смонтированы одновременно (`BriefGoalSurface` прячет
    неактивные через `hidden`/`disabled` на `<fieldset>`, а не убирает из DOM) —
    поэтому по всему `body` искать площадки одной цели нельзя, только внутри её
    собственного `<fieldset>`.
    """
    match = re.search(rf'<fieldset id="goal-panel-{key}"[^>]*>(.*?)</fieldset>', body, re.DOTALL)
    assert match, f"панель вкладки {key!r} не найдена"
    return match.group(0)


def test_brief_forms_default_tab_shows_subscription_surfaces() -> None:
    """Вкладка по умолчанию (Подписчики) отрисована на сервере со всеми площадками,
    видимой (без атрибута `hidden` на своём `<fieldset>`).

    Остальные вкладки тоже присутствуют в статике (панели вкладок смонтированы
    разом, см. `BriefGoalSurface`), но со своим `hidden`/`disabled` — их площадки
    здесь не считаются, чтобы тест не путал «есть в DOM» с «видно и доступно
    для отправки».
    """
    client = TestClient(create_app())
    for page in _BRIEF_PAGES.values():
        body = client.get(page).text
        panel = _goal_panel_html(body, "subscription")
        opening_tag = panel.split(">", 1)[0]
        assert "hidden" not in opening_tag, (
            f"{page}: вкладка «Подписчики» должна быть видимой по умолчанию"
        )
        radios = re.findall(r'<input type="radio"[^>]*name="target_type"[^>]*>', panel)
        assert len(radios) == 8, f"{page}: у цели «подписчики» должно быть 8 площадок"
        assert all("disabled" not in radio for radio in radios), (
            f"{page}: все восемь площадок подписки уже проверены боем"
        )

        engagement_panel = _goal_panel_html(body, "engagement")
        assert "hidden" in engagement_panel.split(">", 1)[0], (
            f"{page}: неактивная вкладка «Вовлечение» должна быть скрыта"
        )


def test_community_brief_goal_field_follows_active_tab() -> None:
    """Декоративное поле `goal` (services/brief_fields.py) заполняется вкладкой само.

    Сервер его не читает (цель выводится из target_type,
    services.goals.goal_for_target_type), но оператор видит в карточке брифа
    то же название цели, что видел клиент — а не пустое поле или отдельный,
    независимо выбираемый вопрос, как было раньше.
    """
    client = TestClient(create_app())
    body = client.get(_BRIEF_PAGES["community"]).text
    goal_input = re.search(r'<input[^>]*name="goal"[^>]*>', body)
    assert goal_input, "скрытое поле goal не найдено"
    assert 'value="Подписчики"' in goal_input.group(0)


def test_individual_brief_has_no_goal_field() -> None:
    """У физлица в канонической карте (services/brief_fields.py) поля `goal` нет —
    добавлять его нельзя: сдвинет нумерацию правок `номер.значение`."""
    client = TestClient(create_app())
    body = client.get(_BRIEF_PAGES["individual"]).text
    assert 'name="goal"' not in body


def test_object_url_copy_matches_default_subscription_tab() -> None:
    """Подсказка поля «ссылка на объект» — своя для цели (требование §4 спеки).

    На сервере отрисована вкладка по умолчанию (Подписчики) — её текст и
    проверяется; тексты остальных целей закреплены тестом на сверку каталогов
    (tests/test_brief_goal_tabs.py), не сборкой статики.
    """
    client = TestClient(create_app())
    for page in _BRIEF_PAGES.values():
        body = client.get(page).text
        assert "Ссылка на сообщество или страницу, куда привлекаем подписчиков" in body


def test_goal_tabs_are_keyboard_and_screen_reader_operable() -> None:
    """Вкладки — доступны с клавиатуры (роль tab/tablist) и понятны без цвета.

    `aria-selected` — не декоративный атрибут: без role="tablist"/"tab" скринридер
    не объявит группу вкладок вообще. Активная вкладка также отличается не только
    цветом — стиль `.bf-goal-tab.is-active` меняет начертание (см. brief.css).
    """
    client = TestClient(create_app())
    for page in _BRIEF_PAGES.values():
        body = client.get(page).text
        assert 'role="tablist"' in body
        assert body.count('role="tab"') == 5
        assert 'aria-selected="true"' in body
        assert 'aria-selected="false"' in body
    css = page_css(client, _BRIEF_PAGES["community"])
    assert ".bf-goal-tab" in css
    assert ".bf-goal-tab.is-active" in css or ".bf-goal-tab.is-active," in css


def test_extensionless_path_serves_html_file() -> None:
    # Статический экспорт Next кладёт роут /instrukciya-vk-cabinet в файл
    # instrukciya-vk-cabinet.html. Разосланные ссылки ведут на путь с .html,
    # внутренняя навигация Next — на путь без него; оба обязаны отдавать одно.
    client = TestClient(create_app())
    with_ext = client.get("/instrukciya-vk-cabinet.html")
    without_ext = client.get("/instrukciya-vk-cabinet")
    assert without_ext.status_code == 200
    assert without_ext.text == with_ext.text


def test_unknown_extensionless_path_is_not_found() -> None:
    client = TestClient(create_app())
    assert client.get("/no-such-page").status_code == 404


def test_tour_hints_point_to_existing_elements() -> None:
    """Подсказка на пропавший элемент молча пропускается, поэтому опечатку ловим здесь."""
    web = Path(__file__).parent.parent / "web"
    hints = (web / "components/tour/hints.ts").read_text(encoding="utf-8")
    targets = set(re.findall(r'target: "([^"]+)"', hints))
    assert len(targets) > 40
    code = "\n".join(
        path.read_text(encoding="utf-8")
        for folder in ("app", "components")
        for path in (web / folder).rglob("*.tsx")
    )
    known = set(re.findall(r'(?:data-tour|tour)="([^"]+)"', code))
    # Пункты меню собираются из названия раздела: `nav-${item.screen}`.
    shell = (web / "components/admin/AdminShell.tsx").read_text(encoding="utf-8")
    known |= {f"nav-{name}" for name in re.findall(r'screen: "(\w+)"', shell)}
    client = (web / "components/client/CabinetApp.tsx").read_text(encoding="utf-8")
    known |= {f"client-nav-{name}" for name in re.findall(r'\{ id: "(\w+)"', client)}
    assert targets <= known, targets - known


def test_price_and_specialist_are_on_the_site() -> None:
    """Цена и опыт одинаковы на всех страницах, портрет отдаётся."""
    client = TestClient(create_app())
    for page in ("/", "/uslugi", "/kak-rabotaem"):
        assert "от 40\u00a0000\u00a0₽" in client.get(page).text, page
    for page in ("/", "/ob-agentstve"):
        text = client.get(page).text
        assert "Более 8 лет в таргете" in text, page
        assert 'src="/anastasia-zhuk.webp"' in text, page
    assert client.get("/anastasia-zhuk.webp").status_code == 200
