"use client";

import { useEffect, useId, useLayoutEffect, useRef, useState, type KeyboardEvent } from "react";

import type { Hint } from "./hints";
import { place, type Side } from "./place";

const PAD = 6;
/** Экран перерисовывается: элемент, пропавший на мгновение, подсказку не сбивает. */
const SETTLE_MS = 300;

function find(target: string): HTMLElement | null {
  const all = document.querySelectorAll<HTMLElement>(`[data-tour="${target}"]`);
  return (
    Array.from(all).find((element) => {
      const { width, height } = element.getBoundingClientRect();
      // `checkVisibility` нужен для закрытых `<details>`; в старых браузерах его нет.
      return width > 0 && height > 0 && (element.checkVisibility?.() ?? true);
    }) ?? null
  );
}

const visible = (hints: Hint[]) => hints.filter((hint) => find(hint.target));

/** Подсказка, на которой стоять, когда элемент текущей исчез: следующая или последняя. */
function nearest(hints: Hint[], shown: Hint[], current: Hint | undefined): Hint | undefined {
  const from = current ? hints.indexOf(current) : 0;
  return shown.find((hint) => hints.indexOf(hint) >= from) ?? shown.at(-1);
}

/**
 * Показ подсказок. Родной модальный `<dialog>` делает страницу под собой неактивной, поэтому
 * нажать на подсвеченную кнопку нельзя, а после закрытия фокус возвращается на открыватель.
 */
