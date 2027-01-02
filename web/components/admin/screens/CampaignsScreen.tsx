"use client";

import { useEffect } from "react";

import type { CampaignRow, Paged } from "@/lib/adminApi";
import { routeHash } from "@/lib/adminRoute";
import { useAdminResource } from "@/lib/useAdminResource";

import { CampaignRows } from "../campaigns/CampaignRows";
import { EmptyState } from "../ui/EmptyState";
import { ErrorState } from "../ui/ErrorState";
import { Pager } from "../ui/Pager";
import { SkeletonRows } from "../ui/Skeleton";
import { Tabs } from "../ui/Tabs";

const PER_PAGE = 20;

const FILTERS: { key: string; label: string; statuses: string[]; empty: string }[] = [
  { key: "all", label: "Все", statuses: [], empty: "Кампаний пока нет." },
  {
    key: "prepared",
    label: "Ждут включения",
    statuses: ["prepared"],
    empty: "Кампаний, которые ждут включения, нет.",
  },
  {
    key: "running",
    label: "Идут",
    statuses: ["launched", "moderation"],
    empty: "Сейчас показы не идут.",
  },
  { key: "stopped", label: "Остановлены", statuses: ["stopped"], empty: "Остановленных нет." },
  { key: "failed", label: "С ошибкой", statuses: ["failed"], empty: "Кампаний с ошибкой нет." },
];

export function CampaignsScreen({ filter }: { filter: URLSearchParams }) {
  const current = FILTERS.find((item) => item.key === filter.get("status")) ?? FILTERS[0];
  const page = Math.max(1, Number(filter.get("page")) || 1);
  const params = new URLSearchParams({ page: String(page), per_page: String(PER_PAGE) });
  for (const status of current.statuses) params.append("status", status);
  const [state, reload] = useAdminResource<Paged<CampaignRow>>(`/campaigns?${params}`);
  const statusParam = current.key === "all" ? null : current.key;

  // Страницы с таким номером уже нет (кампаний стало меньше): показываем последнюю.
  const lastPage =
    state.status === "ready" && state.data.page === page && state.data.total > 0
      ? state.data.pages
      : page;
  useEffect(() => {
    if (page > lastPage)
      location.replace(routeHash.campaigns({ status: statusParam, page: lastPage }));
  }, [page, lastPage, statusParam]);

  return (
    <>
      <Tabs
        label="Какие кампании показаны"
        tour="campaigns-filter"
        active={current.key}
        items={FILTERS.map(({ key, label }) => ({
          key,
          label,
          href: routeHash.campaigns({ status: key === "all" ? null : key }),
        }))}
      />
      {state.status === "loading" ? <SkeletonRows /> : null}
      {state.status === "error" ? <ErrorState error={state.error} onRetry={reload} /> : null}
      {state.status === "ready" && !state.data.items.length ? (
        <EmptyState
          title={current.empty}
          description={
            current.key === "all"
              ? "Кампанию создают из анкеты: откройте клиента и нажмите «Создать кампанию»."
              : undefined
          }
          action={
            current.key === "all"
              ? { label: "К клиентам", href: routeHash.clients() }
              : { label: "Показать все", href: routeHash.campaigns() }
          }
        />
      ) : null}
      {state.status === "ready" && state.data.items.length ? (
        <>
          <CampaignRows items={state.data.items} />
          <Pager
            page={state.data.page}
            pages={state.data.pages}
            hash={(next) => routeHash.campaigns({ status: statusParam, page: next })}
          />
        </>
      ) : null}
    </>
  );
}
