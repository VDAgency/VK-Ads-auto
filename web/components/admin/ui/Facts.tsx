import type { ReactNode } from "react";

/** Пары «подпись: значение» для карточек и окон подтверждения. */
export function Facts({ items }: { items: [label: string, value: ReactNode][] }) {
  return (
    <dl className="adm-facts">
      {items.map(([label, value]) => (
        <div key={label}>
          <dt>{label}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}
