"use client";

import { useEffect, useState } from "react";

import { useAction } from "@/lib/adminAction";
import {
  adminSend,
  errorCode,
  errorText,
  reasonText,
  type ClientDetail,
  type Connection,
  type KotbotAction,
  type KotbotCandidate,
} from "@/lib/adminApi";
import { ApiError } from "@/lib/api";
import { formatDateTime } from "@/lib/adminFormat";
import { routeHash } from "@/lib/adminRoute";

import { CopyText } from "../ui/CopyText";
import { Notice } from "../ui/Notice";
import { KeysForm } from "./KeysForm";

type Step = "create" | "repeat" | "wait" | "cancel";
type Choice = { confirm_ref?: string; reject_refs?: string[] };

const OUTCOME: Record<string, string> = {
  sent: "Готово: рекламный кабинет создан, ключи попросили. Обычно их присылают за несколько минут.",
  queued: "Рекламный кабинет создан. Просьба о ключах уйдёт сама в ближайшие минуты.",
  cancelled: "Запрос снят.",
  unchanged: "Ждём дальше, в чат ничего не отправляли.",
};

/** Автомат kotbot: создаёт рекламный кабинет, просит ключи и ждёт их. */
export function KotbotPanel({
  client,
  onConnection,
  onReload,
}: {
  client: ClientDetail;
  onConnection: (connection: Connection) => void;
  onReload: () => void;
}) {
  const { connection } = client;
  const request = connection.request;
  const [candidates, setCandidates] = useState<KotbotCandidate[]>([]);
  const [rejected, setRejected] = useState<string[]>([]);
  const [lastStep, setLastStep] = useState<Step>("create");
  const [showKeys, setShowKeys] = useState(false);
  const [longWait, setLongWait] = useState(false);
  const { busy, message, run } = useAction();

  const creating = request?.status === "creating";
  const failed = request?.status === "create_failed";
  const waiting = connection.state === "waiting_keys" && request != null;
  const missing = [
    client.full_name ? null : "имя или название",
    client.tax_id ? null : "ИНН",
  ].filter(Boolean);

  function act(step: Step, choice: Choice = {}) {
    setLastStep(step);
    const long = step === "create" || step === "repeat";
    setLongWait(long);
    void run(
      async () => {
        const result = await adminSend<KotbotAction>(
          "POST",
          `/clients/${client.id}/connection/kotbot/${step}`,
          long ? choice : undefined,
        );
        setCandidates(result.candidates);
        onConnection(result.connection);
        if (result.outcome === "failed") {
          throw new Error(
            reasonText(result.connection.request?.last_error) ??
              "Не получилось. Попробуйте ещё раз.",
          );
        }
        return step === "repeat" && waiting && result.outcome === "sent"
          ? "Напомнили в чате. Когда ключи придут, подключим сами."
          : OUTCOME[result.outcome];
      },
      (error) => {
        if (error instanceof ApiError) {
          if (errorCode(error) === null && error.status === 404) {
            return "Сервер ещё не умеет создавать рекламные кабинеты через kotbot. Выберите другой способ.";
          }
          // Состояние могло уйти вперёд: показываем его, а не только отказ.
          onReload();
          return errorText(error);
        }
        if (error instanceof TypeError && long) {
          onReload();
          return "Ответа не дождались, но создание могло продолжиться. Проверяем состояние.";
        }
        return error instanceof TypeError ? errorText(error) : (error as Error).message;
      },
    );
  }

  if (candidates.length) {
    return (
      <div className="adm-stack">
        <p>
          <strong>В kotbot уже есть похожий рекламный кабинет.</strong> Это кабинет клиента{" "}
          <strong>{client.display_name}</strong>?
        </p>
        <div className="adm-list">
          {candidates.map((item) => (
            <div className="adm-row adm-row--static" key={item.external_ref}>
              <span className="adm-row__main">
                <span className="adm-row__title">{item.title}</span>
                <span className="adm-row__meta adm-mono">{item.external_ref}</span>
              </span>
              <span className="adm-row__side">
                <button
                  className="btn"
                  type="button"
                  disabled={busy}
                  onClick={() => act(lastStep, { confirm_ref: item.external_ref })}
                >
                  Это он
                </button>
              </span>
            </div>
          ))}
        </div>
        <div className="adm-actions">
          <button
            className="btn"
            type="button"
            disabled={busy}
            onClick={() => {
              // Накопленный список: иначе на второй раз ядро предложит уже отвергнутых.
              const refs = [...rejected, ...candidates.map((item) => item.external_ref)];
              setRejected(refs);
              act(lastStep, { reject_refs: refs });
            }}
          >
            {candidates.length > 1 ? "Ни один не наш, создать новый" : "Не наш, создать новый"}
          </button>
        </div>
        {busy ? <LongWait /> : null}
        <Notice message={message} />
      </div>
    );
  }

  return (
    <div className="adm-stack">
      {request ? null : (
        <p>
          Создадим рекламный кабинет в kotbot и сами попросим ключи. Когда они придут, подключим его
          и пришлём уведомление.
        </p>
      )}

      {!request && missing.length ? (
        <p className="adm-warn">
          Сначала укажите {missing.join(" и ")} клиента.{" "}
          <a href={routeHash.client(client.id, "data")}>Открыть данные клиента</a>
        </p>
      ) : null}

      {creating && !busy ? (
        <p role="status">
          <strong>Рекламный кабинет создаётся.</strong> Это занимает до нескольких минут, страницу
          можно закрыть.
        </p>
      ) : null}

      {failed && !message ? (
        <p className="result show err adm-notice">
          {reasonText(request?.last_error) ?? "Создать рекламный кабинет не получилось."}
        </p>
      ) : null}

      {waiting ? (
        <>
          <p>
            <strong>Ждём ключи.</strong>{" "}
            {request.sent_at ? `Попросили ${formatDateTime(request.sent_at)}. ` : ""}
            {request.repeated_at ? `Напомнили ${formatDateTime(request.repeated_at)}. ` : ""}
            Когда придут, подключим сами и сообщим.
          </p>
          {request.warned_at && !request.repeated_at ? (
            <p className="note">
              Ключей нет дольше обычного. Можно подождать, один раз напомнить или сменить способ
              подключения.
            </p>
          ) : null}
          {request.channel === "manual" && request.message_text ? (
            <div className="adm-warn">
              <p>
                <strong>Отправьте просьбу сами.</strong> Написать в чат kotbot автоматически не
                получилось.
              </p>
              <CopyText label="Текст для чата kotbot" text={request.message_text} />
            </div>
          ) : null}
        </>
      ) : null}

      {busy && longWait ? <LongWait /> : null}
      <Notice message={message} />

      <div className="adm-actions">
        {!request ? (
          <button
            className="btn btn--primary"
            type="button"
            disabled={busy || missing.length > 0}
            onClick={() => act("create")}
            data-tour="kotbot-create"
          >
            {busy ? "Создаём…" : "Создать рекламный кабинет"}
          </button>
        ) : null}
        {failed ? (
          <button
            className="btn btn--primary"
            type="button"
            disabled={busy}
            onClick={() => act("repeat")}
          >
            {busy ? "Пробуем…" : "Попробовать ещё раз"}
          </button>
        ) : null}
        {waiting ? (
          <>
            {request.warned_at ? (
              <button className="btn" type="button" disabled={busy} onClick={() => act("wait")}>
                Ждать
              </button>
            ) : null}
            {!request.repeated_at ? (
              <button className="btn" type="button" disabled={busy} onClick={() => act("repeat")}>
                Напомнить в чате
              </button>
            ) : null}
            <button
              className="btn"
              type="button"
              aria-expanded={showKeys}
              onClick={() => setShowKeys((open) => !open)}
            >
              Ключи уже у меня
            </button>
          </>
        ) : null}
        {request && !creating ? (
          <button
            className="btn btn--ghost"
            type="button"
            disabled={busy}
            onClick={() => act("cancel")}
          >
            Снять запрос
          </button>
        ) : null}
      </div>

      {waiting && showKeys ? (
        <KeysForm
          clientId={client.id}
          clientName={client.display_name}
          onConnected={onConnection}
        />
      ) : null}
    </div>
  );
}

/** Запрос идёт до нескольких минут: счётчик показывает, что панель не зависла. */
function LongWait() {
  const [seconds, setSeconds] = useState(0);

  useEffect(() => {
    const startedAt = Date.now();
    const timer = setInterval(() => setSeconds(Math.floor((Date.now() - startedAt) / 1000)), 1000);
    return () => clearInterval(timer);
  }, []);

  return (
    <div className="adm-wait">
      <p role="status">
        Создаём рекламный кабинет и просим ключи. Это может занять несколько минут, повторно
        нажимать не нужно.
      </p>
      <p className="adm-mono" aria-hidden="true">
        {Math.floor(seconds / 60)}:{String(seconds % 60).padStart(2, "0")}
      </p>
    </div>
  );
}
