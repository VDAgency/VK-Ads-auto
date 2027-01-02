"use client";

import { useEffect, useState } from "react";

import type { Message } from "@/lib/adminAction";
import {
  adminSend,
  errorCode,
  errorText,
  RUNNING_STATUSES,
  STARTABLE_STATUSES,
  type Analytics,
  type CampaignRow,
  type CampaignStopOut,
  type StartPreview,
} from "@/lib/adminApi";
import { ApiError } from "@/lib/api";
import { formatDay, formatNumber, formatRub, plural } from "@/lib/adminFormat";
import { routeHash } from "@/lib/adminRoute";
import { useAdminResource } from "@/lib/useAdminResource";

import { BackLink } from "../ui/BackLink";
import { StatusBadge } from "../ui/Badge";
import { ConfirmDialog } from "../ui/ConfirmDialog";
import { ErrorState } from "../ui/ErrorState";
import { Facts } from "../ui/Facts";
import { Notice } from "../ui/Notice";
import { SkeletonCard } from "../ui/Skeleton";

/** Чем кончилось включение, неизвестно: VK или связь оборвались посередине. */
function isUncertain(error: unknown): boolean {
  if (!(error instanceof ApiError)) return true;
  return error.status >= 500 && errorCode(error) !== "platform_error";
}

/** Отметка «включение отправлено, ответа ещё не видели»: переживает обновление страницы. */
function startMark(id: number) {
  const key = `vk-ads-auto:starting:${id}`;
  const safe = <T,>(work: () => T): T | null => {
    try {
      return work();
    } catch {
      return null; // Хранилище закрыто: останется предупреждение на открытой странице.
    }
  };
  return {
    left: () => safe(() => sessionStorage.getItem(key)) != null,
    put: () => safe(() => sessionStorage.setItem(key, "1")),
    clear: () => safe(() => sessionStorage.removeItem(key)),
  };
}

