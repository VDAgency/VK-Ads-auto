"use client";

import { useCallback, useState, type FormEvent } from "react";

import { Segmented } from "@/components/admin/ui/Segmented";
import { DailyChart, shortDay } from "@/components/client/DailyChart";
import { LoadError, Skeleton } from "@/components/client/LoadState";
import {
  ApiError,
  apiFetch,
  withToken,
  type ClientAnalytics,
  type ClientMetrics,
  type MetricKey,
} from "@/lib/api";
import { humanDate } from "@/lib/humanDate";
import { useLoad } from "@/lib/useLoad";

type PeriodKind = "7d" | "30d" | "all" | "custom";

const PERIODS = [
  { value: "7d", label: "7 дней" },
  { value: "30d", label: "30 дней" },
  { value: "all", label: "Всё время" },
  { value: "custom", label: "Свои даты" },
] as const;

const count = (value: number) => Math.round(value).toLocaleString("ru-RU");
/** Копейки либо целиком («61,50»), либо никак. */
const money = (value: number) => {
  const digits = Number.isInteger(value) ? 0 : 2;
  return `${value.toLocaleString("ru-RU", { minimumFractionDigits: digits, maximumFractionDigits: digits })}\u00a0₽`;
};
const percent = (value: number) =>
  `${value.toLocaleString("ru-RU", { maximumFractionDigits: 2 })}%`;

const METRICS: {
  key: keyof ClientMetrics;
  label: string;
  hint?: string;
  format: (value: number) => string;
}[] = [
  { key: "spent", label: "Потрачено", format: money },
  { key: "shows", label: "Показы", format: count },
  { key: "clicks", label: "Клики", format: count },
  { key: "results", label: "Результаты", hint: "Сколько людей сделали нужное", format: count },
  { key: "ctr", label: "Доля кликов", hint: "Сколько показов закончились кликом", format: percent },
  { key: "cost_per_result", label: "Цена результата", format: money },
];

const CHART_METRICS: readonly { value: MetricKey; label: string }[] = [
  { value: "spent", label: "Потрачено" },
  { value: "shows", label: "Показы" },
  { value: "clicks", label: "Клики" },
  { value: "results", label: "Результаты" },
];

function today(): string {
  const now = new Date();
  return new Date(now.getTime() - now.getTimezoneOffset() * 60_000).toISOString().slice(0, 10);
}

/** Насколько показатель изменился к прошлому периоду, словами. */
function changeText(change: number | null): string {
  if (change === null) return "не с чем сравнить";
  const rounded = Math.round(Math.abs(change));
  if (!rounded) return "без изменений";
  return `${change > 0 ? "больше" : "меньше"} на ${count(rounded)}%`;
}

/** У рекламы с одной целью одинаковые названия: различаем датой, а в один день номером. */
function campaignTitles(rows: ClientAnalytics["campaigns"]): { id: number; title: string }[] {
  const titles = rows.map((row) => {
    const day = new Date(`${row.started_on}T12:00:00`).toLocaleDateString("ru-RU", {
      day: "numeric",
      month: "long",
      year: "numeric",
    });
    return `${row.title} от ${day.replace(/ г\.$/, "")}`;
  });
  return rows.map((row, index) => ({
    id: row.campaign_id,
    title:
      titles.indexOf(titles[index]) === titles.lastIndexOf(titles[index])
        ? titles[index]
        : `${titles[index]}, №${row.campaign_id}`,
  }));
}

const INCOMPLETE = "Неполные данные: за часть дней площадка ещё не прислала цифры.";

