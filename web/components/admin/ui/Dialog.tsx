"use client";

import {
  useEffect,
  useId,
  useRef,
  type KeyboardEvent as ReactKeyboardEvent,
  type ReactNode,
} from "react";

/**
 * Диалог поверх содержимого админки: карточка, крестик, затемнение.
 *
 * Доступность (WAI-ARIA APG, как в `LoginModal`): ловушка фокуса внутри
 * карточки, Esc закрывает, после закрытия фокус возвращается на открыватель.
 */
export function Dialog({
  title,
  sub,
  onClose: close,
  locked = false,
  children,
}: {
  title: string;
  sub?: string;
  onClose: () => void;
  /** Идёт запрос: закрыть окно сейчас значит не увидеть, чем он кончился. */
  locked?: boolean;
  children: ReactNode;
}) {
  const titleId = useId();
  const onClose = () => {
    if (!locked) close();
  };
  const cardRef = useRef<HTMLDivElement>(null);
  // Родитель обычно передаёт новую функцию на каждый рендер. Держим её в ref,
  // чтобы эффект ниже не перезапускался и не выдёргивал фокус из поля.
  const onCloseRef = useRef(onClose);
  useEffect(() => {
    onCloseRef.current = onClose;
  });

  useEffect(() => {
    const opener = document.activeElement as HTMLElement | null;
    document.body.style.overflow = "hidden";
    const onKeyDown = (event: globalThis.KeyboardEvent) => {
      // Поверх окна может стоять вход в панель: Esc тогда не для нас.
      if (event.key === "Escape" && !cardRef.current?.closest("[inert]")) onCloseRef.current();
    };
    document.addEventListener("keydown", onKeyDown);
    // Сразу в поле, если оно есть; иначе — на крестик.
    const timer = setTimeout(() => {
      const card = cardRef.current;
      (
        card?.querySelector<HTMLElement>("input, select, textarea") ?? card?.querySelector("button")
      )?.focus();
    }, 20);
    return () => {
      document.body.style.overflow = "";
      document.removeEventListener("keydown", onKeyDown);
      clearTimeout(timer);
      opener?.focus();
    };
  }, []);

  /** Ловушка фокуса: Tab ходит по кругу внутри карточки. */
  function handleCardKeyDown(event: ReactKeyboardEvent<HTMLDivElement>) {
    if (event.key !== "Tab" || !cardRef.current) return;
    const focusable = Array.from(
      cardRef.current.querySelectorAll<HTMLElement>(
        'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
      ),
    ).filter((el) => el.offsetParent !== null);
    if (!focusable.length) return;
    const first = focusable[0];
    const last = focusable[focusable.length - 1];
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  }

  return (
    <div className="adm-dialog" role="dialog" aria-modal="true" aria-labelledby={titleId}>
      <div className="adm-dialog__backdrop" onClick={onClose}></div>

      <div className="adm-dialog__card" ref={cardRef} onKeyDown={handleCardKeyDown}>
        <button
          className="adm-dialog__close"
          type="button"
          aria-label="Закрыть окно"
          onClick={onClose}
        >
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true">
            <path
              d="M6 6l12 12M18 6 6 18"
              stroke="currentColor"
              strokeWidth="2.2"
              strokeLinecap="round"
            />
          </svg>
        </button>

        <div className="adm-dialog__head">
          <h2 className="adm-dialog__title" id={titleId}>
            {title}
          </h2>
          {sub ? <p className="adm-dialog__sub">{sub}</p> : null}
        </div>

        {children}
      </div>
    </div>
  );
}
