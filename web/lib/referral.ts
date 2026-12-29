/**
 * Код реферальной ссылки (`/?ref=…`). Человек открывает по ней главную, а анкету
 * заполняет на другой странице — поэтому код запоминаем до отправки анкеты.
 */
const KEY = "vk-ads-auto:ref";

function refFromUrl(): string | null {
  return new URLSearchParams(location.search).get("ref") || null;
}

/** Запомнить код из адреса, если он там есть. Новая ссылка заменяет прежнюю. */
export function rememberRefCode(): void {
  const code = refFromUrl();
  if (!code) return;
  try {
    localStorage.setItem(KEY, code);
  } catch {
    // Хранилище недоступно — сработает код из адреса самой анкеты.
  }
}

/** Код для отправки анкеты: из адреса, иначе запомненный. */
export function currentRefCode(): string | null {
  const code = refFromUrl();
  if (code) return code;
  try {
    return localStorage.getItem(KEY);
  } catch {
    return null;
  }
}

/** Анкета отправлена — код использован. */
export function forgetRefCode(): void {
  try {
    localStorage.removeItem(KEY);
  } catch {
    // см. rememberRefCode
  }
}
