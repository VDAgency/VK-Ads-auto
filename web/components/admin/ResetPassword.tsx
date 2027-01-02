"use client";

import { useState, type FormEvent } from "react";

import { useAction } from "@/lib/adminAction";
import { adminSend } from "@/lib/adminApi";

import { AuthCard } from "./AuthCard";
import { Notice } from "./ui/Notice";
import { PasswordField } from "./ui/PasswordField";

export const MIN_PASSWORD = 10;

/** Проверка нового пароля до отправки; правила те же, что в ядре. */
export function newPasswordProblem(password: string, repeat: string): string | null {
  if (password.length < MIN_PASSWORD) {
    return `Пароль короткий: нужно не меньше ${MIN_PASSWORD} символов.`;
  }
  return password === repeat ? null : "Пароли не совпадают.";
}

/** Новый пароль по ссылке из письма. Токен живёт только в памяти страницы. */
export function ResetPassword({
  token,
  onDone,
  onCancel,
}: {
  token: string;
  onDone: () => void;
  onCancel: () => void;
}) {
  const [password, setPassword] = useState("");
  const [repeat, setRepeat] = useState("");
  const { busy, message, setMessage, run } = useAction();

  async function submit(event: FormEvent) {
    event.preventDefault();
    const problem = newPasswordProblem(password, repeat);
    if (problem) {
      setMessage({ text: problem, ok: false });
      return;
    }
    const saved = await run(async () => {
      await adminSend("POST", "/reset-password", { token, password });
    });
    if (saved) onDone();
  }

  return (
    <AuthCard title="Новый пароль" sub="Придумайте пароль, с которым будете входить в панель.">
      <form noValidate onSubmit={(event) => void submit(event)}>
        <PasswordField
          label="Новый пароль"
          hint={`Не меньше ${MIN_PASSWORD} символов`}
          value={password}
          onChange={setPassword}
          autoComplete="new-password"
        />
        <PasswordField
          label="Повторите пароль"
          value={repeat}
          onChange={setRepeat}
          autoComplete="new-password"
        />
        <Notice message={message} />
        <button className="btn btn--primary adm-auth__submit" type="submit" disabled={busy}>
          {busy ? "Сохраняем…" : "Сохранить пароль"}
        </button>
      </form>
      <button className="adm-link" type="button" onClick={onCancel}>
        Ко входу
      </button>
    </AuthCard>
  );
}
