"use client";

import { useEffect, useState, type FormEvent } from "react";

import { useAction } from "@/lib/adminAction";
import { adminSend, errorText } from "@/lib/adminApi";
import { ApiError } from "@/lib/api";

import { QuestionIcon } from "../tour/QuestionIcon";
import { AuthCard } from "./AuthCard";
import { LoginHelp } from "./LoginHelp";
import { Notice } from "./ui/Notice";
import { PasswordField } from "./ui/PasswordField";

/** Вход в панель управления: почта или Telegram ID и пароль. */
export function LoginScreen({
  notice,
  onLoggedIn,
}: {
  /** Почему человек здесь: ссылка не сработала, сессия закончилась, пароль сменён. */
  notice: { text: string; ok: boolean } | null;
  onLoggedIn: () => Promise<void>;
}) {
  const [login, setLogin] = useState("");
  const [password, setPassword] = useState("");
  const [showHelp, setShowHelp] = useState(false);
  const [forgot, setForgot] = useState(false);
  const { busy, message, setMessage, run } = useAction();

  // Бот после `/set_password` присылает `/admin.html#user_id=…`. Прочитать адрес можно
  // только в браузере, после монтирования.
  useEffect(() => {
    const linkedId = /^#user_id=(\d+)$/.exec(location.hash)?.[1];
    if (!linkedId) return;
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setLogin(linkedId);
    history.replaceState(null, "", location.pathname + location.search);
  }, []);

  if (forgot) return <ForgotPassword onBack={() => setForgot(false)} />;

  function submit(event: FormEvent) {
    event.preventDefault();
    const value = login.trim();
    if (!value || !password) {
      setMessage({ text: "Введите почту или Telegram ID и пароль.", ok: false });
      return;
    }
    if (!value.includes("@") && !/^\d+$/.test(value)) {
      setMessage({
        text: "Нужна почта или Telegram ID, это число. Его пришлёт бот по команде /set_password.",
        ok: false,
      });
      return;
    }
    void run(
      async () => {
        await adminSend("POST", "/login", { login: value, password });
        await onLoggedIn();
      },
      (error) =>
        error instanceof ApiError && error.status === 401
          ? "Не подходит логин или пароль."
          : errorText(error),
    );
  }

  return (
    <AuthCard
      title="Вход в панель управления"
      sub="Клиенты, анкеты и реклама в одном месте. Для администраторов сервиса."
    >
      <form noValidate onSubmit={submit}>
        <div className="form-field">
          <div className="adm-auth__label">
            <label htmlFor="op-login">Почта или Telegram ID</label>
            <button
              className="adm-help-link"
              type="button"
              aria-label="Как получить логин и пароль"
              title="Как получить логин и пароль"
              aria-haspopup="dialog"
              onClick={() => setShowHelp(true)}
            >
              <QuestionIcon />
            </button>
          </div>
          <input
            id="op-login"
            name="login"
            type="text"
            autoComplete="username"
            autoCapitalize="none"
            spellCheck={false}
            value={login}
            onChange={(event) => setLogin(event.target.value)}
            required
          />
        </div>

        <PasswordField label="Пароль" value={password} onChange={setPassword} />
        <Notice message={message ?? notice} />

        <button className="btn btn--primary adm-auth__submit" type="submit" disabled={busy}>
          {busy ? "Входим…" : "Войти"}
        </button>
      </form>

      <button className="adm-link" type="button" onClick={() => setForgot(true)}>
        Забыли пароль?
      </button>
      <p className="adm-auth__hint">Первый пароль задаётся в боте командой /set_password.</p>

      {showHelp ? <LoginHelp onClose={() => setShowHelp(false)} /> : null}
    </AuthCard>
  );
}

function ForgotPassword({ onBack }: { onBack: () => void }) {
  const [email, setEmail] = useState("");
  const { busy, message, setMessage, run } = useAction();

  function submit(event: FormEvent) {
    event.preventDefault();
    const value = email.trim();
    if (!value.includes("@")) {
      setMessage({ text: "Введите почту, привязанную к панели.", ok: false });
      return;
    }
    void run(async () => {
      await adminSend("POST", "/request-link", { email: value });
      // Ядро не говорит, есть ли такая почта, и мы не обещаем лишнего.
      return (
        "Если эта почта привязана к панели, письмо со ссылкой придёт в течение нескольких минут. " +
        "Проверьте и папку «Спам»."
      );
    });
  }

  return (
    <AuthCard title="Забыли пароль?" sub="Пришлём на почту ссылку, по ней вы зададите новый.">
      <form noValidate onSubmit={submit}>
        <div className="form-field">
          <label htmlFor="op-email">Почта</label>
          <input
            id="op-email"
            name="email"
            type="email"
            autoComplete="email"
            autoFocus
            value={email}
            onChange={(event) => setEmail(event.target.value)}
          />
        </div>
        <Notice message={message} />
        <button className="btn btn--primary adm-auth__submit" type="submit" disabled={busy}>
          {busy ? "Отправляем…" : "Прислать ссылку"}
        </button>
      </form>
      <button className="adm-link" type="button" onClick={onBack}>
        Ко входу
      </button>
      <p className="adm-auth__hint">
        Почта не привязана? Задайте новый пароль в боте командой /set_password.
      </p>
    </AuthCard>
  );
}
