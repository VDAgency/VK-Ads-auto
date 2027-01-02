"use client";

// Мастер создания кампании: анкета → рекламный кабинет → цель → объявление → проверка.
// «Цель» и «Объявление» пропускаются для готовых постов (`surface_needs_creative === false`).
// Мастер только создаёт кампанию, показы включаются отдельно на её странице.

import { useEffect, useRef, useState } from "react";

import {
  RUNNING_STATUSES,
  STATUS_RU,
  type AdAccount,
  type BriefCard,
  type LaunchGoal,
  type LaunchOutcome,
  type Material,
  type MaterialsOut,
} from "@/lib/adminApi";
import { routeHash } from "@/lib/adminRoute";
import { useAdminResource } from "@/lib/useAdminResource";

import { BriefAnswers } from "../clients/BriefAnswers";
import { ConfirmDialog } from "../ui/ConfirmDialog";
import { AdStep, type AdDraft } from "./AdStep";
import { CabinetStep } from "./CabinetStep";
import { ConfirmStep } from "./ConfirmStep";
import { GoalStep } from "./GoalStep";
import { StepTrack, type WizardStepId } from "./StepTrack";

/** Незавершённые кампании: по той же анкете вторую создают только осознанно. */
const UNFINISHED = new Set(["prepared", "launched", "moderation", "active"]);

