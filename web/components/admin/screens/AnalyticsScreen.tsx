"use client";

import { useState, type FormEvent } from "react";

import { useAction } from "@/lib/adminAction";
import {
  adminSend,
  type Analytics,
  type CampaignRow,
  type ClientRow,
  type Measured,
  type Metrics,
  type Paged,
} from "@/lib/adminApi";
import {
  formatBalance,
  formatDateTime,
  formatDay,
  formatNumber,
  formatPercent,
  formatRub,
} from "@/lib/adminFormat";
import { routeHash } from "@/lib/adminRoute";
import { useAdminResource } from "@/lib/useAdminResource";

import { DailyChart } from "../analytics/DailyChart";
import { Badge } from "../ui/Badge";
import { EmptyState } from "../ui/EmptyState";
import { ErrorState } from "../ui/ErrorState";
import { Notice } from "../ui/Notice";
import { Segmented } from "../ui/Segmented";
import { SkeletonRows, SkeletonTiles } from "../ui/Skeleton";

type Period = "7d" | "30d" | "all" | "custom";

const PERIODS: { value: Period; label: string }[] = [
  { value: "7d", label: "7 дней" },
  { value: "30d", label: "30 дней" },
  { value: "all", label: "Всё время" },
  { value: "custom", label: "Свои даты" },
];

const METRICS: { key: keyof Metrics; label: string; show: (value: number) => string }[] = [
  { key: "spent", label: "Расход", show: formatRub },
  { key: "shows", label: "Показы", show: formatNumber },
  { key: "clicks", label: "Клики", show: formatNumber },
  { key: "ctr", label: "Доля кликов (CTR)", show: formatPercent },
  { key: "results", label: "Результаты", show: formatNumber },
  { key: "cost_per_result", label: "Цена результата", show: formatRub },
];

export function AnalyticsScreen({ filter }: { filter: URLSearchParams }) {
  const from = filter.get("from") ?? "";
  const to = filter.get("to") ?? "";
  const asked = PERIODS.find((item) => item.value === filter.get("period"))?.value ?? "7d";
  const client = filter.get("client");
  const campaign = filter.get("campaign");
  const [pickingDates, setPickingDates] = useState(false);
  // «Свои даты» без дат спрашивать у ядра нечего: остаёмся на неделе, пока их не введут.
  const period = asked === "custom" && !(from && to) ? "7d" : asked;
  const showDates = pickingDates || period === "custom";

  const params = new URLSearchParams({ period });
  if (period === "custom") {
    params.set("from", from);
    params.set("to", to);
  }
  if (client) params.set("client_id", client);
  if (campaign) params.set("campaign_id", campaign);
  const path = `/analytics?${params}`;
  const [state, reload] = useAdminResource<Analytics>(path, { keep: true });
  const [clients] = useAdminResource<Paged<ClientRow>>("/clients?status=active");
  const [campaigns] = useAdminResource<{ items: CampaignRow[] }>(
    client ? `/campaigns?client_id=${client}` : "/campaigns",
  );
  const { busy, message, run } = useAction();

  function go(change: Record<string, string | null>) {
    location.hash = routeHash.analytics({
      period: asked === "7d" ? null : asked,
      from,
      to,
      client,
      campaign,
      ...change,
    });
  }

  const clientItems = clients.status === "ready" ? clients.data.items : [];
  const campaignItems = (campaigns.status === "ready" ? campaigns.data.items : []).filter(
    (item) => item.status !== "failed",
  );

  return (
    <>
      <div className="adm-filters" data-tour="analytics-filters">
        <div className="form-field">
          <span className="adm-label">Период</span>
          <Segmented
            ariaLabel="Период"
            value={showDates ? "custom" : period}
            onChange={(next) => {
              setPickingDates(next === "custom");
              if (next !== "custom") {
                go({ period: next === "7d" ? null : next, from: null, to: null });
              }
            }}
            options={PERIODS}
          />
        </div>
        <div className="form-field">
          <label htmlFor="analytics-client">Клиент</label>
          <select
            id="analytics-client"
            value={client ?? ""}
            onChange={(event) => go({ client: event.target.value, campaign: null })}
          >
            <option value="">Все клиенты</option>
            {client && !clientItems.some((item) => String(item.id) === client) ? (
              <option value={client}>Клиент №{client}</option>
            ) : null}
            {clientItems.map((item) => (
              <option key={item.id} value={item.id}>
                {item.display_name}
              </option>
            ))}
          </select>
        </div>
        <div className="form-field">
          <label htmlFor="analytics-campaign">Кампания</label>
          <select
            id="analytics-campaign"
            value={campaign ?? ""}
            onChange={(event) => go({ campaign: event.target.value })}
          >
            <option value="">Все кампании</option>
            {campaign && !campaignItems.some((item) => String(item.id) === campaign) ? (
              <option value={campaign}>№{campaign}</option>
            ) : null}
            {campaignItems.map((item) => (
              <option key={item.id} value={item.id}>
                №{item.id}
                {item.client_name ? `, ${item.client_name}` : ""}
              </option>
            ))}
          </select>
        </div>
        <button
          className="btn"
          type="button"
          disabled={busy}
          data-tour="analytics-refresh"
          onClick={() =>
            void run(async () => {
              const result = await adminSend<{ synced: number; failed: number }>(
                "POST",
                "/stats/sync",
              );
              reload();
              return result.failed
                ? "Обновили не всё: часть кампаний VK не отдал. Попробуйте ещё раз позже."
                : "Данные обновлены.";
            })
          }
        >
          {busy ? "Обновляем…" : "Обновить данные"}
        </button>
      </div>
      {showDates ? (
        <Dates
          key={`${from}-${to}`}
          from={from}
          to={to}
          onApply={(nextFrom, nextTo) => go({ period: "custom", from: nextFrom, to: nextTo })}
        />
      ) : null}
      <Notice message={message} />

      {state.status === "loading" ? (
        <>
          <SkeletonTiles count={6} />
          <SkeletonRows count={3} />
        </>
      ) : null}
      {state.status === "error" ? <ErrorState error={state.error} onRetry={reload} /> : null}
      {state.status === "ready" ? <Report data={state.data} go={go} /> : null}
    </>
  );
}

