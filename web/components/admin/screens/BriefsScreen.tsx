"use client";

import { VARIANT_RU, type BriefAllItem, type BriefListItem } from "@/lib/adminApi";
import { plural } from "@/lib/adminFormat";
import { routeHash } from "@/lib/adminRoute";
import { humanDate } from "@/lib/humanDate";
import { useAdminResource } from "@/lib/useAdminResource";

import { BackLink } from "../ui/BackLink";
import { Badge, StatusBadge } from "../ui/Badge";
import { EmptyState } from "../ui/EmptyState";
import { ErrorState } from "../ui/ErrorState";
import { Row } from "../ui/Row";
import { SkeletonRows } from "../ui/Skeleton";
import { Tabs } from "../ui/Tabs";

const STATUSES = ["all", "pending", "recent"] as const;
type BriefStatus = (typeof STATUSES)[number];

const CHANNEL_RU: Record<string, string> = {
  telegram: "отправили в Telegram",
  email: "отправили на почту",
  manual: "ссылку передали сами",
};

const SEND = {
  label: "Отправить анкету клиенту",
  href: routeHash.clients({ add: "form" }),
};

/** Все анкеты: кого ждём, что пришло за неделю, полная лента. */
export function BriefsScreen({ filter }: { filter: URLSearchParams }) {
  const status = STATUSES.find((item) => item === filter.get("status")) ?? "all";

  return (
    <>
      <BackLink label="К клиентам" href={routeHash.clients()} />
      <h2 className="adm-subtitle">Анкеты</h2>
      <Tabs
        label="Какие анкеты показать"
        tour="briefs-filter"
        active={status}
        items={[
          { key: "all", label: "Все", href: routeHash.briefs() },
          { key: "pending", label: "Ждём", href: routeHash.briefs({ status: "pending" }) },
          {
            key: "recent",
            label: "По ссылкам за неделю",
            href: routeHash.briefs({ status: "recent" }),
          },
        ]}
      />
      {status === "all" ? <AllBriefs /> : <InvitedBriefs key={status} status={status} />}
    </>
  );
}

function InvitedBriefs({ status }: { status: Exclude<BriefStatus, "all"> }) {
  const [state, reload] = useAdminResource<{ items: BriefListItem[] }>(`/briefs?status=${status}`);

  if (state.status === "loading") return <SkeletonRows />;
  if (state.status === "error") return <ErrorState error={state.error} onRetry={reload} />;
  if (!state.data.items.length) {
    return (
      <EmptyState
        title={
          status === "pending" ? "Сейчас никого не ждём." : "За неделю по ссылкам анкет не было."
        }
        action={SEND}
      />
    );
  }

  return (
    <div className="adm-list">
      {state.data.items.map((item, index) => (
        <Row
          key={`${item.contact}-${index}`}
          title={item.contact_name || item.contact}
          subtitle={[
            item.contact_name ? item.contact : null,
            VARIANT_RU[item.variant],
            CHANNEL_RU[item.channel],
          ]
            .filter(Boolean)
            .join(" · ")}
          href={item.brief_id ? routeHash.launch(item.brief_id) : undefined}
          side={
            item.brief_id ? (
              <Badge tone="accent">Пришла</Badge>
            ) : (
              <Badge tone={item.waiting_days >= 3 ? "warn" : "neutral"}>
                {item.waiting_days > 0
                  ? `Ждём ${plural(item.waiting_days, "день", "дня", "дней")}`
                  : "Ждём с сегодня"}
              </Badge>
            )
          }
        />
      ))}
    </div>
  );
}

function AllBriefs() {
  const [state, reload] = useAdminResource<{ items: BriefAllItem[] }>("/briefs?status=all");

  if (state.status === "loading") return <SkeletonRows />;
  if (state.status === "error") return <ErrorState error={state.error} onRetry={reload} />;
  if (!state.data.items.length) {
    return (
      <EmptyState
        title="Анкет ещё не было."
        description="Отправьте клиенту ссылку или дождитесь заявки с сайта."
        action={SEND}
      />
    );
  }

  return (
    <div className="adm-list">
      {state.data.items.map((item) => (
        <Row
          key={item.brief_id}
          title={item.client_name || "Без имени"}
          subtitle={`${VARIANT_RU[item.variant] ?? "Анкета"} · ${humanDate(item.created_at)}`}
          href={item.client_id ? routeHash.client(item.client_id) : routeHash.launch(item.brief_id)}
          side={<StatusBadge status={item.status} />}
        />
      ))}
    </div>
  );
}
