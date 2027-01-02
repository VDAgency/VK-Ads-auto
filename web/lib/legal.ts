/**
 * Данные исполнителя и публикация документов.
 *
 * Репозиторий публичный, поэтому имя, ИНН, ОГРНИП и адрес не лежат в коде: их
 * передают переменными сборки (см. Dockerfile и .env.example).
 *
 * `SITE_LEGAL_PUBLISHED` решает всё сразу. Выключен: страниц документов нет в
 * сборке (см. `pageExtensions` в next.config.ts), ссылок и данных исполнителя нет.
 * Тот же флаг читает ядро (`Settings.site_legal_published`).
 */
export type LegalEntity = { name: string; inn: string; ogrnip: string; address: string };

type Env = Record<string, string | undefined>;

const ENTITY_VARS = {
  name: "LEGAL_ENTITY_NAME",
  inn: "LEGAL_ENTITY_INN",
  ogrnip: "LEGAL_ENTITY_OGRNIP",
  address: "LEGAL_ENTITY_ADDRESS",
} as const;

/** Версия текстов документов. Поменяли текст: поменяйте дату. */
export const LEGAL_DOCS_VERSION = "2027-01-02";

export const LEGAL_PAGES = [
  { href: "/politika", label: "Политика обработки персональных данных" },
  { href: "/soglasie", label: "Согласие на обработку персональных данных" },
  { href: "/oferta", label: "Оферта" },
  { href: "/vozvrat", label: "Отказ и возврат" },
];

/** Значения «да» те же, что понимает pydantic в ядре: флаг документов один на двоих. */
export function envFlag(value: string | undefined): boolean {
  return ["true", "1", "yes", "y", "on", "t"].includes((value ?? "").trim().toLowerCase());
}

export function legalPublished(env: Env = process.env): boolean {
  return envFlag(env.SITE_LEGAL_PUBLISHED);
}

/**
 * Просмотр черновиков на своей машине: сборка проходит с пометками «уточнить», но
 * документы закрыты от поиска. В Dockerfile переменной нет намеренно, чтобы
 * черновик не уехал на сервер.
 */
export function legalPreview(env: Env = process.env): boolean {
  return envFlag(env.SITE_LEGAL_PREVIEW);
}

/**
 * Остановить сборку, если документы включены, а публиковать их рано: не хватает
 * данных исполнителя или в текстах остались пометки `markers` (lib/legalDrafts.ts).
 */
export function assertLegalConfig(env: Env = process.env, markers: string[] = []): void {
  if (!legalPublished(env)) return;
  const missing = Object.values(ENTITY_VARS).filter((name) => !env[name]?.trim());
  if (missing.length > 0) {
    throw new Error(
      `SITE_LEGAL_PUBLISHED включён, но не заданы: ${missing.join(", ")}. ` +
        "Заполните их в .env или выключите SITE_LEGAL_PUBLISHED.",
    );
  }
  if (markers.length > 0 && !legalPreview(env)) {
    throw new Error(
      `SITE_LEGAL_PUBLISHED включён, но в документах осталось уточнить (${markers.length}):\n` +
        markers.map((marker) => `- ${marker}`).join("\n") +
        "\nДопишите документы. Посмотреть черновики у себя: SITE_LEGAL_PREVIEW=true.",
    );
  }
}

/** Данные исполнителя или null, пока документы не опубликованы. */
export function legalEntity(env: Env = process.env): LegalEntity | null {
  if (!legalPublished(env)) return null;
  assertLegalConfig(env);
  const value = (key: keyof typeof ENTITY_VARS) => (env[ENTITY_VARS[key]] ?? "").trim();
  return {
    name: value("name"),
    inn: value("inn"),
    ogrnip: value("ogrnip"),
    address: value("address"),
  };
}
