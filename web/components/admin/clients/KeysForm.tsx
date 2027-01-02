"use client";

import { useState, type FormEvent } from "react";

import { useAction } from "@/lib/adminAction";
import { adminSend, errorCode, errorText, type Connection } from "@/lib/adminApi";

import { Notice } from "../ui/Notice";
import { PasswordField } from "../ui/PasswordField";

/** Пара ключей рекламного кабинета. Ключи живут только в полях и стираются после отправки. */
export function KeysForm({
  clientId,
  clientName,
  onConnected,
}: {
  clientId: number;
  clientName: string;
  onConnected: (connection: Connection) => void;
}) {
  const [keyId, setKeyId] = useState("");
  const [secret, setSecret] = useState("");
  /** Кабинет общий: закрепить его за клиентом может только осознанное «да». */
  const [sharedReason, setSharedReason] = useState<string | null>(null);
  const { busy, message, setMessage, run } = useAction();

  function send(takeShared: boolean) {
    void run(async () => {
      try {
        const connection = await adminSend<Connection>("POST", `/clients/${clientId}/keys`, {
          client_id: keyId.trim(),
          client_secret: secret.trim(),
          take_shared: takeShared,
        });
        setKeyId("");
        setSecret("");
        setSharedReason(null);
        onConnected(connection);
      } catch (error) {
        if (errorCode(error) === "needs_operator" && !takeShared) {
          setSharedReason(errorText(error));
          return;
        }
        throw error;
      }
    });
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!keyId.trim() || !secret.trim()) {
      setMessage({ text: "Вставьте оба ключа.", ok: false });
      return;
    }
    setSharedReason(null);
    send(false);
  }

  return (
    <form className="adm-narrow" noValidate autoComplete="off" onSubmit={submit}>
      <p className="adm-hint">
        Оба ключа лежат в VK Рекламе: «Настройки» → «Доступ к API». Храним их в зашифрованном виде и
        больше нигде не показываем.
      </p>
      <div className="form-field">
        <label htmlFor="keys-id">Client ID</label>
        <input
          id="keys-id"
          type="text"
          maxLength={512}
          autoComplete="off"
          autoCapitalize="none"
          spellCheck={false}
          value={keyId}
          onChange={(event) => setKeyId(event.target.value)}
        />
      </div>
      <PasswordField label="Client Secret" value={secret} onChange={setSecret} autoComplete="off" />
      <Notice message={message} />
      {sharedReason ? (
        <div className="adm-warn" role="alert">
          <p>
            <strong>Этот рекламный кабинет у нас общий.</strong> {sharedReason}
          </p>
          <p>
            Если это рекламный кабинет клиента <strong>{clientName}</strong>, закрепите его. Другим
            клиентам он станет недоступен.
          </p>
          <div className="adm-actions">
            <button
              className="btn btn--primary"
              type="button"
              disabled={busy}
              onClick={() => send(true)}
            >
              {busy ? "Закрепляем…" : "Закрепить за клиентом"}
            </button>
            <button
              className="btn"
              type="button"
              disabled={busy}
              onClick={() => setSharedReason(null)}
            >
              Отмена
            </button>
          </div>
        </div>
      ) : (
        <button className="btn btn--primary" type="submit" disabled={busy}>
          {busy ? "Проверяем в VK…" : "Подключить"}
        </button>
      )}
    </form>
  );
}
