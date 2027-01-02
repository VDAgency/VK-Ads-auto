/**
 * Пропуск из ссылки в письме. Cookie по ней не выдаётся, поэтому он нужен каждому запросу.
 * В адресе не остаётся: оттуда он попал бы в историю, закладки и чужие ссылки. Живёт в
 * памяти и в `sessionStorage`, чтобы пережить обновление страницы.
 */
const KEY = "vk-ads-auto:link-token";
let memory: string | null = null;

/** Забрать пропуск из адреса, если он там есть. Звать до первого запроса страницы. */
export function takeLinkToken(): string | null {
  const params = new URLSearchParams(location.search);
  const fromAddress = params.get("token");
  if (fromAddress !== null) {
    params.delete("token");
    const query = params.toString();
    history.replaceState(null, "", location.pathname + (query ? `?${query}` : "") + location.hash);
    memory = fromAddress;
    try {
      sessionStorage.setItem(KEY, fromAddress);
    } catch {
      // Хранилище закрыто: пропуск доживёт до обновления страницы.
    }
  }
  return linkToken();
}

export function linkToken(): string | null {
  if (memory) return memory;
  try {
    return sessionStorage.getItem(KEY) || null;
  } catch {
    return null;
  }
}

/** Вышли, вошли по паролю, задали пароль или ядро пропуск не приняло. */
export function forgetLinkToken(): void {
  memory = null;
  try {
    sessionStorage.removeItem(KEY);
  } catch {
    // см. takeLinkToken
  }
}
