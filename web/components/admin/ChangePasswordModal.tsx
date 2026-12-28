"use client";

import { useState, type FormEvent } from "react";

import { ApiError } from "@/lib/api";
import { adminFetch } from "@/lib/adminApi";

import { Dialog } from "./ui/Dialog";
import { PasswordField } from "./ui/PasswordField";

/**
 * Смена пароля из шапки кабинета — та же пластика, что у входа (карточка,
 * заголовок, подзаголовок, кнопка во всю ширину), в общем диалоге админки.
 */
export function ChangePasswordModal({ onClose }: { onClose: () => void }) {
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState("");
  const [success, setSuccess] = useState(false);
  const [busy, setBusy] = useState(false);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");

    if (password.length < 10) {
      setError("Пароль короче десяти символов — так его слишком просто подобрать.");
      return;
    }
    if (password !== confirm) {
      setError("Пароли не совпадают.");
      return;
    }

    setBusy(true);
    try {
      await adminFetch("/password", { method: "POST", body: JSON.stringify({ password }) });
      setSuccess(true);
    } catch (err) {
      if (err instanceof ApiError && typeof err.detail === "string") {
        setError(err.detail);
      } else {
        setError("Не получилось связаться с сервером. Проверьте связь и попробуйте снова.");
      }
    }
    setBusy(false);
  }

  return (
    <Dialog
      title="Сменить пароль"
      sub="Новый пароль потребуется при следующем входе."
      onClose={onClose}
    >
      {success ? (
        <>
          <div className="result show ok">Пароль обновлён.</div>
          <button className="btn btn--primary adm-dialog__submit" type="button" onClick={onClose}>
            Готово
          </button>
        </>
      ) : (
        <form noValidate onSubmit={(event) => void handleSubmit(event)}>
          <PasswordField
            label="Новый пароль"
            value={password}
            onChange={setPassword}
            autoComplete="new-password"
          />
          <PasswordField
            label="Повторите пароль"
            value={confirm}
            onChange={setConfirm}
            autoComplete="new-password"
          />
          <div className="adm-auth__error" role="alert" hidden={!error}>
            {error}
          </div>
          <button
            className={
              busy
                ? "btn btn--primary adm-dialog__submit is-loading"
                : "btn btn--primary adm-dialog__submit"
            }
            type="submit"
            disabled={busy}
          >
            {busy ? "Сохраняем…" : "Сохранить"}
          </button>
        </form>
      )}
    </Dialog>
  );
}
