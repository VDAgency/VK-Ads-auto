"use client";

import type { AdAccount } from "@/lib/adminApi";
import { formatBalance } from "@/lib/adminFormat";
import { routeHash } from "@/lib/adminRoute";
import { useAdminResource } from "@/lib/useAdminResource";

import { EmptyState } from "../ui/EmptyState";
import { ErrorState } from "../ui/ErrorState";
import { SkeletonRows } from "../ui/Skeleton";

/** С какого рекламного кабинета списывать деньги. Сначала кабинет клиента, затем общие. */
export function CabinetStep({
  clientId,
  selected,
  onPicked,
}: {
  clientId: number | null;
  selected: AdAccount | null;
  onPicked: (account: AdAccount) => void;
}) {
  const [state, reload] = useAdminResource<{ items: AdAccount[] }>(
    clientId ? `/ad-accounts?client_id=${clientId}` : "/ad-accounts",
  );
  const connect = clientId
    ? { label: "Подключить рекламный кабинет", href: routeHash.client(clientId, "connection") }
    : { label: "Рекламные кабинеты", href: routeHash.settings("accounts") };

  if (state.status === "loading") return <SkeletonRows count={2} />;
  if (state.status === "error") return <ErrorState error={state.error} onRetry={reload} />;

  const usable = state.data.items
    .filter((account) => account.is_usable)
    .sort((a, b) => Number(b.client_id != null) - Number(a.client_id != null));
  if (!usable.length) {
    return (
      <EmptyState
        title={
          state.data.items.length
            ? "Доступ к рекламному кабинету не работает."
            : "Рекламного кабинета ещё нет."
        }
        description="Без него кампанию создать нельзя. Подключите его и вернитесь к анкете."
        action={connect}
      />
    );
  }

  return (
    <>
      <p className="adm-hint">С этого рекламного кабинета будут списываться деньги на показы.</p>
      <div className="adm-list">
        {usable.map((account) => (
          <button
            className="adm-row"
            type="button"
            key={account.id}
            aria-pressed={selected?.id === account.id}
            onClick={() => onPicked(account)}
          >
            <span className="adm-row__main">
              <span className="adm-row__title">{account.title}</span>
              <span className="adm-row__meta">
                <span className="adm-mono">№ {account.external_id}</span>
                {account.client_id == null
                  ? " · общий, не закреплён за клиентом"
                  : " · рекламный кабинет клиента"}
                {account.balance_rub ? ` · баланс ${formatBalance(account.balance_rub)}` : ""}
              </span>
            </span>
          </button>
        ))}
      </div>
      {usable.every((account) => account.client_id == null) ? (
        <p>
          У клиента нет своего рекламного кабинета. <a href={connect.href}>Подключить свой</a>
        </p>
      ) : null}
    </>
  );
}