/** Раздел «Аналитика». Клиент только смотрит: управлять рекламой отсюда нельзя. */
export function AnalyticsSection({ token }: { token: string | null }) {
  const [kind, setKind] = useState<PeriodKind>("30d");
  const [range, setRange] = useState<{ from: string; to: string } | null>(null);
  const [dateError, setDateError] = useState("");
  const [campaignId, setCampaignId] = useState("");
  const [campaigns, setCampaigns] = useState<{ id: number; title: string }[]>([]);
  const [metric, setMetric] = useState<MetricKey>("spent");

  // Пока даты не введены, остаётся прежний период: пустой запрос ядро не примет.
  const period = kind === "custom" && !range ? "30d" : kind;
  const load = useCallback(async () => {
    const query = new URLSearchParams({ period });
    if (period === "custom" && range) {
      query.set("from", range.from);
      query.set("to", range.to);
    }
    if (campaignId) query.set("campaign_id", campaignId);
    const result = await apiFetch<ClientAnalytics>(
      withToken(`/cabinet/analytics?${query.toString()}`, token),
    );
    if (!campaignId) {
      setCampaigns(campaignTitles(result.campaigns));
    }
    return result;
  }, [period, range, campaignId, token]);
  const { data, loading, error, reload } = useLoad(load);

  function applyDates(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const from = String(form.get("from") ?? "");
    const to = String(form.get("to") ?? "");
    if (!from || !to) {
      setDateError("Укажите обе даты.");
    } else if (from > to) {
      setDateError("Первая дата должна быть раньше второй.");
    } else if (Date.parse(to) - Date.parse(from) >= 366 * 86_400_000) {
      setDateError("Можно посмотреть не больше года за раз.");
    } else {
      setDateError("");
      setRange({ from, to });
    }
  }

  const chart = METRICS.find((row) => row.key === metric) ?? METRICS[0];
  const comparison = data?.comparison;
  const badPeriod = error instanceof ApiError && error.status === 422;

  return (
    <>
      <div className="cab-filters" data-tour="client-analytics-period">
        <Segmented value={kind} onChange={setKind} options={PERIODS} ariaLabel="Период" />
        {kind === "custom" ? (
          <form className="cab-dates" noValidate onSubmit={applyDates}>
            <div className="form-field">
              <label htmlFor="an-from">С какого дня</label>
              <input
                id="an-from"
                name="from"
                type="date"
                min="2020-01-01"
                max={today()}
                defaultValue={range?.from}
              />
            </div>
            <div className="form-field">
              <label htmlFor="an-to">По какой день</label>
              <input
                id="an-to"
                name="to"
                type="date"
                min="2020-01-01"
                max={today()}
                defaultValue={range?.to ?? today()}
              />
            </div>
            <button className="btn" type="submit">
              Показать
            </button>
            {dateError ? (
              <p className="cab-field-error" role="alert">
                {dateError}
              </p>
            ) : null}
          </form>
        ) : null}
        {campaigns.length > 1 ? (
          <div className="form-field">
            <label htmlFor="an-campaign">Реклама</label>
            <select
              id="an-campaign"
              value={campaignId}
              onChange={(event) => setCampaignId(event.target.value)}
            >
              <option value="">Вся реклама</option>
              {campaigns.map((row) => (
                <option value={row.id} key={row.id}>
                  {row.title}
                </option>
              ))}
            </select>
          </div>
        ) : null}
      </div>

      {error ? (
        <div className="cab-card">
          {badPeriod ? (
            <p role="alert">Такой период посмотреть нельзя. Выберите другие даты.</p>
          ) : (
            <LoadError error={error} onRetry={reload} />
          )}
        </div>
      ) : null}
      {!data && !error ? (
        <div className="cab-card">
          <Skeleton lines={6} />
        </div>
      ) : null}

      {data && !error ? (
        <div className={loading ? "cab-stale is-loading" : "cab-stale"} aria-busy={loading}>
          <section className="cab-card" aria-labelledby="sum-title" data-tour="client-metrics">
            <h2 id="sum-title">Итоги</h2>
            {data.metrics ? (
              <>
                <p className="cab-card__sub">
                  {data.date_from
                    ? `${shortDay(data.date_from)} – ${shortDay(data.date_to)}`
                    : `По ${shortDay(data.date_to)}`}
                  {comparison
                    ? `. Сравниваем с прошлым периодом: ${shortDay(comparison.date_from)} – ${shortDay(comparison.date_to)}`
                    : ""}
                </p>
                {data.incomplete ? <p className="cab-warning">{INCOMPLETE}</p> : null}
                <dl className="cab-metrics">
                  {METRICS.map((row) => {
                    const value = data.metrics?.[row.key] ?? null;
                    return (
                      <div className="cab-metric" key={row.key}>
                        <dt title={row.hint}>{row.label}</dt>
                        <dd className={value === null ? "is-empty" : undefined}>
                          {value === null ? "Пока нет данных" : row.format(value)}
                        </dd>
                        {comparison && value !== null ? (
                          <dd className="cab-metric__change">
                            {changeText(comparison.change_percent[row.key])}
                          </dd>
                        ) : null}
                      </div>
                    );
                  })}
                </dl>
              </>
            ) : (
              <p className="cab-card__sub">
                Пока нет данных. Цифры появятся на следующий день после начала показов.
              </p>
            )}
          </section>

          {data.has_data && data.points.length > 0 ? (
            <section className="cab-card" aria-labelledby="chart-title" data-tour="client-chart">
              <h2 id="chart-title">{chart.label} по дням</h2>
              <Segmented
                value={metric}
                onChange={setMetric}
                options={CHART_METRICS}
                ariaLabel="Показатель на графике"
              />
              <DailyChart
                points={data.points}
                metric={metric}
                title={chart.label}
                format={chart.format}
              />
              <details className="cab-answers">
                <summary>
                  <span>Цифры таблицей</span>
                  <span className="cab-answers__open" aria-hidden="true" />
                </summary>
                <div className="cab-table" role="region" aria-label="Цифры по дням" tabIndex={0}>
                  <table>
                    <thead>
                      <tr>
                        <th scope="col">День</th>
                        {CHART_METRICS.map((row) => (
                          <th scope="col" key={row.value}>
                            {row.label}
                          </th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {[...data.points].reverse().map((point) => (
                        <tr key={point.date}>
                          <th scope="row">{shortDay(point.date)}</th>
                          {CHART_METRICS.map(({ value: key }) => {
                            const value = point[key];
                            return (
                              <td key={key}>
                                {value === null
                                  ? "нет данных"
                                  : key === "spent"
                                    ? money(value)
                                    : count(value)}
                              </td>
                            );
                          })}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </details>
            </section>
          ) : null}

          <section className="cab-card" aria-labelledby="balance-title" data-tour="client-balance">
            <h2 id="balance-title">Остаток в рекламном кабинете</h2>
            {data.ad_accounts.length > 0 ? (
              <ul className="cab-rows">
                {data.ad_accounts.map((account) => (
                  <li key={account.ad_account_id}>
                    <span>
                      №{account.external_id}
                      {account.checked_at ? (
                        <span className="muted">обновлено {humanDate(account.checked_at)}</span>
                      ) : null}
                    </span>
                    <strong>
                      {account.balance_rub === null
                        ? "Пока нет данных"
                        : money(Number(account.balance_rub))}
                    </strong>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="cab-card__sub">
                Остаток появится, когда подключим ваш рекламный кабинет.{" "}
                <a href="#account">Как идёт подключение</a>
              </p>
            )}
          </section>

          <section className="cab-card" aria-labelledby="ads-title" data-tour="client-campaigns">
            <h2 id="ads-title">Ваша реклама</h2>
            {data.campaigns.length > 0 ? (
              <ul className="cab-rows">
                {data.campaigns.map((row) => (
                  <li className="cab-campaign" key={row.campaign_id}>
                    <span className="cab-campaign__head">
                      <strong>
                        {campaigns.find((item) => item.id === row.campaign_id)?.title ?? row.title}
                      </strong>
                      <span className={row.status === "launched" ? "badge badge--accent" : "badge"}>
                        {row.status_title}
                      </span>
                    </span>
                    <span className="cab-campaign__numbers">
                      {row.metrics
                        ? `${money(row.metrics.spent)}, показы: ${count(row.metrics.shows)}, клики: ${count(row.metrics.clicks)}, результаты: ${count(row.metrics.results)}`
                        : "Пока нет данных"}
                      {row.metrics && row.incomplete ? " (неполные данные)" : ""}
                    </span>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="cab-card__sub">
                Реклама ещё не запущена. <a href="#progress">Что происходит сейчас</a>
              </p>
            )}
          </section>
        </div>
      ) : null}
    </>
  );
}