export function CampaignScreen({ id }: { id: number }) {
  const [state, reload] = useAdminResource<StartPreview>(`/campaigns/${id}/start-preview`);
  const [all, reloadAll] = useAdminResource<{ items: CampaignRow[] }>("/campaigns");
  const [results, reloadResults] = useAdminResource<Analytics>(
    `/analytics?period=all&campaign_id=${id}`,
  );
  const [dialog, setDialog] = useState<"start" | "stop" | null>(null);
  const [message, setMessage] = useState<Message>(null);
  /** Включение оборвалось: показы могут идти, что бы ни было записано у нас. */
  const [maybeRunning, setMaybeRunning] = useState(false);
  /** То же после обновления страницы: ответа на включение здесь уже не дождаться. */
  const [unanswered, setUnanswered] = useState(() => startMark(id).left());

  // Ядро уже знает, что показы идут: дальше верим ему, иначе отметка соврёт после остановки.
  const confirmed = state.status === "ready" && RUNNING_STATUSES.has(state.data.status);
  useEffect(() => {
    if (!unanswered || !confirmed) return;
    startMark(id).clear();
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setUnanswered(false);
  }, [id, unanswered, confirmed]);

  const back = <BackLink label="К кампаниям" href={routeHash.campaigns()} />;
  if (state.status === "loading") {
    return (
      <>
        {back}
        <SkeletonCard />
      </>
    );
  }
  if (state.status === "error") {
    return (
      <>
        {back}
        <ErrorState title="Не получилось открыть кампанию." error={state.error} onRetry={reload} />
      </>
    );
  }

  const campaign = state.data;
  const row = all.status === "ready" ? all.data.items.find((item) => item.id === id) : undefined;
  const running = RUNNING_STATUSES.has(campaign.status);
  const unsure = maybeRunning || (unanswered && !running);
  const draftOnly = campaign.blocker_code === "stub_campaign";
  const startable = STARTABLE_STATUSES.has(campaign.status) && !draftOnly;
  const conditions: [string, React.ReactNode][] = [
    [
      "Бюджет в день",
      campaign.daily_budget_rub == null
        ? "не указан"
        : `до ${formatRub(campaign.daily_budget_rub)}`,
    ],
    [
      "Срок",
      campaign.term_days == null ? "не указан" : plural(campaign.term_days, "день", "дня", "дней"),
    ],
    ["Последний день показов", campaign.end_date ? formatDay(campaign.end_date) : "не указан"],
    [
      "Рекламный кабинет",
      campaign.ad_account_title
        ? `${campaign.ad_account_title}, № ${campaign.ad_account_external_id}`
        : "не указан",
    ],
  ];

  /** Ответ получен, гадать больше не о чем. */
  function settled() {
    startMark(id).clear();
    setMaybeRunning(false);
    setUnanswered(false);
  }

  function refresh() {
    reload();
    reloadAll();
  }

  return (
    <>
      {back}
      <section className="adm-card">
        <div className="adm-card__head">
          <h2 className="adm-client__name">Кампания №{id}</h2>
          <StatusBadge status={campaign.status} inVk={!draftOnly} />
        </div>
        <p className="adm-card__note">{campaign.name}</p>
        {row ? (
          <p>
            {row.client_id ? (
              <a href={routeHash.client(row.client_id, "ads")}>
                {row.client_name || "Карточка клиента"}
              </a>
            ) : (
              row.client_name
            )}
            {", "}
            <a href={routeHash.launch(row.brief_id)}>анкета №{row.brief_id}</a>
          </p>
        ) : null}

        <Facts items={conditions} />
        <Notice message={message} />

        {unsure ? (
          <p className="adm-warn" role="alert">
            <strong>Показы могут идти и тратить деньги.</strong> Чем кончилось включение,
            неизвестно. Остановите показы здесь или проверьте кампанию в рекламном кабинете VK.
          </p>
        ) : null}
        {draftOnly ? (
          <p className="adm-warn">
            <strong>Включать пока нечего.</strong> {campaign.blocker_message}{" "}
            {row ? <a href={routeHash.launch(row.brief_id)}>Открыть анкету</a> : null}
          </p>
        ) : null}
        {startable && !campaign.can_start ? (
          <p className="adm-warn">
            <strong>Включить показы пока нельзя.</strong>{" "}
            {campaign.blocker_message ?? "Обновите страницу или обратитесь к разработчику."}
          </p>
        ) : null}
        {campaign.status === "failed" ? (
          <p className="adm-warn">
            Кампания не создалась, показов не было.{" "}
            {row ? <a href={routeHash.launch(row.brief_id)}>Создать заново из анкеты</a> : null}
          </p>
        ) : null}

        <div className="adm-actions">
          {startable ? (
            <button
              className="btn btn--primary"
              type="button"
              disabled={!campaign.can_start}
              onClick={() => setDialog("start")}
              data-tour="campaign-start"
            >
              Включить показы
            </button>
          ) : null}
          {running || unsure ? (
            <button
              className="btn btn--danger"
              type="button"
              onClick={() => setDialog("stop")}
              data-tour="campaign-stop"
            >
              Остановить показы
            </button>
          ) : null}
        </div>
      </section>

      <section className="adm-card">
        <div className="adm-card__head">
          <h3 className="adm-subtitle">Результаты за всё время</h3>
          <a className="adm-push" href={routeHash.analytics({ campaign: id })}>
            Подробно в аналитике
          </a>
        </div>
        {results.status === "loading" ? <p className="adm-hint">Загружаем…</p> : null}
        {results.status === "error" ? (
          <ErrorState error={results.error} onRetry={reloadResults} />
        ) : null}
        {results.status === "ready" ? (
          results.data.metrics ? (
            <Facts
              items={[
                ["Расход", formatRub(results.data.metrics.spent)],
                ["Показы", formatNumber(results.data.metrics.shows)],
                ["Клики", formatNumber(results.data.metrics.clicks)],
                ["Результаты", formatNumber(results.data.metrics.results)],
              ]}
            />
          ) : (
            <p className="adm-hint">Пока нет данных. Они появятся после начала показов.</p>
          )
        ) : null}
      </section>

      {dialog === "start" ? (
        <ConfirmDialog
          title="Включить показы?"
          confirmLabel="Включить показы"
          busyLabel="Включаем…"
          onClose={() => setDialog(null)}
          onConfirm={async () => {
            startMark(id).put();
            try {
              await adminSend("POST", `/campaigns/${id}/start`);
            } catch (error) {
              // Ядро могло записать другое состояние: экран должен показать его.
              refresh();
              if (!isUncertain(error)) {
                if (!unsure) startMark(id).clear();
                throw error;
              }
              setDialog(null);
              setMaybeRunning(true);
              setMessage({ text: errorText(error), ok: false });
              return;
            }
            setDialog(null);
            settled();
            setMessage({
              text: "Показы включены. Сначала рекламу проверит VK, затем она начнёт показываться.",
              ok: true,
            });
            refresh();
          }}
        >
          <p>С этого момента тратятся деньги из рекламного кабинета. Проверьте условия:</p>
          <Facts
            items={row ? [["Клиент", row.client_name ?? "без имени"], ...conditions] : conditions}
          />
        </ConfirmDialog>
      ) : null}
      {dialog === "stop" ? (
        <ConfirmDialog
          title="Остановить показы?"
          confirmLabel="Остановить показы"
          busyLabel="Останавливаем…"
          danger
          onClose={() => setDialog(null)}
          onConfirm={async () => {
            let result: CampaignStopOut;
            try {
              result = await adminSend<CampaignStopOut>("POST", `/campaigns/${id}/stop`);
            } catch (error) {
              refresh();
              throw error;
            }
            setDialog(null);
            settled();
            setMessage({ text: result.message, ok: true });
            refresh();
          }}
        >
          <p>
            Реклама перестанет показываться, деньги перестанут тратиться. Включить её снова можно в
            любой момент до конца срока.
          </p>
        </ConfirmDialog>
      ) : null}
    </>
  );
}
