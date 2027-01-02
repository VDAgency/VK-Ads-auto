// Одно действие панели: блокирует повторное нажатие и хранит итог для показа рядом.

"use client";

import { useCallback, useRef, useState } from "react";

import { errorText } from "@/lib/adminApi";

export type Message = { text: string; ok: boolean } | null;

export function useAction() {
  // `busy` приходит в кнопку только со следующей отрисовкой, второе нажатие успевает раньше.
  const lock = useRef(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<Message>(null);

  /** Строка из `work` — текст успеха. Возвращает, получилось ли. */
  const run = useCallback(
    async (
      work: () => Promise<string | void>,
      describe: (error: unknown) => string = errorText,
    ): Promise<boolean> => {
      if (lock.current) return false;
      lock.current = true;
      setBusy(true);
      setMessage(null);
      try {
        const text = await work();
        if (text) setMessage({ text, ok: true });
        return true;
      } catch (error) {
        setMessage({ text: describe(error), ok: false });
        return false;
      } finally {
        lock.current = false;
        setBusy(false);
      }
    },
    [],
  );

  return { busy, message, setMessage, run };
}