export function LaunchWizard({
  card,
  materialId,
  onCardUpdate,
  onReload,
}: {
  card: BriefCard;
  /** Файл, с которым пришли из «Материалов». */
  materialId: number | null;
  onCardUpdate: (card: BriefCard) => void;
  onReload: () => void;
}) {
  const needsAd = card.surface_needs_creative !== false;
  const steps: WizardStepId[] = needsAd
    ? ["fields", "cabinet", "goal", "ad", "confirm"]
    : ["fields", "cabinet", "confirm"];

  const [step, setStep] = useState<WizardStepId>("fields");
  const [account, setAccount] = useState<AdAccount | null>(null);
  const [goal, setGoal] = useState<LaunchGoal | null>(null);
  const [draft, setDraft] = useState<AdDraft>({ title: "", body: "", hashtags: "" });
  const [chosen, setChosen] = useState<Material | null>(null);
  const [hashtagsError, setHashtagsError] = useState<string | null>(null);
  const [created, setCreated] = useState<LaunchOutcome | null>(null);
  const [relaunch, setRelaunch] = useState(false);
  /** Ядро отказало: у анкеты идёт более ранняя кампания, хотя последняя уже остановлена. */
  const [refused, setRefused] = useState(false);
  const [askRelaunch, setAskRelaunch] = useState(false);

  const [materials, reloadMaterials] = useAdminResource<MaterialsOut>(
    needsAd && card.client.id ? `/clients/${card.client.id}/materials` : null,
  );
  const preset =
    materialId && materials.status === "ready"
      ? materials.data.items.find((item) => item.id === materialId)
      : undefined;
  const material = chosen ?? preset ?? null;

  // Фокус на заголовок нового шага, но не при открытии: там он принадлежит странице.
  const headingRef = useRef<HTMLHeadingElement>(null);
  const openedStep = useRef(step);
  useEffect(() => {
    if (openedStep.current === step) return;
    openedStep.current = step;
    headingRef.current?.focus();
  }, [step]);

  const next = (from: WizardStepId) => setStep(steps[steps.indexOf(from) + 1]);

  if (created) return <Created outcome={created} />;

  const existing = card.campaign_status;
  // Подготовленную без VK кампанию создают заново, второй в VK от этого не появится.
  const draftOnly = existing === "prepared" && card.campaign_in_vk === false;
  const unfinished = existing && UNFINISHED.has(existing) && !draftOnly;
  if ((unfinished || refused) && !relaunch) {
    return (
      <>
        <div className="adm-next">
          <p>
            <strong>По этой анкете уже есть кампания.</strong>{" "}
            {unfinished
              ? `Её состояние: ${(STATUS_RU[existing] ?? "неизвестно").toLowerCase()}.`
              : "Она ещё не завершена, посмотрите её в списке."}
          </p>
          <div className="adm-actions">
            {card.client.id ? (
              <a className="btn btn--primary" href={routeHash.client(card.client.id, "ads")}>
                Открыть кампании клиента
              </a>
            ) : (
              <a className="btn btn--primary" href={routeHash.campaigns()}>
                Открыть кампании
              </a>
            )}
            <button className="btn" type="button" onClick={() => setAskRelaunch(true)}>
              Создать ещё одну
            </button>
          </div>
        </div>
        <h3 className="adm-subtitle">Ответы анкеты</h3>
        <BriefAnswers card={card} onSaved={onCardUpdate} />
        {askRelaunch ? (
          <ConfirmDialog
            title="Создать ещё одну кампанию?"
            confirmLabel="Создать ещё одну"
            busyLabel="Открываем…"
            onClose={() => setAskRelaunch(false)}
            onConfirm={async () => {
              setAskRelaunch(false);
              setRelaunch(true);
            }}
          >
            <p>
              Прежняя кампания останется как есть. Если включить обе, деньги будут тратиться на
              каждую.
            </p>
          </ConfirmDialog>
        ) : null}
      </>
    );
  }

  return (
    <>
      <p className="visually-hidden" role="status">
        {`Шаг ${steps.indexOf(step) + 1} из ${steps.length}`}
      </p>
      <StepTrack
        steps={steps}
        current={step}
        summaries={{ cabinet: account?.title, goal: goal?.title, ad: material?.name }}
        onJump={setStep}
        headingRef={headingRef}
      >
        {step === "fields" ? (
          <>
            {card.surface_title ? (
              <p>
                Реклама поведёт сюда: <strong>{card.surface_title}</strong>. Если это не так,
                исправьте ответ «Куда привлекаем».
              </p>
            ) : null}
            <div className="adm-actions">
              <button
                className="btn btn--primary"
                type="button"
                onClick={() => next("fields")}
                data-tour="wizard-next"
              >
                Всё верно, дальше
              </button>
            </div>
            <BriefAnswers card={card} onSaved={onCardUpdate} />
          </>
        ) : null}

        {step === "cabinet" ? (
          <CabinetStep
            clientId={card.client.id}
            selected={account}
            onPicked={(picked) => {
              setAccount(picked);
              next("cabinet");
            }}
          />
        ) : null}

        {step === "goal" ? (
          <GoalStep
            selected={goal}
            onPicked={(picked) => {
              setGoal(picked);
              next("goal");
            }}
          />
        ) : null}

        {step === "ad" && card.client.id ? (
          <AdStep
            clientId={card.client.id}
            briefId={card.brief_id}
            materials={materials}
            onReloadMaterials={reloadMaterials}
            material={material}
            onMaterial={setChosen}
            draft={draft}
            onDraft={(change) => {
              setDraft(change);
              setHashtagsError(null);
            }}
            hashtagsError={hashtagsError}
            onContinue={() => next("ad")}
          />
        ) : null}

        {step === "confirm" && account ? (
          <ConfirmStep
            briefId={card.brief_id}
            account={account}
            goal={needsAd ? goal : null}
            ad={needsAd ? { material, draft } : null}
            relaunch={relaunch}
            onStep={setStep}
            onHashtagsError={(text) => {
              setHashtagsError(text);
              setStep("ad");
            }}
            onAlreadyExists={() => {
              // Кампанию успели создать в другом окне или в боте: покажем её.
              setRelaunch(false);
              setRefused(true);
              onReload();
            }}
            onCreated={(outcome) => {
              setCreated(outcome);
              // Бейдж в шапке показывал бы состояние прежней кампании.
              onReload();
            }}
          />
        ) : null}
      </StepTrack>
    </>
  );
}

function Created({ outcome }: { outcome: LaunchOutcome }) {
  const failed = outcome.campaign_status === "failed";
  // Автозапуск либо VK не подтвердил остановку: «показы выключены» было бы неправдой.
  const running = RUNNING_STATUSES.has(outcome.campaign_status);
  const title = failed
    ? "Кампания не создалась"
    : !outcome.in_vk
      ? "Подготовлена, в VK не создана"
      : running
        ? "Показы уже могут идти"
        : "Кампания создана, показы выключены";
  const ref = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    ref.current?.focus();
  }, []);

  return (
    <div className="adm-next">
      <div>
        <h3 className="adm-subtitle" tabIndex={-1} ref={ref}>
          {title}
        </h3>
        <p className="adm-pre">{outcome.message}</p>
      </div>
      <div className="adm-actions">
        <a className="btn btn--primary" href={routeHash.campaign(outcome.campaign_id)}>
          {failed || running || !outcome.in_vk ? "Открыть кампанию" : "Перейти к включению показов"}
        </a>
      </div>
    </div>
  );
}
