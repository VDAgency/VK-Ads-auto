// Загрузка данных панели: экран различает «грузится» / «не получилось» / «готово».

"use client";

import { useCallback, useEffect, useState } from "react";

import { adminFetch } from "@/lib/adminApi";

export type Loadable<T> =
  { status: "loading" } | { status: "error"; error: unknown } | { status: "ready"; data: T };

type Resource<T> = [
  state: Loadable<T>,
  reload: () => void,
  /** Подставить ответ изменения, не дожидаясь нового запроса. */
  setData: (data: T) => void,
];

/**
 * Тянет `path` при монтировании и при его смене; `null` — пока не нужно.
 *
 * `reload()` при уже показанных данных обновляет их молча: скелет на месте карточки
 * сбивал бы прокрутку и фокус после каждого сохранения. `keep` оставляет прежние
 * данные и при смене адреса (период в аналитике).
 */
export function useAdminResource<T>(
  path: string | null,
  { keep = false }: { keep?: boolean } = {},
): Resource<T> {
  const [result, setResult] = useState<{ path: string; state: Loadable<T> } | null>(null);
  const [reloadKey, setReloadKey] = useState(0);

  useEffect(() => {
    if (path == null) return;
    let cancelled = false;
    adminFetch<T>(path)
      .then((data) => {
        if (!cancelled) setResult({ path, state: { status: "ready", data } });
      })
      .catch((error: unknown) => {
        if (!cancelled) setResult({ path, state: { status: "error", error } });
      });
    return () => {
      cancelled = true;
    };
  }, [path, reloadKey]);

  const reload = useCallback(() => {
    setResult((current) => (current?.state.status === "error" ? null : current));
    setReloadKey((key) => key + 1);
  }, []);

  const setData = useCallback(
    (data: T) => {
      if (path != null) setResult({ path, state: { status: "ready", data } });
    },
    [path],
  );

  const shown = result && (keep || result.path === path) ? result.state : null;
  return [shown ?? { status: "loading" }, reload, setData];
}
