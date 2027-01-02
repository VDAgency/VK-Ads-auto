// Дорожка мастера: все шаги видны сразу, текущий раскрыт, пройденные сворачиваются в строку
// с выбранным значением. Пройденный шаг — кнопка назад, будущий — просто подпись.

import type { ReactNode, RefObject } from "react";

export type WizardStepId = "fields" | "cabinet" | "goal" | "ad" | "confirm";

const STEP_TITLES: Record<WizardStepId, string> = {
  fields: "Анкета",
  cabinet: "Рекламный кабинет",
  goal: "Цель рекламы",
  ad: "Объявление",
  confirm: "Проверка и создание",
};

export function StepTrack({
  steps,
  current,
  summaries,
  onJump,
  headingRef,
  children,
}: {
  steps: WizardStepId[];
  current: WizardStepId;
  /** Краткое значение, выбранное на пройденном шаге (например, название кабинета). */
  summaries: Partial<Record<WizardStepId, string>>;
  onJump: (step: WizardStepId) => void;
  /** Заголовок текущего шага — сюда переходит фокус при смене шага. */
  headingRef: RefObject<HTMLHeadingElement | null>;
  /** Содержимое текущего (раскрытого) шага. */
  children: ReactNode;
}) {
  const currentIndex = steps.indexOf(current);

  return (
    <ol className="wiz" data-tour="wizard">
      {steps.map((step, index) => {
        const isDone = index < currentIndex;
        const isCurrent = index === currentIndex;
        const status = isDone ? "done" : isCurrent ? "current" : "todo";
        const summary = summaries[step];

        return (
          <li className={`wiz-step is-${status}`} key={step}>
            {isDone ? (
              <button
                type="button"
                className="wiz-step__head"
                onClick={() => onJump(step)}
                aria-label={
                  summary
                    ? `${STEP_TITLES[step]}: ${summary}. Вернуться и изменить`
                    : `${STEP_TITLES[step]}. Вернуться`
                }
              >
                <span className="wiz-step__dot" aria-hidden="true">
                  <svg width="14" height="14" viewBox="0 0 24 24" fill="none">
                    <path
                      d="M5 12.5l4.5 4.5L19 7.5"
                      stroke="currentColor"
                      strokeWidth="3"
                      strokeLinecap="round"
                      strokeLinejoin="round"
                    />
                  </svg>
                </span>
                <span className="wiz-step__label">
                  <span className="wiz-step__title">{STEP_TITLES[step]}</span>
                  {summary ? <span className="wiz-step__value">{summary}</span> : null}
                </span>
              </button>
            ) : (
              <div className="wiz-step__head wiz-step__head--static">
                <span className="wiz-step__dot" aria-hidden="true">
                  {index + 1}
                </span>
                <span className="wiz-step__label">
                  {isCurrent ? (
                    <h3 className="wiz-step__title" tabIndex={-1} ref={headingRef}>
                      {STEP_TITLES[step]}
                    </h3>
                  ) : (
                    <span className="wiz-step__title">{STEP_TITLES[step]}</span>
                  )}
                </span>
              </div>
            )}

            {isCurrent ? <div className="wiz-step__body">{children}</div> : null}
          </li>
        );
      })}
    </ol>
  );
}
