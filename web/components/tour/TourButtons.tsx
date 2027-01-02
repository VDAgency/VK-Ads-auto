"use client";

// Кнопки живут в шапке, помощи и профиле, а показ — в корне экрана. Событие связывает их
// без протаскивания функции через все компоненты.

import { QuestionIcon } from "./QuestionIcon";

export const TOUR_EVENT = "tour:start";
export type TourKind = "screen" | "full";

function start(kind: TourKind) {
  window.dispatchEvent(new CustomEvent<TourKind>(TOUR_EVENT, { detail: kind }));
}

/** «?»: подсказки только текущего экрана. */
export function TourButton({ tour }: { tour: string }) {
  return (
    <button
      className="tour-help"
      type="button"
      aria-label="Подсказки по этому экрану"
      title="Подсказки по этому экрану"
      data-tour={tour}
      onClick={() => start("screen")}
    >
      <QuestionIcon />
    </button>
  );
}

/** Общий показ с самого начала. */
export function TourRestart() {
  return (
    <button className="btn" type="button" onClick={() => start("full")}>
      Показать подсказки заново
    </button>
  );
}
