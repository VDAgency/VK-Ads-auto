// Адресация разделов через `location.hash`: сборка статическая (`output: "export"`),
// отдельных страниц под разделы нет, а `/admin.html?token=...` уже разослан людям.
// Благодаря hash работает «назад» в браузере и ссылкой можно поделиться.

export type Screen = "overview" | "clients" | "ads" | "analytics" | "settings" | "help";

export const CLIENT_TABS = ["brief", "connection", "materials", "ads", "data"] as const;
export type ClientTab = (typeof CLIENT_TABS)[number];

export const SETTINGS_TABS = ["access", "connection", "accounts", "channels"] as const;
export type SettingsTab = (typeof SETTINGS_TABS)[number];

export type Route = { screen: Screen; page: Page; filter: URLSearchParams };

export type Page =
  | { name: "overview" }
  | { name: "clients" }
  | { name: "client"; id: number; tab: ClientTab }
  | { name: "briefs" }
  | { name: "launch"; id: number }
  | { name: "campaigns" }
  | { name: "campaign"; id: number }
  | { name: "analytics" }
  | { name: "settings"; tab: SettingsTab }
  | { name: "help" };

/** `{status: "archived", page: 2}` → `?status=archived&page=2`; пустые значения выпадают. */
function query(values: Record<string, string | number | null | undefined>): string {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(values)) {
    if (value != null && value !== "") params.set(key, String(value));
  }
  const text = params.toString();
  return text ? `?${text}` : "";
}

type Filter = Record<string, string | number | null | undefined>;

/** Единственное место, где живёт формат адресов. */
export const routeHash = {
  overview: () => "#/overview",
  clients: (filter: Filter = {}) => `#/clients${query(filter)}`,
  client: (id: number, tab: ClientTab = "brief") =>
    tab === "brief" ? `#/clients/${id}` : `#/clients/${id}/${tab}`,
  briefs: (filter: Filter = {}) => `#/briefs${query(filter)}`,
  launch: (briefId: number, filter: Filter = {}) => `#/briefs/${briefId}${query(filter)}`,
  campaigns: (filter: Filter = {}) => `#/campaigns${query(filter)}`,
  campaign: (id: number) => `#/campaigns/${id}`,
  analytics: (filter: Filter = {}) => `#/analytics${query(filter)}`,
  settings: (tab: SettingsTab = "access") =>
    tab === "access" ? "#/settings" : `#/settings/${tab}`,
  help: () => "#/help",
};

function parseId(raw: string | undefined): number | null {
  const id = Number(raw);
  return raw && Number.isInteger(id) && id > 0 ? id : null;
}

function oneOf<T extends string>(raw: string | undefined, known: readonly T[]): T {
  return known.find((item) => item === raw) ?? known[0];
}

export function parseRoute(hash: string): Route {
  const [path, search = ""] = hash.replace(/^#\/?/, "").split("?");
  const [section, sub, tab] = path.split("/").filter(Boolean);
  const id = parseId(sub);
  const filter = new URLSearchParams(search);
  const route = (screen: Screen, page: Page): Route => ({ screen, page, filter });

  switch (section) {
    case "clients":
      return id == null
        ? route("clients", { name: "clients" })
        : route("clients", { name: "client", id, tab: oneOf(tab, CLIENT_TABS) });
    case "briefs":
      return id == null
        ? route("clients", { name: "briefs" })
        : route("ads", { name: "launch", id });
    case "campaigns":
      return id == null
        ? route("ads", { name: "campaigns" })
        : route("ads", { name: "campaign", id });
    case "analytics":
      return route("analytics", { name: "analytics" });
    case "settings":
      return route("settings", { name: "settings", tab: oneOf(sub, SETTINGS_TABS) });
    // Прежний адрес раздела «Кабинеты и каналы»: мог остаться в закладках.
    case "channels":
      return route("settings", { name: "settings", tab: "accounts" });
    case "help":
      return route("help", { name: "help" });
    default:
      return route("overview", { name: "overview" });
  }
}
