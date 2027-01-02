"use client";

import type { SurfaceOut } from "@/lib/adminApi";
import { formatRub } from "@/lib/adminFormat";
import { useAdminResource } from "@/lib/useAdminResource";

import { Badge } from "./ui/Badge";
import { ErrorState } from "./ui/ErrorState";
import { Row } from "./ui/Row";
import { SkeletonRows } from "./ui/Skeleton";

/** Куда можно вести рекламу и что для этого написать в анкете. */
export function SurfacesReference() {
  const [state, reload] = useAdminResource<{ items: SurfaceOut[] }>("/surfaces");

  if (state.status === "loading") return <SkeletonRows count={3} />;
  if (state.status === "error") return <ErrorState error={state.error} onRetry={reload} />;

  const goals = [...new Set(state.data.items.map((item) => item.goal_title))];
  return goals.map((goal) => (
    <div key={goal} className="adm-spaced">
      <h3 className="adm-subtitle">{goal}</h3>
      <div className="adm-list">
        {state.data.items
          .filter((item) => item.goal_title === goal)
          .map((item) => (
            <Row
              key={item.kind}
              title={item.title}
              subtitle={[
                item.hint,
                item.needs_creative ? null : "фото и текст не нужны",
                `от ${formatRub(item.min_daily_budget_rub)} в день`,
              ]
                .filter(Boolean)
                .join(" · ")}
              side={
                <Badge tone={item.available ? "accent" : "neutral"}>
                  {item.available ? "Работает" : "Скоро"}
                </Badge>
              }
            />
          ))}
      </div>
    </div>
  ));
}
