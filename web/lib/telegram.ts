// Мини-приложение Telegram без внешнего скрипта: CSP разрешает только свои скрипты.
// Приложение Telegram само добавляет в окно `TelegramWebviewProxy`, команды идут через него.

type WebviewProxy = { postEvent: (event: string, data: string) => void };

function webviewProxy(): WebviewProxy | null {
  return (window as { TelegramWebviewProxy?: WebviewProxy }).TelegramWebviewProxy ?? null;
}

/** Страница открыта внутри Telegram. */
export function insideTelegram(): boolean {
  return webviewProxy() !== null;
}

function post(event: string, data: Record<string, string> = {}): void {
  webviewProxy()?.postEvent(event, JSON.stringify(data));
}

/** Убрать заставку Telegram и развернуть окно на весь экран. */
export function announceReady(): void {
  post("web_app_ready");
  post("web_app_expand");
}

/**
 * Открыть ссылку за пределами мини-приложения: чат в самом Telegram, остальное в обычном
 * браузере. `false` — мы не в Telegram, пусть сработает обычная ссылка.
 */
export function openOutside(href: string): boolean {
  if (!insideTelegram()) return false;
  const url = new URL(href, location.href);
  if (url.hostname === "t.me") {
    post("web_app_open_tg_link", { path_full: url.pathname + url.search });
  } else {
    post("web_app_open_link", { url: url.href });
  }
  return true;
}
