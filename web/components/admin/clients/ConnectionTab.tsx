"use client";

import { useEffect, useState } from "react";

import { useAction } from "@/lib/adminAction";
import {
  adminSend,
  HEALTH_RU,
  reasonText,
  type AdAccount,
  type ClientDetail,
  type Connection,
  type ConnectionRequest,
} from "@/lib/adminApi";
import { formatBalance, formatDateTime } from "@/lib/adminFormat";
import { routeHash } from "@/lib/adminRoute";

import { ConnectionBadge, HealthBadge } from "../ui/Badge";
import { ConfirmDialog } from "../ui/ConfirmDialog";
import { Facts } from "../ui/Facts";
import { Notice } from "../ui/Notice";
import { KeysForm } from "./KeysForm";
import { KotbotPanel } from "./KotbotPanel";

/** Как часто смотреть, не создался ли кабинет и не пришли ли ключи. */
const POLL_MS = 15_000;

const METHOD_HINT: Record<string, string> = {
  kotbot: "Создаём рекламный кабинет сами, ключи присылает kotbot. Клиент ничего не делает.",
  client_keys: "У клиента свой рекламный кабинет, ключи из него даёт он сам.",
  agency: "Заводим рекламный кабинет клиента внутри нашего агентства VK.",
  oauth: "Клиент нажимает «Разрешить» во ВКонтакте, ключи не нужны.",
};

export function ConnectionTab({
  client,
  onConnection,
  onReload,
}: {
  client: ClientDetail;
  onConnection: (connection: Connection) => void;
  onReload: () => void;
}) {
  const { connection } = client;
  const account = connection.ad_account;
  const archived = client.archived_at != null;
  const moving = connection.state === "creating" || connection.state === "waiting_keys";
  const failed = connection.request?.status === "create_failed";

  useEffect(() => {
    if (!moving || failed) return;
    const timer = setInterval(() => {
      if (document.visibilityState === "visible") onReload();
    }, POLL_MS);
    return () => clearInterval(timer);
  }, [moving, failed, onReload]);

  return (
    <>
      <section className="adm-card" data-tour="connection-state">
        <div className="adm-card__head">
          <h3 className="adm-subtitle">Рекламный кабинет</h3>
          <ConnectionBadge state={connection.state} title={connection.state_title} />
        </div>

        {account ? <AccountFacts account={account} onReload={onReload} /> : null}

        {connection.state === "review" && connection.request ? (
          <KeysReview
            request={connection.request}
            clientName={client.display_name}
            onReload={onReload}
          />
        ) : null}

        {archived ? (
          <p className="note">Клиент в архиве. Чтобы подключать, верните его в работу.</p>
        ) : null}

        {!archived && connection.state === "attention" ? (
          <div className="adm-stack">
            <p>
              VK больше не принимает сохранённый доступ. Введите ключи этого рекламного кабинета ещё
              раз.
            </p>
            <KeysForm
              clientId={client.id}
              clientName={client.display_name}
              onConnected={onConnection}
            />
          </div>
        ) : null}

        {!archived && connection.state === "connected" ? (
          <details className="adm-details">
            <summary>Заменить ключи</summary>
            <KeysForm
              clientId={client.id}
              clientName={client.display_name}
              onConnected={onConnection}
            />
          </details>
        ) : null}

        {!archived && !["connected", "attention", "review"].includes(connection.state) ? (
          <MethodPanel client={client} onConnection={onConnection} onReload={onReload} />
        ) : null}
      </section>

      {archived || connection.state === "connected" ? null : (
        <MethodPicker client={client} onConnection={onConnection} />
      )}
    </>
  );
}

function AccountFacts({
  account,
  onReload,
}: {
  account: NonNullable<Connection["ad_account"]>;
  onReload: () => void;
}) {
  const { busy, message, run } = useAction();

  return (
    <>
      <Facts
        items={[
          ["Название", account.title],
          [
            "Номер в VK",
            <span className="adm-mono" key="id">
              {account.external_id}
            </span>,
          ],
          ["Доступ", <HealthBadge key="health" health={account.health} />],
          ["Баланс", formatBalance(account.balance_rub)],
          [
            "Проверяли",
            account.health_checked_at ? formatDateTime(account.health_checked_at) : "ещё нет",
          ],
        ]}
      />
      <Notice message={message} />
      <div className="adm-actions">
        <button
          className="btn"
          type="button"
          disabled={busy}
          onClick={() =>
            void run(async () => {
              const checked = await adminSend<AdAccount>(
                "POST",
                `/ad-accounts/${account.id}/check`,
              );
              onReload();
              return `Проверили: ${HEALTH_RU[checked.health] ?? "состояние неизвестно"}.`;
            })
          }
        >
          {busy ? "Проверяем…" : "Проверить доступ"}
        </button>
      </div>
    </>
  );
}

