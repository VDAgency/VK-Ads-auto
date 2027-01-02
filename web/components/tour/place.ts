// Где поставить пояснение, чтобы оно не закрыло подсвеченный элемент и не вышло за экран.

export type Box = { left: number; top: number; right: number; bottom: number };
export type Side = "right" | "bottom" | "top" | "left";
type Size = { width: number; height: number };

const MARGIN = 12;
const GAP = 12;
/** Уже этой ширины пояснение занимает всю строку у нижнего или верхнего края. */
const PHONE = 640;

const clamp = (value: number, min: number, max: number) => Math.max(min, Math.min(value, max));

/** Место для пояснения; `side: null` — рядом места нет, пояснение встаёт у нижнего края. */
export function place(target: Box, card: Size, view: Size, prefer: Side | null) {
  const maxX = view.width - card.width - MARGIN;
  const maxY = view.height - card.height - MARGIN;
  const x = clamp(target.left, MARGIN, Math.max(MARGIN, maxX));
  const y = clamp(target.top, MARGIN, Math.max(MARGIN, maxY));
  const below = target.bottom + GAP;
  const above = target.top - GAP - card.height;
  const phone = view.width < PHONE;

  const spots: Record<Side, { x: number; y: number; ok: boolean }> = phone
    ? {
        bottom: { x: MARGIN, y: maxY, ok: below <= maxY },
        top: { x: MARGIN, y: MARGIN, ok: above >= MARGIN },
        right: { x, y, ok: false },
        left: { x, y, ok: false },
      }
    : {
        right: { x: target.right + GAP, y, ok: target.right + GAP <= maxX },
        bottom: { x, y: below, ok: below >= MARGIN && below <= maxY },
        top: { x, y: above, ok: above >= MARGIN && above <= maxY },
        left: {
          x: target.left - GAP - card.width,
          y,
          ok: target.left - GAP - card.width >= MARGIN,
        },
      };

  // Прежняя сторона первой: при прокрутке пояснение не должно прыгать туда-сюда.
  const order: Side[] = ["right", "bottom", "top", "left"];
  const side = [...(prefer ? [prefer] : []), ...order].find((name) => spots[name].ok) ?? null;
  const spot = side ? spots[side] : { x: phone ? MARGIN : x, y: maxY };
  return {
    side,
    x: spot.x,
    y: spot.y,
    /** Ниже этой линии подсветка ушла бы под пояснение. */
    limit: side ? view.height : maxY - GAP,
  };
}
