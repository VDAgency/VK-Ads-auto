"use client";

import { useState, type FormEvent } from "react";

import { ApiError, apiFetch } from "@/lib/api";
import { forgetLinkToken } from "@/lib/linkToken";

const MIN_LENGTH = 8;

function refusal(error: unknown): string {
  if (!(error instanceof ApiError)) {
    return "Нет связи с сервером. Проверьте интернет и попробуйте ещё раз.";
  }
  if (error.status === 401) {
    return "Ссылка из письма больше не действует. Запросите новую на странице входа.";
  }
  if (error.status === 403) return "Личный кабинет закрыт, напишите специалисту.";
  if (error.status === 429) return "Слишком много попыток. Подождите минуту.";
  return "Не удалось сохранить пароль. Попробуйте позже.";
}

/** Новый пароль по ссылке из письма: при первом входе и при смене в профиле. */
export function PasswordForm({
  token,
  submitText,
  onSaved,
}: {
  token: string;
  submitText: string;
  onSaved: () => void;
}) {
  const [password, setPassword] = useState("");
  const [repeat, setRepeat] = useState("");
  const [visible, setVisible] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (password.length < MIN_LENGTH) {
      setError("Пароль должен быть не короче 8 символов.");
      return;
    }
    if (password !== repeat) {
      setError("Пароли не совпадают.");
      return;
    }
    setError("");
    setBusy(true);
    try {
      await apiFetch("/cabinet/set-password", {
        method: "POST",
        body: JSON.stringify({ token, password }),
      });
      onSaved();
    } catch (failure) {
      if (failure instanceof ApiError && failure.status === 401) forgetLinkToken();
      setError(refusal(failure));
    }
    setBusy(false);
  }

  const fits = password.length >= MIN_LENGTH;
  const same = repeat !== "" && password === repeat;

  return (
    <form noValidate onSubmit={(event) => void save(event)}>
      <div className="form-field">
        <label htmlFor="pw1">Новый пароль</label>
        <input
          id="pw1"
          type={visible ? "text" : "password"}
          autoComplete="new-password"
          aria-describedby="pw1-rule"
          value={password}
          onChange={(event) => setPassword(event.target.value)}
        />
        <p className={fits ? "cab-rule is-ok" : "cab-rule"} id="pw1-rule">
          {fits ? "Длина подходит" : "Не меньше 8 символов"}
        </p>
      </div>
      <div className="form-field">
        <label htmlFor="pw2">Повторите пароль</label>
        <input
          id="pw2"
          type={visible ? "text" : "password"}
          autoComplete="new-password"
          aria-describedby="pw2-rule"
          value={repeat}
          onChange={(event) => setRepeat(event.target.value)}
        />
        <p className={same ? "cab-rule is-ok" : "cab-rule"} id="pw2-rule">
          {same ? "Пароли совпадают" : "Введите пароль ещё раз"}
        </p>
      </div>
      <label className="cab-show">
        <input
          type="checkbox"
          checked={visible}
          onChange={(event) => setVisible(event.target.checked)}
        />
        Показать пароль
      </label>
      {error ? (
        <div className="result err show" role="alert">
          {error}
        </div>
      ) : null}
      <button className="btn btn--primary cab-submit" type="submit" disabled={busy}>
        {busy ? "Сохраняем…" : submitText}
      </button>
    </form>
  );
}
