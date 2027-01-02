// Строка списка. Со ссылкой кликабельна целиком; без неё это статичный блок, а действия
// живут справа отдельными кнопками: кнопка внутри ссылки недоступна с клавиатуры.

import type { ReactNode } from "react";

export function Row({
  title,
  subtitle,
  side,
  href,
  tour,
}: {
  title: ReactNode;
  subtitle?: ReactNode;
  side?: ReactNode;
  href?: string;
  tour?: string;
}) {
  const content = (
    <>
      <span className="adm-row__main">
        <span className="adm-row__title">{title}</span>
        {subtitle ? <span className="adm-row__meta">{subtitle}</span> : null}
      </span>
      {side ? <span className="adm-row__side">{side}</span> : null}
    </>
  );

  return href ? (
    <a className="adm-row" href={href} data-tour={tour}>
      {content}
    </a>
  ) : (
    <div className="adm-row adm-row--static" data-tour={tour}>
      {content}
    </div>
  );
}