/** Ключи пришли, но номер кабинета не совпал с ожидаемым: решает человек. */
function KeysReview({
  request,
  clientName,
  onReload,
}: {
  request: ConnectionRequest;
  clientName: string;
  onReload: () => void;
}) {
  const { busy, message, run } = useAction();
  const reason = reasonText(request.last_error);

  return (
    <div className="adm-stack" data-tour="keys-review">
      <p>
        <strong>Ключи пришли, но это может быть чужой рекламный кабинет.</strong> Сравните номера и
        решите, принадлежит ли он клиенту <strong>{clientName}</strong>.
      </p>
      <Facts
        items={[
          [
            "Ждали",
            [request.cabinet_title, request.cabinet_ref].filter(Boolean).join(", ") ||
              "номер неизвестен",
          ],
          [
            "Пришёл",
            [request.found_title, request.found_external_id].filter(Boolean).join(", ") ||
              "номер неизвестен",
          ],
        ]}
      />
      {reason ? <p className="adm-hint">{reason}</p> : null}
      <Notice message={message} />
      <div className="adm-actions">
        <button
          className="btn btn--primary"
          type="button"
          disabled={busy || !request.found_external_id}
          onClick={() =>
            void run(async () => {
              await adminSend("POST", `/key-requests/${request.id}/confirm`, {
                external_id: request.found_external_id,
              });
              onReload();
            })
          }
        >
          Да, подключить
        </button>
        <button
          className="btn"
          type="button"
          disabled={busy}
          onClick={() =>
            void run(async () => {
              await adminSend("POST", `/key-requests/${request.id}/reject`);
              onReload();
            })
          }
        >
          Нет, ждать другие
        </button>
      </div>
    </div>
  );
}

function MethodPanel({
  client,
  onConnection,
  onReload,
}: {
  client: ClientDetail;
  onConnection: (connection: Connection) => void;
  onReload: () => void;
}) {
  const { connection } = client;
  const method = connection.methods.find((item) => item.method === connection.method);

  // Способ по умолчанию мог перестать работать: предлагать его кнопки бесполезно.
  if (method && !method.available && !connection.request) {
    return (
      <p className="adm-warn">
        Способ «{method.title}» сейчас недоступен{method.reason ? `: ${method.reason}` : ""}.
        Выберите другой ниже.
      </p>
    );
  }

  if (connection.method === "kotbot") {
    return <KotbotPanel client={client} onConnection={onConnection} onReload={onReload} />;
  }

  if (connection.method === "client_keys") {
    return <ClientKeysPanel client={client} onConnection={onConnection} />;
  }

  if (connection.method === "agency") {
    return <AgencyPanel client={client} onReload={onReload} />;
  }

  return (
    <p>
      Клиент открывает личный кабинет, раздел «Рекламный кабинет», и нажимает «Разрешить». После
      этого рекламный кабинет подключится сам.
    </p>
  );
}

function ClientKeysPanel({
  client,
  onConnection,
}: {
  client: ClientDetail;
  onConnection: (connection: Connection) => void;
}) {
  const { busy, message, run } = useAction();

  async function askClient() {
    // Просьба уходит, когда способ выбран для самого клиента, а не взят из настроек.
    onConnection(
      await adminSend<Connection>("PATCH", `/clients/${client.id}/connection`, {
        method: "client_keys",
      }),
    );
    return "Отправляем клиенту просьбу ввести ключи. Дошла ли она, видно вверху карточки.";
  }

  return (
    <div className="adm-stack">
      <p>
        Клиент сам вводит ключи в личном кабинете, в разделе «Рекламный кабинет». Там же есть
        подсказка по шагам. Если он прислал ключи вам, введите их здесь.
      </p>
      {client.connection.method_is_default ? (
        <button className="btn" type="button" disabled={busy} onClick={() => void run(askClient)}>
          {busy ? "Отправляем…" : "Попросить ключи у клиента"}
        </button>
      ) : null}
      <Notice message={message} />
      <KeysForm clientId={client.id} clientName={client.display_name} onConnected={onConnection} />
    </div>
  );
}

