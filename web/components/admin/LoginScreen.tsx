"use client";

import { useEffect, useState, type FormEvent } from "react";

import { ApiError } from "@/lib/api";
import { adminFetch } from "@/lib/adminApi";

import { LoginHelp } from "./LoginHelp";
import { PasswordField } from "./ui/PasswordField";

/**
 * Вход в панель оператора: user ID в Telegram + пароль (spec 2026-08-31 §3).
 *
 * Пластика — эталон `LoginModal.tsx` (карточка, бейдж, кикер, заголовок,
 * подзаголовок, кнопка во всю ширину), но не сама модалка: здесь это не
 * оверлей поверх страницы, а единственный экран, пока нет сессии.
 *
 * Старый вход по одноразовой ссылке (`?token=` → `/admin/authenticate`)
 * обрабатывается до этого компонента, в `page.tsx` — здесь только пароль.
 */
export function LoginScreen({
  notice,
  onLoggedIn,
}: {
  /** Сообщение над формой: магик-линк не сработал либо сессия закончилась
   * (`onSessionExpired` в `page.tsx`) — оба случая показываются тут же, чтобы
   * оператор понимал, почему его вернуло на вход, а не гадал. */
  notice: string;
  onLoggedIn: () => void;
}) {
  const [telegramId, setTelegramId] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [showHelp, setShowHelp] = useState(false);

  // Бот после `/set_password` присылает ссылку `/admin.html#user_id=…`. Именно
  // hash, а не query: он не уходит на сервер и не оседает в журналах. Прочитать
  // его можно только после монтирования (страница пререндерится статически),
  // поэтому одноразовый setState на старте; из адреса ID сразу убираем.
  useEffect(() => {
    const linkedId = /^#user_id=(\d+)$/.exec(location.hash)?.[1];
    if (!linkedId) return;
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setTelegramId(linkedId);
    history.replaceState(null, "", location.pathname + location.search);
  }, []);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");

    const idValue = telegramId.trim();
    if (!idValue || !password) {
      setError("Введите user ID и пароль.");
      return;
    }
    if (/^(\+|[78]\d{10}$)/.test(idValue.replace(/[\s()-]/g, ""))) {
      setError(
        "Похоже на номер телефона, а нужен user ID. Его пришлёт бот по команде /set_password.",
      );
      return;
    }
    if (!/^\d+$/.test(idValue)) {
      setError("User ID состоит только из цифр. Его пришлёт бот по команде /set_password.");
      return;
    }

    setBusy(true);
    try {
      await adminFetch("/login", {
        method: "POST",
        body: JSON.stringify({ telegram_id: Number(idValue), password }),
      });
      onLoggedIn();
      return;
    } catch (err) {
      if (err instanceof ApiError) {
        setError(
          err.status === 429
            ? "Слишком много попыток. Подождите минуту."
            : "Не подходит user ID или пароль.",
        );
      } else {
        setError("Не получилось связаться с сервером. Проверьте связь и попробуйте снова.");
      }
    }
    setBusy(false);
  }

  const shownError = error || notice;

  return (
    <main className="adm-auth">
      <div className="adm-auth__card">
        <span className="adm-auth__badge" aria-hidden="true">
          A
        </span>
        <span className="adm-auth__kicker">Панель оператора</span>
        <h1 className="adm-auth__title">
          Ads<span className="adm-brand__dot">·</span>auto
        </h1>
        <p className="adm-auth__sub">Брифы, кампании и кабинеты клиентов — в одном месте.</p>

        <form noValidate onSubmit={(event) => void handleSubmit(event)}>
          <div className="form-field">
            <div className="adm-auth__label">
              <label htmlFor="op-telegram-id">Ваш user ID в Telegram</label>
              <button
                className="adm-auth__help"
                type="button"
                aria-label="Как узнать user ID и пароль"
                title="Как узнать user ID и пароль"
                aria-haspopup="dialog"
                onClick={() => setShowHelp(true)}
              >
                <svg width="22" height="22" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                  <circle cx="12" cy="12" r="9.5" stroke="currentColor" strokeWidth="1.8" />
                  <path
                    d="M9.4 9.3a2.7 2.7 0 1 1 4 2.4c-.9.5-1.4 1-1.4 1.9"
                    stroke="currentColor"
                    strokeWidth="1.8"
                    strokeLinecap="round"
                  />
                  <circle cx="12" cy="16.7" r="1.1" fill="currentColor" />
                </svg>
              </button>
            </div>
            <input
              id="op-telegram-id"
              name="telegram_id"
              type="text"
              inputMode="numeric"
              autoComplete="username"
              placeholder="Например, 123456789"
              value={telegramId}
              onChange={(event) => setTelegramId(event.target.value)}
              required
            />
          </div>

          <PasswordField label="Пароль" value={password} onChange={setPassword} />

          <div className="adm-auth__error" role="alert" hidden={!shownError}>
            {shownError}
          </div>

          <button
            className={
              busy
                ? "btn btn--primary adm-auth__submit is-loading"
                : "btn btn--primary adm-auth__submit"
            }
            type="submit"
            disabled={busy}
          >
            {busy ? "Входим…" : "Войти"}
          </button>
        </form>

        <p className="adm-auth__hint">
          Задать пароль и узнать user ID: команда /set_password в боте.
        </p>
      </div>

      {showHelp ? <LoginHelp onClose={() => setShowHelp(false)} /> : null}
    </main>
  );
}
