"use client";

import { useState, type FormEvent } from "react";

import { useAction } from "@/lib/adminAction";
import { adminSend, type AdminMe } from "@/lib/adminApi";

import { MIN_PASSWORD, newPasswordProblem } from "../ResetPassword";
import { ConfirmDialog } from "../ui/ConfirmDialog";
import { Facts } from "../ui/Facts";
import { Notice } from "../ui/Notice";
import { PasswordField } from "../ui/PasswordField";

/** Чем входить в панель. Любое изменение требует текущего пароля. */
export function AccessSettings({
  me,
  onMeChange,
}: {
  me: AdminMe;
  onMeChange: () => Promise<void>;
}) {
  return (
    <>
      <section className="adm-card adm-card--narrow" data-tour="settings-login">
        <h2 className="adm-subtitle">Ваш вход</h2>
        <Facts
          items={[
            ["Почта", me.email ?? "не указана"],
            [
              "Telegram ID",
              <span className="adm-mono" key="id">
                {me.operator_id}
              </span>,
            ],
            ["Пароль", me.password_set ? "задан" : "не задан"],
          ]}
        />
        {me.password_set ? null : (
          <p className="adm-warn">
            Первый пароль задаётся в боте: отправьте ему команду /set_password. После этого здесь
            можно будет указать почту и менять пароль.
          </p>
        )}
      </section>
      {me.password_set ? (
        <>
          <EmailForm me={me} onMeChange={onMeChange} />
          <PasswordForm />
        </>
      ) : null}
      <LogoutEverywhere />
    </>
  );
}

function EmailForm({ me, onMeChange }: { me: AdminMe; onMeChange: () => Promise<void> }) {
  const [email, setEmail] = useState(me.email ?? "");
  const [password, setPassword] = useState("");
  const { busy, message, setMessage, run } = useAction();

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!email.trim() || !password) {
      setMessage({ text: "Введите почту и текущий пароль.", ok: false });
      return;
    }
    void run(async () => {
      await adminSend("PUT", "/email", { email: email.trim(), password });
      setPassword("");
      await onMeChange();
      return "Почта сохранена. По ней можно входить и восстанавливать пароль.";
    });
  }

  return (
    <form
      className="adm-card adm-card--narrow"
      noValidate
      onSubmit={submit}
      data-tour="settings-email"
    >
      <h2 className="adm-subtitle">{me.email ? "Сменить почту" : "Указать почту"}</h2>
      <div className="form-field">
        <label htmlFor="settings-email">Почта</label>
        <input
          id="settings-email"
          type="email"
          autoComplete="email"
          maxLength={254}
          value={email}
          onChange={(event) => setEmail(event.target.value)}
        />
      </div>
      <PasswordField label="Текущий пароль" value={password} onChange={setPassword} />
      <Notice message={message} />
      <button className="btn btn--primary" type="submit" disabled={busy}>
        {busy ? "Сохраняем…" : "Сохранить почту"}
      </button>
    </form>
  );
}

function PasswordForm() {
  const [current, setCurrent] = useState("");
  const [password, setPassword] = useState("");
  const [repeat, setRepeat] = useState("");
  const { busy, message, setMessage, run } = useAction();

  function submit(event: FormEvent) {
    event.preventDefault();
    const problem = current ? newPasswordProblem(password, repeat) : "Введите текущий пароль.";
    if (problem) {
      setMessage({ text: problem, ok: false });
      return;
    }
    void run(async () => {
      await adminSend("POST", "/password", { password, current_password: current });
      setCurrent("");
      setPassword("");
      setRepeat("");
      return "Пароль изменён. На других устройствах нужно будет войти заново.";
    });
  }

  return (
    <form
      className="adm-card adm-card--narrow"
      noValidate
      onSubmit={submit}
      data-tour="settings-password"
    >
      <h2 className="adm-subtitle">Сменить пароль</h2>
      <PasswordField label="Текущий пароль" value={current} onChange={setCurrent} />
      <PasswordField
        label="Новый пароль"
        hint={`Не меньше ${MIN_PASSWORD} символов`}
        value={password}
        onChange={setPassword}
        autoComplete="new-password"
      />
      <PasswordField
        label="Повторите новый пароль"
        value={repeat}
        onChange={setRepeat}
        autoComplete="new-password"
      />
      <Notice message={message} />
      <button className="btn btn--primary" type="submit" disabled={busy}>
        {busy ? "Сохраняем…" : "Сменить пароль"}
      </button>
    </form>
  );
}

function LogoutEverywhere() {
  const [open, setOpen] = useState(false);

  return (
    <section className="adm-card adm-card--narrow">
      <h2 className="adm-subtitle">Выйти на всех устройствах</h2>
      <p className="adm-hint">Пригодится, если потеряли телефон или входили с чужого компьютера.</p>
      <button className="btn" type="button" onClick={() => setOpen(true)}>
        Выйти везде
      </button>
      {open ? (
        <ConfirmDialog
          title="Выйти на всех устройствах?"
          confirmLabel="Выйти везде"
          busyLabel="Выходим…"
          danger
          onClose={() => setOpen(false)}
          onConfirm={async () => {
            await adminSend("POST", "/logout-all");
            location.href = "/admin.html";
          }}
        >
          <p>На этом устройстве тоже нужно будет войти заново.</p>
        </ConfirmDialog>
      ) : null}
    </section>
  );
}
