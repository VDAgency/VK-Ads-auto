"use client";

import { useState, type FormEvent } from "react";

import { useAction } from "@/lib/adminAction";
import {
  adminSend,
  errorCode,
  errorField,
  type ClientDetail,
  type PanelSettings,
} from "@/lib/adminApi";
import { routeHash } from "@/lib/adminRoute";
import { useAdminResource } from "@/lib/useAdminResource";

import { FormControl } from "../ui/FormControl";
import { Notice } from "../ui/Notice";

/** Клиент без анкеты: хватает имени и одного контакта. */
export function AddClient({ closeHref }: { closeHref: string }) {
  const [name, setName] = useState("");
  const [contact, setContact] = useState("");
  const [method, setMethod] = useState("");
  const [existingId, setExistingId] = useState<number | null>(null);
  const [settings] = useAdminResource<PanelSettings>("/settings");
  const { busy, message, setMessage, run } = useAction();
  const methods = settings.status === "ready" ? settings.data.methods : [];

  function submit(event: FormEvent) {
    event.preventDefault();
    setExistingId(null);
    if (!name.trim() || !contact.trim()) {
      setMessage({ text: "Заполните имя и контакт.", ok: false });
      return;
    }
    void run(async () => {
      try {
        const client = await adminSend<ClientDetail>("POST", "/clients", {
          full_name: name.trim(),
          contact: contact.trim(),
          connection_method: method || null,
        });
        location.hash = routeHash.client(client.id);
      } catch (error) {
        if (errorCode(error) === "client_exists") {
          setExistingId(Number(errorField(error, "client_id")) || null);
        }
        throw error;
      }
    });
  }

  return (
    <form className="adm-card adm-card--narrow" noValidate onSubmit={submit}>
      <h2 className="adm-subtitle">Новый клиент</h2>
      <FormControl
        field={{
          key: "name",
          label: "Имя или название",
          required: true,
          maxLength: 200,
        }}
        value={name}
        onChange={setName}
      />
      <FormControl
        field={{
          key: "contact",
          label: "Контакт",
          hint: "Почта, телефон или @имя в Telegram",
          required: true,
          maxLength: 254,
        }}
        value={contact}
        onChange={setContact}
      />
      <div className="form-field">
        <label htmlFor="new-client-method">Способ подключения рекламного кабинета</label>
        <select
          id="new-client-method"
          value={method}
          onChange={(event) => setMethod(event.target.value)}
        >
          <option value="">Как в настройках</option>
          {methods.map((item) => (
            <option key={item.method} value={item.method} disabled={!item.available}>
              {item.available ? item.title : `${item.title} (недоступен)`}
            </option>
          ))}
        </select>
        <p className="adm-hint">Позже его можно сменить в карточке клиента.</p>
      </div>
      <Notice message={message} />
      {existingId ? (
        <p>
          <a href={routeHash.client(existingId)}>Открыть карточку этого клиента</a>
        </p>
      ) : null}
      <div className="adm-actions">
        <button className="btn btn--primary" type="submit" disabled={busy}>
          {busy ? "Добавляем…" : "Добавить клиента"}
        </button>
        <a className="btn" href={closeHref}>
          Отмена
        </a>
      </div>
    </form>
  );
}
