"use client";

import type { ReactNode } from "react";

import { useAction } from "@/lib/adminAction";
import {
  adminSend,
  errorCode,
  errorField,
  errorText,
  type AdAccount,
  type LaunchGoal,
  type LaunchOutcome,
  type LaunchPreview,
  type Material,
} from "@/lib/adminApi";
import { formatBalance, formatDay, formatRub } from "@/lib/adminFormat";
import { fieldLabels } from "@/lib/adminForms";
import { useAdminResource } from "@/lib/useAdminResource";

import { ErrorState } from "../ui/ErrorState";
import { Facts } from "../ui/Facts";
import { Notice } from "../ui/Notice";
import { SkeletonRows } from "../ui/Skeleton";
import type { AdDraft } from "./AdStep";
import type { WizardStepId } from "./StepTrack";

function accountOwner(account: AdAccount, preview: LaunchPreview): string {
  if (preview.ad_account_client_id == null) return "общий, проверьте, что счёт тот";
  return `закреплён за клиентом ${preview.ad_account_client_name ?? account.client_name ?? ""}`.trim();
}

/** Последний шаг: всё, что уйдёт в VK, и единственная кнопка создания. */
export function ConfirmStep({
  briefId,
  account,
  goal,
  ad,
  relaunch,
  onStep,
  onHashtagsError,
  onAlreadyExists,
  onCreated,
}: {
  briefId: number;
  account: AdAccount;
  /** `null` — продвигаем готовый пост: цель и объявление выбирать не нужно. */
  goal: LaunchGoal | null;
  ad: { material: Material | null; draft: AdDraft } | null;
  /** Специалист согласился на вторую кампанию по той же анкете. */
  relaunch: boolean;
  onStep: (step: WizardStepId) => void;
  onHashtagsError: (text: string) => void;
  onAlreadyExists: () => void;
  onCreated: (outcome: LaunchOutcome) => void;
}) {
  const params = new URLSearchParams({ ad_account_id: String(account.id) });
  if (goal) params.set("goal", goal.code);
  const [state, reload] = useAdminResource<LaunchPreview>(
    `/briefs/${briefId}/launch-preview?${params}`,
  );
  const { busy, message, run } = useAction();

  function create() {
    void run(
      async () => {
        const common = { ad_account_id: account.id, allow_relaunch: relaunch };
        try {
          onCreated(
            ad
              ? await adminSend<LaunchOutcome>("POST", `/briefs/${briefId}/creative`, {
                  ...common,
                  material_id: ad.material?.id,
                  goal: goal?.code,
                  title: ad.draft.title.trim(),
                  body: ad.draft.body.trim(),
                  hashtags: ad.draft.hashtags.trim(),
                })
              : await adminSend<LaunchOutcome>("POST", `/briefs/${briefId}/launch`, common),
          );
        } catch (error) {
          const code = errorCode(error);
          if (code === "campaign_already_exists") onAlreadyExists();
          else if (code?.startsWith("hashtags_")) onHashtagsError(errorText(error));
          throw error;
        }
      },
      (error) => {
        const missing = errorField(error, "missing");
        return Array.isArray(missing) && missing.length
          ? `В анкете не хватает ответов: ${fieldLabels(missing.map(String))}. Вернитесь к первому шагу и заполните их.`
          : errorText(error);
      },
    );
  }

  if (state.status === "loading") return <SkeletonRows count={4} />;
  if (state.status === "error") {
    const missing = errorField(state.error, "missing");
    return (
      <>
        {Array.isArray(missing) && missing.length ? (
          <p className="adm-warn">
            В анкете не хватает ответов: {fieldLabels(missing.map(String))}.
          </p>
        ) : (
          <ErrorState title="Не получилось собрать условия." error={state.error} onRetry={reload} />
        )}
        <button className="btn" type="button" onClick={() => onStep("fields")}>
          Вернуться к анкете
        </button>
      </>
    );
  }

  const preview = state.data;
  const facts: [string, ReactNode][] = [
    ["Клиент", preview.client_name || "не указан"],
    ["ИНН", preview.client_tax_id || "не указан"],
    ["Куда ведём", preview.object_url || "не указано"],
    ["Площадка", preview.surface_title || "не определена"],
    ["Цель", preview.goal_title],
    ["Бюджет", preview.budget_text || "не указан"],
    ["Срок", preview.term_text || "не указан"],
    [
      "В день",
      preview.daily_budget_rub == null
        ? "не посчитать"
        : `до ${formatRub(preview.daily_budget_rub)}`,
    ],
    ["Последний день", preview.end_date ? formatDay(preview.end_date) : "не определён"],
    [
      "Рекламный кабинет",
      <span key="cabinet">
        {preview.ad_account_title}, № {preview.ad_account_external_id}
        <span className="adm-card__note">{accountOwner(account, preview)}</span>
      </span>,
    ],
    ["Баланс", formatBalance(preview.ad_account_balance_rub)],
  ];
  if (ad) {
    facts.push(["Файл", ad.material?.name ?? "не выбран"]);
    if (ad.draft.title) facts.push(["Заголовок", ad.draft.title]);
    if (ad.draft.body) facts.push(["Текст", ad.draft.body]);
    if (ad.draft.hashtags) facts.push(["Хэштеги", ad.draft.hashtags]);
  }

  // Отказ ядра здесь известен заранее: кнопка, которая точно не сработает, только злит.
  const blocker: { text: string; step: WizardStepId; label: string } | null =
    preview.client_mismatch
      ? {
          text: "Этот рекламный кабинет закреплён за другим клиентом, деньги спишутся не с того счёта.",
          step: "cabinet",
          label: "Выбрать другой рекламный кабинет",
        }
      : !preview.end_date
        ? {
            text: "Не понятен срок рекламы. Впишите его в анкету, например «2 недели» или «10 дней».",
            step: "fields",
            label: "Исправить в анкете",
          }
        : preview.budget_below_minimum
          ? {
              text: `Бюджет в день меньше, чем разрешает площадка: нужно не меньше ${formatRub(preview.min_daily_budget_rub)}. Увеличьте бюджет или сократите срок.`,
              step: "fields",
              label: "Исправить в анкете",
            }
          : null;

  return (
    <>
      <Facts items={facts} />
      {blocker ? (
        <div className="adm-warn" role="alert">
          <p>{blocker.text}</p>
          <button className="btn" type="button" onClick={() => onStep(blocker.step)}>
            {blocker.label}
          </button>
        </div>
      ) : null}
      {!blocker && preview.balance_below_daily_budget ? (
        <p className="adm-warn">
          <strong>На рекламном кабинете мало денег.</strong> Баланс меньше бюджета на день. Создать
          кампанию можно, но перед включением показов пополните его.
        </p>
      ) : null}
      <Notice message={message} />
      <div className="adm-actions">
        <button
          className="btn btn--primary"
          type="button"
          disabled={busy || blocker != null}
          onClick={create}
          data-tour="campaign-create"
        >
          {busy ? "Создаём…" : "Создать кампанию"}
        </button>
      </div>
      <p className="adm-hint">Показы не начнутся: их включают отдельно, после создания.</p>
    </>
  );
}
