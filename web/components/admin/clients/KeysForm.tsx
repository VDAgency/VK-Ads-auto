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
  const [refused, setRefused] = useState<{ id: string; secret: string; reason: string } | null>(
    null,
  );
  const { busy, message, setMessage, run } = useAction();

  // «Закрепить» относится только к той паре, на которую ядро ответило «общий».
  const pair = { id: keyId.trim(), secret: secret.trim() };
  const shared = refused?.id === pair.id && refused.secret === pair.secret ? refused : null;

  function send(takeShared: boolean) {
    void run(async () => {
      try {
        const connection = await adminSend<Connection>("POST", `/clients/${clientId}/keys`, {
          client_id: pair.id,
          client_secret: pair.secret,
          take_shared: takeShared,
        });
        setKeyId("");
        setSecret("");
        setRefused(null);
        onConnected(connection);
      } catch (error) {
        if (errorCode(error) === "needs_operator" && !takeShared) {
          setRefused({ ...pair, reason: errorText(error) });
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
    setRefused(null);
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
      {shared ? (
        <div className="adm-warn" role="alert">
          <p>
            <strong>Этот рекламный кабинет у нас общий.</strong> {shared.reason}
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
            <button className="btn" type="button" disabled={busy} onClick={() => setRefused(null)}>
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
