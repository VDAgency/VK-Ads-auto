"use client";

import { useAction } from "@/lib/adminAction";
import {
  adminSend,
  contactLine,
  RUNNING_STATUSES,
  type CampaignRow,
  type ClientDetail,
  type Connection,
} from "@/lib/adminApi";
import { routeHash, type ClientTab } from "@/lib/adminRoute";
import { humanDate } from "@/lib/humanDate";
import { useAdminResource } from "@/lib/useAdminResource";

import { AdsTab } from "../clients/AdsTab";
import { BriefTab } from "../clients/BriefTab";
import { ConnectionTab } from "../clients/ConnectionTab";
import { DataTab } from "../clients/DataTab";
import { Duplicate } from "../clients/Duplicate";
import { MaterialsTab } from "../clients/MaterialsTab";
import { BackLink } from "../ui/BackLink";
import { Badge, ConnectionBadge } from "../ui/Badge";
import { ErrorState } from "../ui/ErrorState";
import { Notice } from "../ui/Notice";
import { SkeletonCard } from "../ui/Skeleton";
import { Tabs } from "../ui/Tabs";

type NextStep = { text: string; action?: { label: string; href: string; tab?: ClientTab } };

/** Что делать с клиентом дальше: одно действие, самое важное сейчас. */
function nextStep(client: ClientDetail, campaigns: CampaignRow[]): NextStep {
  const { id, briefs, connection } = client;
  const running = campaigns.find((item) => RUNNING_STATUSES.has(item.status));
  const prepared = campaigns.find((item) => item.status === "prepared" && item.in_vk);
  const draft = campaigns.find((item) => item.status === "prepared" && !item.in_vk);
  const stopped = campaigns.find((item) => item.status === "stopped");
  const open = (label: string) => ({
    label,
    href: routeHash.client(id, "connection"),
    tab: "connection" as const,
  });

  if (connection.state === "attention") {
    return {
      text: "Доступ к рекламному кабинету перестал работать, нужны новые ключи.",
      action: open("Обновить ключи"),
    };
  }
  if (connection.state === "review") {
    return { text: "Пришли ключи, их нужно проверить.", action: open("Проверить ключи") };
  }
  if (running) {
    return {
      text: "Реклама работает.",
      action: { label: "Посмотреть результаты", href: routeHash.analytics({ client: id }) },
    };
  }
  if (prepared) {
    return {
      text: "Кампания создана, показы ещё выключены.",
      action: { label: "Включить показы", href: routeHash.campaign(prepared.id) },
    };
  }
  if (!briefs.length) {
    return {
      text: "Анкеты ещё нет. Отправьте ссылку или заполните со слов клиента.",
      action: { label: "К анкете", href: routeHash.client(id), tab: "brief" },
    };
  }
  if (connection.state === "creating") {
    return connection.request?.status === "create_failed"
      ? { text: "Рекламный кабинет создать не получилось.", action: open("Посмотреть причину") }
      : { text: "Рекламный кабинет создаётся, пока ждём." };
  }
  if (connection.request?.status === "draft") {
    return {
      text: "Просьбу о ключах нужно отправить в чат kotbot самим.",
      action: open("Открыть текст"),
    };
  }
  if (connection.state === "waiting_keys") {
    return { text: "Ждём ключи от рекламного кабинета.", action: open("Открыть подключение") };
  }
  if (connection.state !== "connected") {
    return {
      text: "Анкета есть, осталось подключить рекламный кабинет.",
      action: open("Подключить"),
    };
  }
  if (stopped) {
    return {
      text: "Реклама остановлена.",
      action: { label: "Открыть кампанию", href: routeHash.campaign(stopped.id) },
    };
  }
  if (draft) {
    return {
      text: "Кампания подготовлена, но в VK не создана.",
      action: { label: "Открыть кампанию", href: routeHash.campaign(draft.id) },
    };
  }
  const lastBrief = Math.max(...briefs.map((brief) => brief.id));
  return {
    text: "Всё готово, можно создавать кампанию.",
    action: { label: "Создать кампанию", href: routeHash.launch(lastBrief) },
  };
}

const NOTIFICATION_RU: Record<string, string> = {
  brief_received: "«Анкета получена»",
  keys_needed: "«Нужны ключи»",
  campaign_started: "«Показы включены»",
  campaign_stopped: "«Показы остановлены»",
};
const NOTIFICATION_STATUS: Record<string, string> = {
  pending: "отправляется",
  sent: "доставлено",
  failed: "не дошло",
};
const CHANNEL_RU: Record<string, string> = { telegram: "в Telegram", email: "на почту" };

