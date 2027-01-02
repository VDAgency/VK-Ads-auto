// Числа, даты и размеры для панели.

const RU = "ru-RU";

export function formatNumber(value: number): string {
  return Math.round(value).toLocaleString(RU);
}

/** Копейки нужны только маленьким суммам: «12,40 ₽», но «12 400 ₽». */
export function formatRub(value: number): string {
  const digits = Math.abs(value) < 100 && !Number.isInteger(value) ? 2 : 0;
  return `${value.toLocaleString(RU, { minimumFractionDigits: digits, maximumFractionDigits: digits })} ₽`;
}

/** Остаток приходит из ядра строкой. */
export function formatBalance(value: string | null): string {
  const amount = value == null || value === "" ? NaN : Number(value);
  return Number.isNaN(amount) ? "неизвестен" : formatRub(amount);
}

export function formatPercent(value: number): string {
  return `${value.toLocaleString(RU, { maximumFractionDigits: 2 })}%`;
}

/** `2027-01-09` → `09.01.2027`. Через `Date` нельзя: он сдвинул бы день по часовому поясу. */
export function formatDay(day: string): string {
  return day.slice(0, 10).split("-").reverse().join(".");
}

/** `2027-01-09` → `09.01`. */
export function formatShortDay(day: string): string {
  return formatDay(day).slice(0, 5);
}

export function formatDateTime(iso: string): string {
  return new Date(iso).toLocaleString(RU, {
    day: "numeric",
    month: "long",
    hour: "2-digit",
    minute: "2-digit",
  });
}

/** «1 день», «3 дня», «11 дней». */
export function plural(count: number, one: string, few: string, many: string): string {
  const mod10 = count % 10;
  const mod100 = count % 100;
  const word =
    mod10 === 1 && mod100 !== 11
      ? one
      : mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)
        ? few
        : many;
  return `${formatNumber(count)} ${word}`;
}

export function formatFileSize(bytes: number): string {
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} КБ`;
  return `${(bytes / (1024 * 1024)).toLocaleString(RU, { maximumFractionDigits: 1 })} МБ`;
}
