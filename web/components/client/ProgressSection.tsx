"use client";

import { useCallback } from "react";

import { LoadError, Skeleton } from "@/components/client/LoadState";
import { apiFetch, withToken, type ClientBrief, type ClientProgress } from "@/lib/api";
import { humanDate } from "@/lib/humanDate";
import { useLoad } from "@/lib/useLoad";

const VARIANT_RU: Record<string, string> = {
  individual: "Частное лицо",
  community: "Бизнес",
};

const STEP_CLASS = { done: "is-done", current: "is-current", pending: "is-todo" } as const;

/** Куда вести с карточки «Что дальше» на каждом этапе. */
const STAGE_LINK: Partial<Record<ClientProgress["stage"], { href: string; text: string }>> = {
  connecting: { href: "#account", text: "Открыть рекламный кабинет" },
  preparing: { href: "#materials", text: "Добавить фото или видео" },
  running: { href: "#analytics", text: "Посмотреть аналитику" },
  stopped: { href: "#analytics", text: "Посмотреть аналитику" },
};

/** Раздел «Ход работы»: что сейчас, что дальше, ответы из анкет и ещё одна анкета. */
export function ProgressSection({ token }: { token: string | null }) {
  const progress = useLoad(
    useCallback(() => apiFetch<ClientProgress>(withToken("/cabinet/progress", token)), [token]),
  );
  const briefs = useLoad(
    useCallback(
      () =>
        apiFetch<{ items: ClientBrief[] }>(withToken("/cabinet/briefs", token)).then(
          (data) => data.items,
        ),
      [token],
    ),
  );

  const link = progress.data ? STAGE_LINK[progress.data.stage] : undefined;
  // «Реклама остановлена» впереди идущей рекламы только пугает: показываем, когда случилось.
  const steps = (progress.data?.steps ?? []).filter(
    (step) => step.key !== "stopped" || step.status !== "pending",
  );
  const noBriefs = briefs.data?.length === 0;

  return (
    <>
      <section className="cab-card" aria-labelledby="next-title" data-tour="client-progress">
        {progress.error ? <LoadError error={progress.error} onRetry={progress.reload} /> : null}
        {!progress.data && !progress.error ? <Skeleton lines={5} /> : null}
        {progress.data ? (
          <>
            <div className="cab-next" data-tour="client-next-step">
              <h2 id="next-title">{progress.data.stage_title}</h2>
              <p>
                <strong>Что дальше:</strong> {progress.data.next_step}
              </p>
              {link && !noBriefs ? (
                <a className="btn" href={link.href}>
                  {link.text}
                </a>
              ) : null}
            </div>
            <ol className="track">
              {steps.map((step, index) => (
                <li
                  className={`track__step ${STEP_CLASS[step.status]}`}
                  aria-current={step.status === "current" ? "step" : undefined}
                  key={step.key}
                >
                  <span className="track__dot" aria-hidden="true">
                    {index + 1}
                  </span>
                  <div className="track__title">
                    {step.title}
                    {step.status === "done" ? (
                      <span className="visually-hidden">, готово</span>
                    ) : null}
                  </div>
                </li>
              ))}
            </ol>
          </>
        ) : null}
      </section>

      <section className="cab-card" aria-labelledby="briefs-title" data-tour="client-briefs">
        <h2 id="briefs-title">Ваши анкеты</h2>
        {briefs.error ? <LoadError error={briefs.error} onRetry={briefs.reload} /> : null}
        {!briefs.data && !briefs.error ? <Skeleton /> : null}
        {noBriefs ? (
          <p className="cab-card__sub">
            Анкет пока нет. Заполните первую: по ответам мы настроим рекламу.
          </p>
        ) : null}
        {briefs.data?.map((brief) => (
          <details className="cab-answers" key={brief.id}>
            <summary>
              <span>
                Анкета №{brief.id}
                <span className="muted">
                  {VARIANT_RU[brief.variant] ?? brief.variant}, {humanDate(brief.created_at)}
                </span>
              </span>
              <span className="cab-answers__open" aria-hidden="true" />
            </summary>
            {brief.answers.length > 0 ? (
              <dl className="cab-contacts">
                {brief.answers.map((answer) => (
                  <div key={answer.label}>
                    <dt>{answer.label}</dt>
                    <dd>{answer.value}</dd>
                  </div>
                ))}
              </dl>
            ) : (
              <p className="cab-card__sub">Ответов нет.</p>
            )}
            <p className="muted">Что-то изменилось? Напишите специалисту, он поправит.</p>
          </details>
        ))}

        <div className="cab-more" data-tour="client-new-brief">
          <h3>{noBriefs ? "Заполнить анкету" : "Нужна ещё одна реклама?"}</h3>
          <p className="cab-card__sub">
            {noBriefs
              ? "Выберите, от чьего имени будет реклама."
              : "Заполните ещё одну анкету, например для другого сообщества."}
          </p>
          <div className="cab-actions">
            <a className="btn" href={withToken("/brief-individual.html?from=cabinet", token)}>
              Для частного лица
            </a>
            <a className="btn" href={withToken("/brief-community.html?from=cabinet", token)}>
              Для бизнеса
            </a>
          </div>
        </div>
      </section>
    </>
  );
}
