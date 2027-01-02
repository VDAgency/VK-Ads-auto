"use client";

import {
  isHealthBad,
  type AdAccount,
  type BriefAllItem,
  type BriefListItem,
  type CampaignRow,
  type ClientRow,
  type Overview,
  type Paged,
} from "@/lib/adminApi";
import { plural } from "@/lib/adminFormat";
import { routeHash } from "@/lib/adminRoute";
import { useAdminResource, type Loadable } from "@/lib/useAdminResource";

import { Badge, type BadgeTone } from "../ui/Badge";
import { EmptyState } from "../ui/EmptyState";
import { ErrorState } from "../ui/ErrorState";
import { Row } from "../ui/Row";
import { SkeletonRows, SkeletonTiles } from "../ui/Skeleton";

/** С какого дня молчание клиента считается поводом напомнить. */
const REMIND_AFTER_DAYS = 3;

type Todo = {
  key: string;
  title: string;
  detail: string;
  tone: BadgeTone;
  badge: string;
  action: string;
  href: string;
};

type Sources = {
  briefs: BriefAllItem[];
  pending: BriefListItem[];
  campaigns: CampaignRow[];
  accounts: AdAccount[];
  clients: ClientRow[];
  /** Создание в VK включено: иначе предлагать его бесполезно. */
  vkEnabled: boolean;
};

/** Дела в порядке срочности: что сломалось, что ждёт решения, что готово к запуску, кому напомнить. */
function buildTodos({ briefs, pending, campaigns, accounts, clients, vkEnabled }: Sources): Todo[] {
  const active = new Map(clients.map((client) => [client.id, client]));
  const broken: Todo[] = [];
  const decide: Todo[] = [];
  const ready: Todo[] = [];
  const remind: Todo[] = [];

  // Неудачная попытка перестаёт быть делом, как только по анкете создали другую кампанию.
  const succeeded = new Set(
    campaigns.filter((item) => item.in_vk && item.status !== "failed").map((item) => item.brief_id),
  );
  const failedBriefs = new Set<number>();

  for (const campaign of campaigns) {
    if (campaign.client_id != null && !active.has(campaign.client_id)) continue;
    const who = campaign.client_name || "Клиент без имени";
    if (
      campaign.status === "failed" &&
      !succeeded.has(campaign.brief_id) &&
      !failedBriefs.has(campaign.brief_id)
    ) {
      failedBriefs.add(campaign.brief_id);
      broken.push({
        key: `failed-${campaign.id}`,
        title: who,
        detail: `Кампания №${campaign.id} не создалась`,
        tone: "danger",
        badge: "Ошибка",
        action: "Создать заново",
        href: routeHash.launch(campaign.brief_id),
      });
    }
    if (campaign.status === "prepared" && !campaign.in_vk) {
      if (vkEnabled && !succeeded.has(campaign.brief_id) && !failedBriefs.has(campaign.brief_id)) {
        failedBriefs.add(campaign.brief_id);
        broken.push({
          key: `draft-${campaign.id}`,
          title: who,
          detail: `Кампания №${campaign.id} подготовлена, но в VK не создана`,
          tone: "warn",
          badge: "Не в VK",
          action: "Создать в VK",
          href: routeHash.launch(campaign.brief_id),
        });
      }
    } else if (campaign.status === "prepared") {
      ready.push({
        key: `prepared-${campaign.id}`,
        title: who,
        detail: `Кампания №${campaign.id} создана, показы ещё выключены`,
        tone: "accent",
        badge: "Готово",
        action: "Включить показы",
        href: routeHash.campaign(campaign.id),
      });
    }
  }

  for (const account of accounts) {
    if (!isHealthBad(account.health)) continue;
    const client = account.client_id == null ? undefined : active.get(account.client_id);
    if (account.client_id != null && !client) continue;
    broken.push({
      key: `account-${account.id}`,
      title: client?.display_name ?? account.title,
      detail:
        account.health === "unauthorized"
          ? "Доступ к рекламному кабинету перестал работать"
          : "VK не ответил, когда мы проверяли рекламный кабинет",
      tone: account.health === "unauthorized" ? "danger" : "warn",
      badge: account.health === "unauthorized" ? "Нет доступа" : "Проверить",
      action: "Открыть подключение",
      href: client ? routeHash.client(client.id, "connection") : routeHash.settings("accounts"),
    });
  }

  for (const client of clients) {
    if (client.connection_state === "review") {
      decide.push({
        key: `review-${client.id}`,
        title: client.display_name,
        detail: "Пришли ключи от рекламного кабинета, нужно проверить, что он тот самый",
        tone: "warn",
        badge: "Ключи",
        action: "Проверить ключи",
        href: routeHash.client(client.id, "connection"),
      });
    }
    if (client.possible_duplicate_of_id != null) {
      decide.push({
        key: `duplicate-${client.id}`,
        title: client.display_name,
        detail: "Похоже, этот клиент уже есть в списке",
        tone: "warn",
        badge: "Дубль?",
        action: "Сравнить",
        href: routeHash.client(client.id),
      });
    }
  }

  // Дело — только последняя анкета клиента и только если по ней ещё ничего не создано.
  const started = new Set(campaigns.map((campaign) => campaign.brief_id));
  const seen = new Set<number>();
  for (const brief of [...briefs].sort((a, b) => b.created_at.localeCompare(a.created_at))) {
    if (brief.client_id == null || seen.has(brief.client_id)) continue;
    seen.add(brief.client_id);
    const client = active.get(brief.client_id);
    if (!client || started.has(brief.brief_id)) continue;
    if (client.connection_state === "connected") {
      ready.push({
        key: `create-${brief.brief_id}`,
        title: client.display_name,
        detail: "Анкета есть, рекламный кабинет подключён",
        tone: "accent",
        badge: "Готово",
        action: "Создать кампанию",
        href: routeHash.launch(brief.brief_id),
      });
    } else if (client.connection_state === "not_started") {
      decide.push({
        key: `connect-${brief.brief_id}`,
        title: client.display_name,
        detail: "Пришла анкета, рекламный кабинет ещё не подключён",
        tone: "warn",
        badge: "Новая анкета",
        action: "Подключить",
        href: routeHash.client(client.id, "connection"),
      });
    }
  }

  for (const invite of pending) {
    if (invite.waiting_days < REMIND_AFTER_DAYS) continue;
    remind.push({
      key: `pending-${invite.contact}-${invite.variant}`,
      title: invite.contact_name || invite.contact,
      detail: `Ждём анкету ${plural(invite.waiting_days, "день", "дня", "дней")}`,
      tone: "neutral",
      badge: "Ждём",
      action: "Кому напомнить",
      href: routeHash.briefs({ status: "pending" }),
    });
  }

  return [...broken, ...decide, ...ready, ...remind];
}

