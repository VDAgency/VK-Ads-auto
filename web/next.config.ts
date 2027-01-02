import type { NextConfig } from "next";

import { join } from "node:path";

import { assertLegalConfig, legalPublished } from "./lib/legal";
import { clarifyMarkers } from "./lib/legalDrafts";

assertLegalConfig(process.env, clarifyMarkers(join(process.cwd(), "app")));

const nextConfig: NextConfig = {
  // Статический экспорт: в проде нет Node-процесса. Ядро (FastAPI) отдаёт готовые
  // файлы из web/out ровно так же, как раньше отдавало web/static.
  output: "export",

  // НЕ включать trailingSlash. При false роут /cabinet экспортируется в файл
  // out/cabinet.html — это сохраняет уже разосланные клиентам ссылки вида
  // /cabinet.html?token=... (magic-link из писем и Telegram) и /brief-*.html?t=...
  // При true получилось бы out/cabinet/index.html, и все живые ссылки перестали
  // бы открываться.
  trailingSlash: false,

  // Страницы документов лежат в `page.legal.tsx`. Пока SITE_LEGAL_PUBLISHED выключен,
  // Next не считает такой файл страницей: ни адреса, ни текста в сборке нет.
  pageExtensions: legalPublished() ? ["legal.tsx", "tsx", "ts"] : ["tsx", "ts"],

  // next/image требует рантайм-оптимизатор, которого при статическом экспорте нет.
  images: { unoptimized: true },
};

export default nextConfig;
