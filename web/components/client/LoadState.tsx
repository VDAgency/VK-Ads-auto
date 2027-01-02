import { createContext, useContext, useEffect } from "react";

import { ApiError } from "@/lib/api";
import { forgetLinkToken } from "@/lib/linkToken";
import { goToLogin } from "@/lib/login";

/** Место под раздел, пока он загружается: высота близка к будущей, страница не прыгает. */
export function Skeleton({ lines = 3 }: { lines?: number }) {
  return (
    <div className="cab-skeleton" role="status">
      <span className="visually-hidden">Загружаем…</span>
      {Array.from({ length: lines }, (_, index) => (
        <span className="cab-skeleton__line" aria-hidden="true" key={index} />
      ))}
    </div>
  );
}

/** Ядро ответило, что личный кабинет закрыт: страница прячет разделы целиком. */
export const ClosedContext = createContext<() => void>(() => {});

/** Раздел не загрузился. Сессия кончилась: повтор не поможет, нужен вход. */
export function LoadError({ error, onRetry }: { error: unknown; onRetry: () => void }) {
  const onClosed = useContext(ClosedContext);
  const status = error instanceof ApiError ? error.status : null;
  useEffect(() => {
    if (status === 403) onClosed();
    if (status === 401) forgetLinkToken();
  }, [status, onClosed]);

  if (status === 403) {
    return (
      <div className="cab-problem" role="alert">
        <p>Личный кабинет закрыт, напишите специалисту.</p>
      </div>
    );
  }
  if (status === 401) {
    return (
      <div className="cab-problem" role="alert">
        <p>Вход больше не действует. Войдите ещё раз, чтобы продолжить.</p>
        <button className="btn" type="button" onClick={() => goToLogin()}>
          Войти
        </button>
      </div>
    );
  }
  return (
    <div className="cab-problem" role="alert">
      <p>
        {error instanceof ApiError
          ? "Не получилось загрузить. Попробуйте ещё раз."
          : "Нет связи с сервером. Проверьте интернет и попробуйте ещё раз."}
      </p>
      <button className="btn" type="button" onClick={onRetry}>
        Повторить
      </button>
    </div>
  );
}
