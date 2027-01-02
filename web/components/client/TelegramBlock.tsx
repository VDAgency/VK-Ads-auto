"use client";

import { useCallback, useEffect, useState } from "react";

import { LoadError, Skeleton } from "@/components/client/LoadState";
import { ApiError, apiFetch, withToken } from "@/lib/api";
import { openOutside } from "@/lib/telegram";
import { useLoad } from "@/lib/useLoad";

/** Подключение Telegram: уведомления и вход без пароля. */
export function TelegramBlock({ token }: { token: string | null }) {
  const { data, error, reload } = useLoad(
    useCallback(
      () => apiFetch<{ connected: boolean }>(withToken("/cabinet/telegram", token)),
      [token],
    ),
  );
  const [link, setLink] = useState("");
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");

  // Подключение заканчивается в боте: вернулся на страницу, показываем новое состояние.
  useEffect(() => {
    if (!link) return;
    window.addEventListener("focus", reload);
    return () => window.removeEventListener("focus", reload);
  }, [link, reload]);

  async function act(action: () => Promise<void>) {
    setBusy(true);
    setProblem("");
    try {
      await action();
    } catch (failure) {
      setProblem(
        failure instanceof ApiError && failure.status === 503
          ? "Подключить Telegram сейчас нельзя. Попробуйте позже."
          : "Не получилось. Проверьте интернет и попробуйте ещё раз.",
      );
    }
    setBusy(false);
  }

  const connect = () =>
    act(async () => {
      const answer = await apiFetch<{ url: string }>(withToken("/cabinet/telegram/link", token), {
        method: "POST",
      });
      setLink(answer.url);
    });

  const disconnect = () =>
    act(async () => {
      await apiFetch(withToken("/cabinet/telegram", token), { method: "DELETE" });
      setConfirming(false);
      setLink("");
      reload();
    });

  return (
    <section className="cab-card" aria-labelledby="tg-title" data-tour="client-telegram">
      <h2 id="tg-title">Telegram</h2>
      {error ? <LoadError error={error} onRetry={reload} /> : null}
      {!data && !error ? <Skeleton lines={2} /> : null}

      {data?.connected ? (
        <>
          <p className="cab-card__sub">
            Подключён. Сообщения о рекламе приходят в Telegram, входить можно прямо из бота.
          </p>
          {confirming ? (
            <>
              <p className="cab-warning">
                Сообщения будут приходить на почту. На других устройствах придётся войти заново.
              </p>
              <div className="cab-actions">
                <button
                  className="btn btn--danger"
                  type="button"
                  autoFocus
                  disabled={busy}
                  onClick={() => void disconnect()}
                >
                  {busy ? "Отключаем…" : "Отключить"}
                </button>
                <button className="btn" type="button" onClick={() => setConfirming(false)}>
                  Оставить
                </button>
              </div>
            </>
          ) : (
            <button className="btn" type="button" onClick={() => setConfirming(true)}>
              Отключить Telegram
            </button>
          )}
        </>
      ) : null}

      {data && !data.connected ? (
        <>
          <p className="cab-card__sub">
            Подключите Telegram, чтобы получать там сообщения о рекламе и входить без пароля.
          </p>
          {link ? (
            <>
              <p className="cab-card__sub">
                Откройте бота и подтвердите подключение. Ссылка действует 15 минут и срабатывает
                один раз.
              </p>
              <div className="cab-actions">
                <a
                  className="btn btn--primary"
                  href={link}
                  target="_blank"
                  rel="noopener"
                  onClick={(event) => {
                    if (openOutside(link)) event.preventDefault();
                  }}
                >
                  Открыть бота
                </a>
                <button className="btn" type="button" onClick={reload}>
                  Проверить подключение
                </button>
                <button
                  className="btn btn--ghost"
                  type="button"
                  disabled={busy}
                  onClick={() => void connect()}
                >
                  Новая ссылка
                </button>
              </div>
            </>
          ) : (
            <button
              className="btn btn--primary"
              type="button"
              disabled={busy}
              onClick={() => void connect()}
            >
              {busy ? "Готовим ссылку…" : "Подключить Telegram"}
            </button>
          )}
        </>
      ) : null}

      {problem ? (
        <div className="result err show" role="alert">
          {problem}
        </div>
      ) : null}
    </section>
  );
}
