"use client";

import { useCallback, useEffect, useState } from "react";

/**
 * Загрузка раздела: данные, ошибка и повтор. `load` должна быть стабильной (`useCallback`):
 * новая функция означает новый запрос. Прежние данные остаются, пока идёт следующий.
 */
export function useLoad<T>(load: () => Promise<T>) {
  const [attempt, setAttempt] = useState(0);
  const [data, setData] = useState<T | null>(null);
  const [settled, setSettled] = useState<{
    load: () => Promise<T>;
    attempt: number;
    error: unknown;
  } | null>(null);

  useEffect(() => {
    let cancelled = false;
    load().then(
      (value) => {
        if (cancelled) return;
        setData(value);
        setSettled({ load, attempt, error: null });
      },
      (error: unknown) => {
        if (!cancelled) setSettled({ load, attempt, error });
      },
    );
    return () => {
      cancelled = true;
    };
  }, [load, attempt]);

  const reload = useCallback(() => setAttempt((value) => value + 1), []);
  const loading = settled === null || settled.load !== load || settled.attempt !== attempt;
  return { data, setData, loading, error: loading ? null : settled.error, reload };
}
