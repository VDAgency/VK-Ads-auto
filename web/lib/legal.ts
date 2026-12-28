/**
 * Исполнитель услуги для подвала лендинга.
 *
 * Репозиторий публичный, поэтому имя и ИНН не лежат в коде: их передают
 * переменными сборки (см. Dockerfile и .env.example). Не задана хотя бы одна —
 * строки в подвале нет: половина реквизитов хуже, чем их отсутствие.
 */
export type LegalEntity = { name: string; inn: string };

export function legalEntity(
  env: Record<string, string | undefined> = process.env,
): LegalEntity | null {
  const name = env.LEGAL_ENTITY_NAME?.trim();
  const inn = env.LEGAL_ENTITY_INN?.trim();
  return name && inn ? { name, inn } : null;
}
