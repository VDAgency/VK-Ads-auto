// Загрузка данных панели: экран различает «грузится» / «не получилось» / «готово».

"use client";

import { useCallback, useEffect, useId, useRef, useState, useSyncExternalStore } from "react";

import { adminFetch } from "@/lib/adminApi";
import { ApiError } from "@/lib/api";

export type Loadable<T> =
  { status: "loading" } | { status: "error"; error: unknown } | { status: "ready"; data: T };

type Resource<T> = [
  state: Loadable<T>,
  reload: () => void,
  /** Подставить ответ изменения, не дожидаясь нового запроса. */
  setData: (data: T) => void,
];

/** Что не загрузилось: повторяем разом после входа или по кнопке. `stale` — на экране прежнее. */
const failures = new Map<string, { retry: () => void; stale: boolean }>();
const listeners = new Set<() => void>();

function setFailure(id: string, failure: { retry: () => void; stale: boolean } | null) {
  if (failure) failures.set(id, failure);
  else if (!failures.delete(id)) return;
  for (const listener of listeners) listener();
}

export function retryFailed() {
  for (const { retry } of [...failures.values()]) retry();
}

/** На экране есть данные, которые не удалось обновить. */
export function useStaleData(): boolean {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => [...failures.values()].some((failure) => failure.stale),
    () => false,
  );
}

/**
 * Тянет `path` при монтировании и при его смене; `null` — пока не нужно.
 *
 * `reload()` при уже показанных данных обновляет их молча: скелет на месте карточки
 * сбивал бы прокрутку и фокус после каждого сохранения. `keep` оставляет прежние
 * данные и при смене адреса (период в аналитике).
 *
 * Сбой обновления показанное не стирает: вместе с карточкой пропало бы всё набранное.
 */
export function useAdminResource<T>(
  path: string | null,
  { keep = false }: { keep?: boolean } = {},
): Resource<T> {
  const [result, setResult] = useState<{ path: string; state: Loadable<T> } | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const id = useId();
  /** Адрес, данные которого уже на экране. */
  const shownPath = useRef<string | null>(null);
  useEffect(() => {
    shownPath.current = result?.state.status === "ready" ? result.path : null;
  }, [result]);

  const reload = useCallback(() => {
    setResult((current) => (current?.state.status === "error" ? null : current));
    setReloadKey((key) => key + 1);
  }, []);

  // Ушли с экрана или сменили адрес: прежний сбой больше никого не касается.
  useEffect(() => () => setFailure(id, null), [id, path]);

  useEffect(() => {
    if (path == null) return;
    let cancelled = false;
    adminFetch<T>(path)
      .then((data) => {
        if (cancelled) return;
        setFailure(id, null);
        setResult({ path, state: { status: "ready", data } });
      })
      .catch((error: unknown) => {
        if (cancelled) return;
        // «Такого уже нет» — не сбой связи, прежние данные были бы неправдой.
        const gone = error instanceof ApiError && error.status === 404;
        setResult((current) => {
          const stale = !gone && current?.path === path && current.state.status === "ready";
          return stale ? current : { path, state: { status: "error", error } };
        });
        setFailure(id, { retry: reload, stale: !gone && shownPath.current === path });
      });
    return () => {
      cancelled = true;
    };
  }, [path, reloadKey, id, reload]);

  const setData = useCallback(
    (data: T) => {
      if (path != null) setResult({ path, state: { status: "ready", data } });
    },
    [path],
  );

  const shown = result && (keep || result.path === path) ? result.state : null;
  return [shown ?? { status: "loading" }, reload, setData];
}