export function Tour({
  hints,
  helpHref,
  onClose,
}: {
  hints: Hint[];
  /** Где почитать подробнее: ссылка в последней подсказке. */
  helpHref?: string;
  onClose: () => void;
}) {
  const textId = useId();
  const dialogRef = useRef<HTMLDialogElement>(null);
  const holeRef = useRef<HTMLDivElement>(null);
  const cardRef = useRef<HTMLDivElement>(null);
  const primaryRef = useRef<HTMLButtonElement>(null);
  const [shown, setShown] = useState<Hint[]>(() => visible(hints));
  const [current, setCurrent] = useState<Hint | undefined>(shown[0]);

  const index = current ? shown.indexOf(current) : -1;
  const last = index === shown.length - 1;
  const target = current?.target;

  const onCloseRef = useRef(onClose);
  useEffect(() => {
    onCloseRef.current = onClose;
  });

  useLayoutEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    const opener = document.activeElement as HTMLElement | null;
    const scroll = window.scrollY;
    let moved = false;
    const close = () => {
      moved = true;
      onCloseRef.current();
    };
    dialog.showModal();
    primaryRef.current?.focus();
    window.addEventListener("hashchange", close);
    return () => {
      window.removeEventListener("hashchange", close);
      dialog.close();
      document.body.style.paddingBottom = "";
      // Кнопки «заново» после перехода на другой экран уже нет: фокус ставим на заголовок.
      if (!opener?.isConnected || opener === document.body) {
        document.querySelector<HTMLElement>("main h1")?.focus({ preventScroll: true });
      }
      if (!moved) window.scrollTo({ top: scroll, behavior: "instant" });
    };
  }, []);

  // Список живой: данные догружаются, элементы появляются и пропадают.
  useEffect(() => {
    let since = 0;
    let waiting = "";
    const timer = setInterval(() => {
      const found = visible(hints);
      const key = found.map((hint) => hint.target).join();
      if (key === shown.map((hint) => hint.target).join()) {
        waiting = "";
        return;
      }
      if (key !== waiting || !since) {
        waiting = key;
        since = Date.now();
      } else if (Date.now() - since >= SETTLE_MS) {
        setShown(found);
        setCurrent((now) => nearest(hints, found, now));
      }
    }, 100);
    return () => clearInterval(timer);
  }, [hints, shown]);

  // Положение сверяем каждый кадр: так подсветка идёт за прокруткой, поворотом экрана и
  // данными, которые раздвинули страницу, без отдельного слушателя на каждый случай.
  useLayoutEffect(() => {
    const hole = holeRef.current;
    const card = cardRef.current;
    if (!hole || !card) return;
    let side: Side | null = null;
    let anchor = "";
    let drawn = "";
    let frame = 0;

    const draw = () => {
      const view = { width: document.documentElement.clientWidth, height: window.innerHeight };
      const size = { width: card.offsetWidth, height: card.offsetHeight };
      const element = target ? find(target) : null;
      const box = () => {
        const rect = element!.getBoundingClientRect();
        return {
          left: Math.max(2, rect.left - PAD),
          top: rect.top - PAD,
          right: Math.min(view.width - 2, rect.right + PAD),
          bottom: rect.bottom + PAD,
        };
      };

      if (!element) {
        const spot = place({ left: 0, top: 0, right: 0, bottom: 0 }, size, view, null);
        hole.hidden = true;
        card.style.transform = `translate(${spot.x}px, ${Math.max(12, (view.height - size.height) / 2)}px)`;
        drawn = anchor = "";
        return;
      }

      // Прокручиваем сами, только когда сменилась подсказка или сдвинулась страница.
      // Прокрутка человеком сюда не попадает: место на странице при ней то же.
      const rect = element.getBoundingClientRect();
      const now = [rect.top + window.scrollY, rect.width, rect.height, size.height, view.width]
        .concat(view.height)
        .map(Math.round)
        .join();
      if (now !== anchor) {
        anchor = now;
        element.scrollIntoView({ block: "nearest", inline: "center", behavior: "instant" });
        const fits = () => {
          const area = box();
          return area.top >= 0 && area.bottom <= view.height && place(area, size, view, side).side;
        };
        if (!fits()) {
          const by = box().top - 2;
          window.scrollBy({ top: by, behavior: "instant" });
          if (!fits()) {
            // Страница кончилась раньше, чем элемент поднялся над пояснением.
            const short = Math.ceil(box().top - 2);
            if (short > 0) {
              const have = parseFloat(document.body.style.paddingBottom) || 0;
              document.body.style.paddingBottom = `${have + short}px`;
              window.scrollBy({ top: short, behavior: "instant" });
            }
          }
        }
      }

      const area = box();
      const spot = place(area, size, view, side);
      side = spot.side ?? side;
      const top = Math.max(2, area.top);
      const bottom = Math.min(view.height - 2, spot.limit, area.bottom);
      const next = [area.left, top, area.right, bottom, spot.x, spot.y].join();
      if (next === drawn) return;
      drawn = next;
      hole.hidden = bottom - top < 8;
      hole.style.transform = `translate(${area.left}px, ${top}px)`;
      hole.style.width = `${area.right - area.left}px`;
      hole.style.height = `${Math.max(0, bottom - top)}px`;
      card.style.transform = `translate(${spot.x}px, ${spot.y}px)`;
    };

    const loop = () => {
      draw();
      frame = requestAnimationFrame(loop);
    };
    loop();
    return () => cancelAnimationFrame(frame);
  }, [target]);

  // Нажатая кнопка могла исчезнуть вместе с подсказкой («Назад» на первой).
  useEffect(() => {
    if (!cardRef.current?.contains(document.activeElement)) primaryRef.current?.focus();
  }, [target, last]);

  function step(by: 1 | -1) {
    const next = shown[index + by];
    if (next) setCurrent(next);
  }

  function onKeyDown(event: KeyboardEvent) {
    if (event.key === "ArrowRight") step(1);
    else if (event.key === "ArrowLeft") step(-1);
    else if (event.key === "Tab") {
      // Без этого с последней кнопки фокус ушёл бы в строку адреса.
      const items = Array.from(cardRef.current?.querySelectorAll<HTMLElement>("a, button") ?? []);
      const at = items.indexOf(document.activeElement as HTMLElement);
      event.preventDefault();
      items.at((at + (event.shiftKey ? -1 : 1)) % items.length)?.focus();
    }
  }

  return (
    <dialog
      className="tour"
      ref={dialogRef}
      aria-labelledby={`${textId}-title`}
      aria-describedby={textId}
      onKeyDown={onKeyDown}
      onCancel={onClose}
      onClose={() => {
        // Браузер может закрыть окно и без `cancel`. Открытое окно здесь бывает в строгом
        // режиме React: оно закрывается и тут же открывается снова.
        if (!dialogRef.current?.open) onClose();
      }}
      onMouseDown={(event) => {
        // Нажатие мимо пояснения не должно уводить фокус с кнопки.
        if (!cardRef.current?.contains(event.target as Node)) event.preventDefault();
      }}
    >
      <div className="tour__hole" ref={holeRef} key={target} />
      <div className="tour__card" ref={cardRef}>
        <div aria-live="polite" aria-atomic="true">
          <div className="tour__text" key={target ?? "none"}>
            <h2 className="tour__title" id={`${textId}-title`}>
              {current ? current.title : "Подсказок пока нет"}
            </h2>
            <div id={textId}>
              <p>
                {current
                  ? current.text
                  : "Здесь пока нечего показывать. Если экран ещё загружается, подождите немного."}
              </p>
              {current ? (
                <p className="tour__count">
                  <span className="visually-hidden">Подсказка </span>
                  {index + 1} из {shown.length}
                </p>
              ) : null}
            </div>
          </div>
        </div>
        {last && helpHref ? (
          <a className="tour__more" href={helpHref}>
            Подробнее в разделе «Помощь»
          </a>
        ) : null}
        <div className="tour__actions">
          {last ? null : (
            <button className="tour__skip" type="button" onClick={onClose}>
              Пропустить
            </button>
          )}
          {index > 0 ? (
            <button className="btn btn--ghost" type="button" onClick={() => step(-1)}>
              Назад
            </button>
          ) : null}
          <button
            className="btn btn--primary"
            type="button"
            ref={primaryRef}
            onClick={() => (last ? onClose() : step(1))}
          >
            {!current ? "Понятно" : last ? "Готово" : "Далее"}
          </button>
        </div>
      </div>
    </dialog>
  );
}
