"use client";

// Senler: проверяем, что к сообществу подключён чат-бот. Нужен ключ самого сообщества,
// а не Senler; чьё оно, ядро узнаёт по ключу само.

import { useState, type FormEvent } from "react";

import { useAction } from "@/lib/adminAction";
import { adminSend, errorText, type CommunityTokenOut } from "@/lib/adminApi";
import { ApiError } from "@/lib/api";

import { Notice } from "../ui/Notice";
import { PasswordField } from "../ui/PasswordField";

export function SenlerSection() {
  const [token, setToken] = useState("");
  const [reference, setReference] = useState("");
  const attach = useAction();
  const detach = useAction();

  function submitToken(event: FormEvent) {
    event.preventDefault();
    const value = token.trim();
    if (!value) {
      attach.setMessage({ text: "Вставьте ключ сообщества.", ok: false });
      return;
    }
    void attach.run(async () => {
      const result = await adminSend<CommunityTokenOut>("POST", "/senler/community-token", {
        token: value,
      });
      setToken("");
      return result.connected
        ? `Сообщество «${result.community_name}» подключено, чат-бот Senler на месте.`
        : `Ключ сообщества «${result.community_name}» сохранён, но чат-бота Senler в нём не видно. ${result.reason}`;
    });
  }

  function submitDetach(event: FormEvent) {
    event.preventDefault();
    const value = reference.trim();
    if (!value) {
      detach.setMessage({ text: "Укажите адрес или номер сообщества.", ok: false });
      return;
    }
    void detach.run(
      async () => {
        await adminSend("DELETE", `/senler/community-token?reference=${encodeURIComponent(value)}`);
        setReference("");
        return "Сообщество отключено, его ключ удалён.";
      },
      (error) =>
        error instanceof ApiError && error.status === 404
          ? "Такое сообщество не подключено."
          : errorText(error),
    );
  }

  return (
    <section className="adm-card adm-card--narrow" data-tour="senler">
      <h2 className="adm-subtitle">Senler</h2>
      <p className="adm-hint">
        Нужен для рекламы, которая собирает заявки через чат-бот. Ключ создаёт администратор
        сообщества: «Управление» → «Работа с API». Храним его в зашифрованном виде.
      </p>
      <form noValidate autoComplete="off" onSubmit={submitToken}>
        <PasswordField
          label="Ключ доступа сообщества"
          value={token}
          onChange={setToken}
          autoComplete="off"
        />
        <Notice message={attach.message} />
        <button className="btn btn--primary" type="submit" disabled={attach.busy}>
          {attach.busy ? "Проверяем…" : "Подключить сообщество"}
        </button>
      </form>

      <details className="adm-details">
        <summary>Отключить сообщество</summary>
        <form noValidate onSubmit={submitDetach}>
          <div className="form-field">
            <label htmlFor="senler-reference">Адрес или номер сообщества</label>
            <input
              id="senler-reference"
              type="text"
              autoCapitalize="none"
              aria-describedby="senler-reference-hint"
              value={reference}
              onChange={(event) => setReference(event.target.value)}
            />
            <p className="adm-hint" id="senler-reference-hint">
              Часть адреса после vk.ru/, например club12345
            </p>
          </div>
          <Notice message={detach.message} />
          <button className="btn" type="submit" disabled={detach.busy}>
            {detach.busy ? "Отключаем…" : "Отключить"}
          </button>
        </form>
      </details>
    </section>
  );
}
