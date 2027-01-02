"use client";

import type { CampaignRow, ClientDetail } from "@/lib/adminApi";
import { routeHash } from "@/lib/adminRoute";
import type { Loadable } from "@/lib/useAdminResource";

import { CampaignRows } from "../campaigns/CampaignRows";
import { EmptyState } from "../ui/EmptyState";
import { ErrorState } from "../ui/ErrorState";
import { SkeletonRows } from "../ui/Skeleton";

export function AdsTab({
  client,
  campaigns,
  onRetry,
}: {
  client: ClientDetail;
  campaigns: Loadable<{ items: CampaignRow[] }>;
  onRetry: () => void;
}) {
  const lastBrief = Math.max(0, ...client.briefs.map((brief) => brief.id));
  const create = lastBrief
    ? { label: "Создать кампанию", href: routeHash.launch(lastBrief) }
    : { label: "Сначала нужна анкета", href: routeHash.client(client.id) };

  if (campaigns.status === "loading") return <SkeletonRows count={3} />;
  if (campaigns.status === "error") {
    return <ErrorState error={campaigns.error} onRetry={onRetry} />;
  }
  if (!campaigns.data.items.length) {
    return (
      <EmptyState
        title="Кампаний у клиента ещё нет."
        description="Кампанию собираем по анкете, показы включаются отдельно."
        action={client.archived_at ? undefined : create}
      />
    );
  }

  return (
    <>
      <div className="adm-actions">
        {client.archived_at ? null : (
          <a className="btn btn--primary" href={create.href}>
            {create.label}
          </a>
        )}
        <a className="btn" href={routeHash.analytics({ client: client.id })}>
          Аналитика клиента
        </a>
      </div>
      <CampaignRows items={campaigns.data.items} withClient={false} />
    </>
  );
}
