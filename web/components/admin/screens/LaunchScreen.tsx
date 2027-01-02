"use client";

import { VARIANT_RU, type BriefCard } from "@/lib/adminApi";
import { routeHash } from "@/lib/adminRoute";
import { useAdminResource } from "@/lib/useAdminResource";

import { BackLink } from "../ui/BackLink";
import { StatusBadge } from "../ui/Badge";
import { ErrorState } from "../ui/ErrorState";
import { SkeletonCard } from "../ui/Skeleton";
import { LaunchWizard } from "../wizard/LaunchWizard";

/** Создание кампании по анкете. Отсюда же открываются ссылки на анкету из уведомлений. */
export function LaunchScreen({ id, materialId }: { id: number; materialId: number | null }) {
  const [state, reload, setCard] = useAdminResource<BriefCard>(`/briefs/${id}`);

  if (state.status !== "ready") {
    return (
      <>
        <BackLink label="К анкетам" href={routeHash.briefs()} />
        {state.status === "error" ? (
          <ErrorState title="Не получилось открыть анкету." error={state.error} onRetry={reload} />
        ) : (
          <SkeletonCard />
        )}
      </>
    );
  }

  const card = state.data;
  const clientId = card.client.id;

  return (
    <>
      <BackLink
        label={clientId ? "К карточке клиента" : "К анкетам"}
        href={clientId ? routeHash.client(clientId) : routeHash.briefs()}
      />
      <div className="adm-card">
        <div className="adm-card__head">
          <h2 className="adm-client__name">{card.client.full_name || "Клиент без имени"}</h2>
          <StatusBadge status={card.campaign_status ?? card.status} inVk={card.campaign_in_vk} />
        </div>
        <p className="adm-card__note">
          Кампания по анкете №{card.brief_id}, {VARIANT_RU[card.variant] ?? "анкета"}
        </p>
        <LaunchWizard
          card={card}
          materialId={materialId}
          onCardUpdate={setCard}
          onReload={reload}
        />
      </div>
    </>
  );
}