function notificationText(item: NonNullable<ClientDetail["last_notification"]>): string {
  return [
    NOTIFICATION_RU[item.kind] ?? "сообщение",
    item.channel ? CHANNEL_RU[item.channel] : null,
    humanDate(item.created_at),
    NOTIFICATION_STATUS[item.status],
  ]
    .filter(Boolean)
    .join(", ");
}

export function ClientScreen({ id, tab }: { id: number; tab: ClientTab }) {
  const [state, reload, setClient] = useAdminResource<ClientDetail>(`/clients/${id}`);
  const [campaigns, reloadCampaigns] = useAdminResource<{ items: CampaignRow[] }>(
    `/campaigns?client_id=${id}`,
  );

  if (state.status !== "ready") {
    return (
      <>
        <BackLink label="К клиентам" href={routeHash.clients()} />
        {state.status === "error" ? (
          <ErrorState title="Не получилось открыть клиента." error={state.error} onRetry={reload} />
        ) : (
          <SkeletonCard />
        )}
      </>
    );
  }

  const client = state.data;
  const rows = campaigns.status === "ready" ? campaigns.data.items : null;
  const step = client.archived_at || !rows ? null : nextStep(client, rows);
  const setConnection = (connection: Connection) => setClient({ ...client, connection });

  return (
    <>
      <BackLink label="К клиентам" href={routeHash.clients()} />

      <header className="adm-client">
        <div className="adm-card__head">
          <h2 className="adm-client__name">{client.display_name}</h2>
          {client.archived_at ? (
            <Badge>В архиве</Badge>
          ) : (
            <ConnectionBadge
              state={client.connection.state}
              title={`Рекламный кабинет: ${client.connection.state_title.toLowerCase()}`}
            />
          )}
        </div>
        <p className="adm-card__note">{contactLine(client)}</p>
        {client.last_notification ? (
          <p className="adm-card__note">
            Последнее уведомление клиенту: {notificationText(client.last_notification)}
          </p>
        ) : null}

        {client.archived_at ? <Restore client={client} onClient={setClient} /> : null}
        {step ? (
          <div className="adm-next" data-tour="client-next-step">
            <p>
              <span className="adm-label">Что дальше</span>
              {step.text}
            </p>
            {/* На той же вкладке кнопка никуда не ведёт: нужное уже на экране. */}
            {step.action && step.action.tab !== tab ? (
              <a className="btn btn--primary" href={step.action.href}>
                {step.action.label}
              </a>
            ) : null}
          </div>
        ) : null}
      </header>

      <Duplicate client={client} onClient={setClient} />

      <Tabs
        label="Карточка клиента"
        tour="client-tabs"
        active={tab}
        items={[
          { key: "brief", label: "Анкета", href: routeHash.client(id) },
          {
            key: "connection",
            label: "Подключение",
            href: routeHash.client(id, "connection"),
            alert: ["review", "attention"].includes(client.connection.state),
          },
          { key: "materials", label: "Материалы", href: routeHash.client(id, "materials") },
          { key: "ads", label: "Реклама", href: routeHash.client(id, "ads") },
          { key: "data", label: "Данные и реквизиты", href: routeHash.client(id, "data") },
        ]}
      />

      {tab === "brief" ? <BriefTab client={client} onChanged={reload} /> : null}
      {tab === "connection" ? (
        <ConnectionTab client={client} onConnection={setConnection} onReload={reload} />
      ) : null}
      {tab === "materials" ? <MaterialsTab client={client} /> : null}
      {tab === "ads" ? (
        <AdsTab client={client} campaigns={campaigns} onRetry={reloadCampaigns} />
      ) : null}
      {tab === "data" ? <DataTab client={client} onClient={setClient} /> : null}
    </>
  );
}

function Restore({
  client,
  onClient,
}: {
  client: ClientDetail;
  onClient: (client: ClientDetail) => void;
}) {
  const { busy, message, run } = useAction();

  return (
    <div className="adm-next">
      <p>Клиент в архиве, новых действий по нему нет.</p>
      <button
        className="btn btn--primary"
        type="button"
        disabled={busy}
        onClick={() =>
          void run(async () => {
            onClient(await adminSend<ClientDetail>("POST", `/clients/${client.id}/restore`));
          })
        }
      >
        {busy ? "Возвращаем…" : "Вернуть в работу"}
      </button>
      <Notice message={message} />
    </div>
  );
}
