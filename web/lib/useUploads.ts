"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import type { UploadOptions } from "@/lib/api";
import { checkMaterial, materialRefusal } from "@/lib/materialFiles";

export type UploadItem = {
  id: number;
  file: File;
  status: "waiting" | "uploading" | "done" | "error";
  /** Доля отправленного, от 0 до 1. */
  progress: number;
  error: string;
  canRetry: boolean;
};

type Send = (file: File, options: UploadOptions) => Promise<unknown>;

/**
 * Очередь файлов: проверка при выборе, отправка по одному, отмена и повтор.
 *
 * `start(send)` запускает отправку ожидающих. В анкете это происходит после её приёма, в
 * личном кабинете сразу после выбора.
 */
export function useUploads() {
  const [items, setItems] = useState<UploadItem[]>([]);
  // Цикл отправки живёт дольше одного рендера и обязан видеть свежую очередь.
  const queue = useRef<UploadItem[]>([]);
  const sending = useRef(false);
  const current = useRef<{ id: number; controller: AbortController } | null>(null);
  const nextId = useRef(1);

  const commit = useCallback((next: UploadItem[]) => {
    queue.current = next;
    setItems(next);
  }, []);

  const patch = useCallback(
    (id: number, change: Partial<UploadItem>) => {
      commit(queue.current.map((item) => (item.id === id ? { ...item, ...change } : item)));
    },
    [commit],
  );

  /** Добавить файлы. Неподходящие попадают в список с объяснением и не отправляются. */
  const add = useCallback(
    async (files: File[], limit = Infinity) => {
      const checked = await Promise.all(
        files.map(async (file) => ({ file, problem: await checkMaterial(file) })),
      );
      const next = [...queue.current];
      for (const { file, problem } of checked) {
        const accepted = next.filter((item) => item.status !== "error" || item.canRetry).length;
        const error =
          problem ?? (accepted >= limit ? `Можно выбрать не больше ${limit} файлов.` : "");
        next.push({
          id: nextId.current++,
          file,
          status: error ? "error" : "waiting",
          progress: 0,
          error,
          canRetry: false,
        });
      }
      commit(next);
    },
    [commit],
  );

  const remove = useCallback(
    (id: number) => {
      if (current.current?.id === id) current.current.controller.abort();
      commit(queue.current.filter((item) => item.id !== id));
    },
    [commit],
  );

  const start = useCallback(
    async (send: Send) => {
      if (sending.current) return;
      sending.current = true;
      for (;;) {
        const item = queue.current.find((row) => row.status === "waiting");
        if (!item) break;
        const controller = new AbortController();
        current.current = { id: item.id, controller };
        patch(item.id, { status: "uploading", progress: 0, error: "" });
        try {
          await send(item.file, {
            signal: controller.signal,
            onProgress: (progress) => patch(item.id, { progress }),
          });
          patch(item.id, { status: "done", progress: 1 });
        } catch (error) {
          // Отменённый файл уже убран из очереди, менять нечего.
          const refusal = materialRefusal(error);
          patch(item.id, { status: "error", error: refusal.text, canRetry: refusal.retry });
        }
        current.current = null;
      }
      sending.current = false;
    },
    [patch],
  );

  const retry = useCallback(
    (id: number, send: Send) => {
      patch(id, { status: "waiting", progress: 0, error: "", canRetry: false });
      void start(send);
    },
    [patch, start],
  );

  const clearDone = useCallback(() => {
    commit(queue.current.filter((item) => item.status !== "done"));
  }, [commit]);

  const busy = items.some((item) => item.status === "uploading");

  // Закрытая вкладка обрывает отправку: предупреждаем.
  useEffect(() => {
    if (!busy) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [busy]);

  return { items, busy, add, remove, start, retry, clearDone };
}

export type Uploads = ReturnType<typeof useUploads>;
