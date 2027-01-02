"use client";

import type { LaunchGoal } from "@/lib/adminApi";
import { useAdminResource } from "@/lib/useAdminResource";

import { ErrorState } from "../ui/ErrorState";
import { SkeletonRows } from "../ui/Skeleton";

/** Цель рекламы: список общий с ботом. Ещё не готовую показываем, но выбрать не даём. */
export function GoalStep({
  selected,
  onPicked,
}: {
  selected: LaunchGoal | null;
  onPicked: (goal: LaunchGoal) => void;
}) {
  const [state, reload] = useAdminResource<{ items: LaunchGoal[] }>("/goals");

  if (state.status === "loading") return <SkeletonRows count={4} />;
  if (state.status === "error") return <ErrorState error={state.error} onRetry={reload} />;

  return (
    <div className="adm-list">
      {state.data.items.map((goal) => (
        <button
          className="adm-row"
          type="button"
          key={goal.code}
          disabled={!goal.implemented}
          aria-pressed={selected?.code === goal.code}
          onClick={() => onPicked(goal)}
        >
          <span className="adm-row__main">
            <span className="adm-row__title">{goal.title}</span>
            {goal.implemented ? null : (
              <span className="adm-row__meta">Пока не работает, появится позже</span>
            )}
          </span>
        </button>
      ))}
    </div>
  );
}