function Dates({
  from,
  to,
  onApply,
}: {
  from: string;
  to: string;
  onApply: (from: string, to: string) => void;
}) {
  const [start, setStart] = useState(from);
  const [end, setEnd] = useState(to);
  const wrongOrder = Boolean(start && end && start > end);

  function submit(event: FormEvent) {
    event.preventDefault();
    if (start && end && !wrongOrder) onApply(start, end);
  }

  return (
    <form className="adm-filters" noValidate onSubmit={submit}>
      <div className="form-field">
        <label htmlFor="analytics-from">С какого дня</label>
        <input
          id="analytics-from"
          type="date"
          value={start}
          onChange={(event) => setStart(event.target.value)}
        />
      </div>
      <div className={wrongOrder ? "form-field has-error" : "form-field"}>
        <label htmlFor="analytics-to">По какой день</label>
        <input
          id="analytics-to"
          type="date"
          value={end}
          aria-invalid={wrongOrder || undefined}
          aria-describedby={wrongOrder ? "analytics-to-error" : undefined}
          onChange={(event) => setEnd(event.target.value)}
        />
        {wrongOrder ? (
          <p className="adm-field-error" id="analytics-to-error">
            Конец раньше начала
          </p>
        ) : null}
      </div>
      <button className="btn" type="submit" disabled={!start || !end || wrongOrder}>
        Показать
      </button>
    </form>
  );
}

