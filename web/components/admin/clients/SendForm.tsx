"use client";

import { useState, type FormEvent } from "react";

import { useAction } from "@/lib/adminAction";
import { adminSend, type InviteResult } from "@/lib/adminApi";
import type { FormVariant } from "@/lib/adminForms";

import { CopyText } from "../ui/CopyText";
import { Notice } from "../ui/Notice";
import { Segmented } from "../ui/Segmented";

/** Ссылка на анкету: новому человеку по контакту либо клиенту из карточки. */
export function SendForm({
  client,
  closeHref,
  onSent,
}: {
  client?: { id: number; contacts: string[] };
  closeHref?: string;
  onSent?: () => void;
}) {
  const [variant, setVariant] = useState<FormVariant>("individual");
  const [contact, setContact] = useState("");
  const [manual, setManual] = useState<{ text: string; email: string | null } | null>(null);
  const { busy, message, setMessage, run } = useAction();

  function send(to: string | null) {
    setManual(null);
    void run(async () => {
      const result = client
        ? await adminSend<InviteResult>("POST", `/clients/${client.id}/invites`, {
            variant,
            contact: to,
          })
        : await adminSend<InviteResult>("POST", "/invites", { variant, contact: to });
      onSent?.();
      if (result.status === "sent" && result.channel !== "manual") {
        return result.channel === "telegram"
          ? "Анкета отправлена в Telegram. Когда клиент заполнит её, придёт уведомление."
          : "Анкета отправлена на почту. Когда клиент заполнит её, придёт уведомление.";
      }
      setManual({
        text: result.fallback_text ?? "",
        email: result.channel === "email" ? null : (result.fallback_email ?? null),
      });
      return undefined;
    });
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    const value = contact.trim();
    if (!client && !value) {
      setMessage({ text: "Введите контакт клиента.", ok: false });
      return;
    }
    send(value || null);
  }

  return (
    <form className="adm-card adm-card--narrow" noValidate onSubmit={submit}>
      {client ? (
        <h3 className="adm-subtitle">Отправить анкету</h3>
      ) : (
        <h2 className="adm-subtitle">Отправить анкету клиенту</h2>
      )}
      <div className="form-field">
        <span className="adm-label">Кто клиент</span>
        <Segmented
          ariaLabel="Кто клиент"
          value={variant}
          onChange={setVariant}
          options={[
            { value: "individual", label: "Физлицо" },
            { value: "community", label: "Бизнес" },
          ]}
        />
      </div>
      <div className="form-field">
        <label htmlFor="send-contact">Куда отправить</label>
        {client && client.contacts.length ? (
          <select
            id="send-contact"
            value={contact}
            onChange={(event) => setContact(event.target.value)}
          >
            <option value="">Выбрать самим: Telegram, затем почта</option>
            {client.contacts.map((item) => (
              <option key={item} value={item}>
                {item}
              </option>
            ))}
          </select>
        ) : (
          <>
            <input
              id="send-contact"
              type="text"
              maxLength={254}
              autoCapitalize="none"
              aria-describedby="send-contact-hint"
              value={contact}
              onChange={(event) => setContact(event.target.value)}
            />
            <p className="adm-hint" id="send-contact-hint">
              Почта, @имя в Telegram или телефон. На телефон ссылку придётся переслать самим.
            </p>
          </>
        )}
      </div>

      <Notice message={message} />
      {manual ? (
        <div className="adm-warn" role="status">
          <p>
            <strong>Автоматически отправить не получилось.</strong> Перешлите клиенту этот текст
            сами, ссылка в нём рабочая.
          </p>
          {manual.text ? <CopyText label="Текст для клиента" text={manual.text} /> : null}
          {manual.email ? (
            <button
              className="btn"
              type="button"
              disabled={busy}
              onClick={() => send(manual.email)}
            >
              Отправить на {manual.email}
            </button>
          ) : null}
        </div>
      ) : null}

      <div className="adm-actions">
        <button className="btn btn--primary" type="submit" disabled={busy}>
          {busy ? "Отправляем…" : "Отправить анкету"}
        </button>
        {closeHref ? (
          <a className="btn" href={closeHref}>
            Закрыть
          </a>
        ) : null}
      </div>
    </form>
  );
}