function items<T>(state: Loadable<{ items: T[] }>): T[] {
  return state.status === "ready" ? state.data.items : [];
}

export function OverviewScreen() {
  const [totals, reloadTotals] = useAdminResource<Overview>("/overview");
  const [briefs, reloadBriefs] = useAdminResource<{ items: BriefAllItem[] }>("/briefs?status=all");
  const [pending, reloadPending] = useAdminResource<{ items: BriefListItem[] }>(
    "/briefs?status=pending",
  );
  const [campaigns, reloadCampaigns] = useAdminResource<{ items: CampaignRow[] }>("/campaigns");
  const [accounts, reloadAccounts] = useAdminResource<{ items: AdAccount[] }>("/ad-accounts");
  const [clients, reloadClients] = useAdminResource<Paged<ClientRow>>("/clients?status=active");

  const sources: [Loadable<unknown>, () => void][] = [
    [briefs, reloadBriefs],
    [pending, reloadPending],
    [campaigns, reloadCampaigns],
    [accounts, reloadAccounts],
    [clients, reloadClients],
  ];
  const loading = sources.some(([state]) => state.status === "loading");
  const failed = sources.flatMap(([state, reload]) =>
    state.status === "error" ? [{ error: state.error, reload }] : [],
  );
  const todos = loading
    ? []
    : buildTodos({
        briefs: items(briefs),
        pending: items(pending),
        campaigns: items(campaigns),
        accounts: items(accounts),
        clients: items(clients),
        vkEnabled: totals.status === "ready" && totals.data.vk_enabled,
      });

  return (
    <>
      <section data-tour="overview-todos">
        <h2 className="section-title">Что нужно сделать</h2>
        {loading ? <SkeletonRows count={4} /> : null}
        {/* Без части данных список дел неполон: молчать об этом нельзя, дело потеряется. */}
        {!loading && failed.length ? (
          <ErrorState
            title="Список дел неполный: часть данных не загрузилась."
            error={failed[0].error}
            onRetry={() => failed.forEach(({ reload }) => reload())}
          />
        ) : null}
        {!loading && !failed.length && !todos.length ? (
          <EmptyState
            title="Срочных дел нет."
            description="Новые анкеты, ключи на проверку и готовые кампании появятся здесь."
            action={{ label: "Отправить анкету клиенту", href: routeHash.clients({ add: "form" }) }}
          />
        ) : null}
        {todos.length ? (
          <div className="adm-list">
            {todos.map((todo) => (
              <Row
                key={todo.key}
                title={todo.title}
                subtitle={todo.detail}
                side={
                  <>
                    <Badge tone={todo.tone}>{todo.badge}</Badge>
                    <a
                      className="btn"
                      href={todo.href}
                      aria-label={`${todo.action}: ${todo.title}`}
                    >
                      {todo.action}
                    </a>
                  </>
                }
              />
            ))}
          </div>
        ) : null}
      </section>

      <section data-tour="overview-totals">
        <h2 className="section-title">Коротко</h2>
        {totals.status === "loading" ? <SkeletonTiles count={4} /> : null}
        {totals.status === "error" ? (
          <ErrorState error={totals.error} onRetry={reloadTotals} />
        ) : null}
        {totals.status === "ready" ? (
          <div className="adm-tiles">
            <Tile label="Клиенты" value={totals.data.clients} href={routeHash.clients()} />
            <Tile
              label="Ждём анкеты"
              value={totals.data.pending}
              href={routeHash.briefs({ status: "pending" })}
            />
            <Tile
              label="Анкеты за неделю"
              value={totals.data.recent}
              href={routeHash.briefs({ status: "recent" })}
            />
            <Tile label="Кампании" value={totals.data.campaigns} href={routeHash.campaigns()} />
          </div>
        ) : null}
      </section>
    </>
  );
}

function Tile({ label, value, href }: { label: string; value: number; href: string }) {
  return (
    <a className="adm-tile" href={href}>
      <span>{label}</span>
      <b>{value}</b>
    </a>
  );
}