function Report({
  data,
  go,
}: {
  data: Analytics;
  go: (change: Record<string, string | null>) => void;
}) {
  const range = data.date_from
    ? `${formatDay(data.date_from)} – ${formatDay(data.date_to)}`
    : `Всё время по ${formatDay(data.date_to)}`;

  return (
    <>
      <section data-tour="analytics-totals">
        <h2 className="section-title">Итоги</h2>
        <p className="adm-hint">{range}, по московскому времени</p>
        {data.incomplete ? (
          <p className="adm-warn">
            <strong>Неполные данные.</strong> За часть дней VK ещё не отдал статистику, итог может
            вырасти.
          </p>
        ) : null}
        {data.metrics ? (
          <>
            <div className="adm-tiles adm-tiles--metrics">
              {METRICS.map(({ key, label, show }) => {
                const value = data.metrics?.[key];
                return (
                  <div className="adm-tile adm-tile--static" key={key}>
                    <span>{label}</span>
                    <b>{value == null ? "нет" : show(value)}</b>
                    {data.comparison ? (
                      <span>{changeText(data.comparison.change_percent[key])}</span>
                    ) : null}
                  </div>
                );
              })}
            </div>
            {data.comparison ? (
              <p className="adm-hint">
                Сравниваем с прошлым таким же периодом: {formatDay(data.comparison.date_from)} –{" "}
                {formatDay(data.comparison.date_to)}.
              </p>
            ) : data.date_from ? (
              <p className="adm-hint">Сравнить с прошлым периодом не получится: данных мало.</p>
            ) : null}
          </>
        ) : (
          <EmptyState
            title="Пока нет данных."
            description="Они появятся, когда начнутся показы. VK отдаёт статистику с задержкой."
            action={{ label: "К кампаниям", href: routeHash.campaigns() }}
          />
        )}
      </section>

      {data.points.some((point) => point.spent != null) ? (
        <section className="adm-card">
          <h2 className="adm-subtitle">По дням</h2>
          <DailyChart points={data.points} />
        </section>
      ) : null}

      {data.clients.length ? (
        <section data-tour="analytics-clients">
          <h2 className="section-title">По клиентам</h2>
          <MetricsTable
            caption="Показатели по клиентам"
            rows={data.clients.map((item) => ({
              key: String(item.client_id ?? "none"),
              title: item.client_name,
              measured: item,
              onOpen:
                item.client_id == null
                  ? undefined
                  : () => go({ client: String(item.client_id), campaign: null }),
            }))}
          />
        </section>
      ) : null}

      {data.campaigns.length ? (
        <section data-tour="analytics-campaigns">
          <h2 className="section-title">По кампаниям</h2>
          <MetricsTable
            caption="Показатели по кампаниям"
            rows={data.campaigns.map((item) => ({
              key: String(item.campaign_id),
              title: `№${item.campaign_id}, ${item.title}`,
              note: [item.client_name, item.status_title].filter(Boolean).join(" · "),
              measured: item,
              href: routeHash.campaign(item.campaign_id),
            }))}
          />
        </section>
      ) : null}

      {data.ad_accounts.length ? (
        <section data-tour="analytics-balances">
          <h2 className="section-title">Остатки в рекламных кабинетах</h2>
          <ul className="adm-plain-list">
            {data.ad_accounts.map((account) => (
              <li key={account.ad_account_id}>
                <span>
                  {account.title}
                  <span className="adm-card__note">
                    № {account.external_id}
                    {account.checked_at ? `, проверено ${formatDateTime(account.checked_at)}` : ""}
                  </span>
                </span>
                <strong className="adm-push">{formatBalance(account.balance_rub)}</strong>
              </li>
            ))}
          </ul>
        </section>
      ) : null}
    </>
  );
}

/** Цветом рост не красим: больше расход или дешевле клик — хорошо это или плохо, решает человек. */
function changeText(change: number | null): string {
  if (change == null) return "сравнить не с чем";
  const rounded = Math.round(change);
  if (!rounded) return "как раньше";
  return `${rounded > 0 ? "больше" : "меньше"} на ${formatNumber(Math.abs(rounded))}%`;
}

type TableRow = {
  key: string;
  title: string;
  note?: string;
  measured: Measured;
  href?: string;
  onOpen?: () => void;
};

function MetricsTable({ caption, rows }: { caption: string; rows: TableRow[] }) {
  return (
    <div className="adm-table-wrap" tabIndex={0} role="region" aria-label={caption}>
      <table className="adm-table">
        <thead>
          <tr>
            <th scope="col">Название</th>
            {METRICS.map(({ key, label }) => (
              <th scope="col" key={key}>
                {label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.key}>
              <th scope="row">
                {row.href ? <a href={row.href}>{row.title}</a> : null}
                {row.onOpen ? (
                  <button className="adm-link" type="button" onClick={row.onOpen}>
                    {row.title}
                  </button>
                ) : null}
                {!row.href && !row.onOpen ? row.title : null}
                {row.note ? <span className="adm-card__note">{row.note}</span> : null}
                {row.measured.incomplete ? <Badge tone="warn">Неполные данные</Badge> : null}
              </th>
              {row.measured.metrics ? (
                METRICS.map(({ key, show }) => {
                  const value = row.measured.metrics?.[key];
                  return <td key={key}>{value == null ? "нет" : show(value)}</td>;
                })
              ) : (
                <td colSpan={METRICS.length}>Пока нет данных</td>
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