function AgencyPanel({ client, onReload }: { client: ClientDetail; onReload: () => void }) {
  const { busy, message, run } = useAction();
  const ready = Boolean(client.full_name && client.tax_id);

  return (
    <div className="adm-stack">
      <p>Рекламный кабинет заведём в нашем агентстве VK на данные клиента:</p>
      <Facts
        items={[
          ["Рекламодатель", client.full_name || "не указан"],
          ["ИНН", client.tax_id || "не указан"],
        ]}
      />
      {ready ? null : (
        <p className="adm-warn">
          Нужны имя и ИНН. <a href={routeHash.client(client.id, "data")}>Открыть данные клиента</a>
        </p>
      )}
      <Notice message={message} />
      <div className="adm-actions">
        <button
          className="btn btn--primary"
          type="button"
          disabled={busy || !ready}
          onClick={() =>
            void run(async () => {
              await adminSend("POST", "/ad-accounts/agency-cabinets", {
                client_id: client.id,
                full_name: client.full_name,
                tax_id: client.tax_id,
              });
              onReload();
              return "Рекламный кабинет создан и подключён.";
            })
          }
        >
          {busy ? "Создаём…" : "Создать рекламный кабинет"}
        </button>
      </div>
    </div>
  );
}

function MethodPicker({
  client,
  onConnection,
}: {
  client: ClientDetail;
  onConnection: (connection: Connection) => void;
}) {
  const { connection } = client;
  const [next, setNext] = useState<{ method: string | null; title: string } | null>(null);
  const { busy, message, run } = useAction();

  async function change(method: string | null) {
    onConnection(
      await adminSend<Connection>("PATCH", `/clients/${client.id}/connection`, { method }),
    );
  }

  function pick(method: string | null, title: string) {
    // Смена способа снимает открытый запрос: об этом нужно сказать до, а не после.
    if (connection.request) setNext({ method, title });
    else void run(() => change(method));
  }

  return (
    <section className="adm-card" data-tour="connection-methods">
      <h3 className="adm-subtitle">Способ подключения</h3>
      <ul className="adm-methods">
        {connection.methods.map((item) => {
          const current = item.method === connection.method;
          return (
            <li
              key={item.method}
              className={
                current
                  ? "adm-method is-current"
                  : item.available
                    ? "adm-method"
                    : "adm-method is-off"
              }
            >
              <span className="adm-row__main">
                <span className="adm-row__title">{item.title}</span>
                <span className="adm-row__meta">
                  {item.available
                    ? METHOD_HINT[item.method]
                    : `Недоступен: ${item.reason ?? "причина не указана"}`}
                </span>
              </span>
              {current ? (
                <span className="adm-method__now">
                  {connection.method_is_default ? "Выбран, как в настройках" : "Выбран"}
                </span>
              ) : (
                <button
                  className="btn"
                  type="button"
                  disabled={busy || !item.available}
                  aria-label={`Выбрать способ «${item.title}»`}
                  onClick={() => pick(item.method, item.title)}
                >
                  Выбрать
                </button>
              )}
            </li>
          );
        })}
      </ul>
      <Notice message={message} />
      {connection.method_is_default ? null : (
        <button
          className="adm-link"
          type="button"
          disabled={busy}
          onClick={() => pick(null, "как в настройках")}
        >
          Вернуть способ из настроек
        </button>
      )}

      {next ? (
        <ConfirmDialog
          title="Сменить способ подключения?"
          confirmLabel="Сменить способ"
          busyLabel="Меняем…"
          onClose={() => setNext(null)}
          onConfirm={async () => {
            await change(next.method);
            setNext(null);
          }}
        >
          <p>
            Новый способ: {next.title}. Открытый запрос ключей снимем: если они придут позже, сами
            не подключатся.
          </p>
        </ConfirmDialog>
      ) : null}
    </section>
  );
}
