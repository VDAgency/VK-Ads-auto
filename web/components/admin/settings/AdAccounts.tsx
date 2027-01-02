"use client";

import { useState, type FormEvent } from "react";

import { useAction } from "@/lib/adminAction";
import {
  adminSend,
  HEALTH_RU,
  isHealthBad,
  type AdAccount,
  type ClientRow,
  type Paged,
} from "@/lib/adminApi";
import { formatBalance } from "@/lib/adminFormat";
import { routeHash } from "@/lib/adminRoute";
import { useAdminResource } from "@/lib/useAdminResource";

import { HealthBadge } from "../ui/Badge";
import { ConfirmDialog } from "../ui/ConfirmDialog";
import { EmptyState } from "../ui/EmptyState";
import { ErrorState } from "../ui/ErrorState";
import { Notice } from "../ui/Notice";
import { PasswordField } from "../ui/PasswordField";
import { SkeletonRows } from "../ui/Skeleton";

/** Все рекламные кабинеты. Кабинет клиента обычно подключают в его карточке. */
export function AdAccounts() {
  const [state, reload] = useAdminResource<{ items: AdAccount[] }>("/ad-accounts");
  const [clients] = useAdminResource<Paged<ClientRow>>("/clients?status=active");
  const [adding, setAdding] = useState(false);
  const [removing, setRemoving] = useState<AdAccount | null>(null);
  const [moving, setMoving] = useState<AdAccount | null>(null);
  const { busy, message, setMessage, run } = useAction();
  const clientItems = clients.status === "ready" ? clients.data.items : [];

  return (
    <>
      <p className="adm-lead">
        Рекламный кабинет клиента удобнее подключать в карточке клиента, на вкладке «Подключение».
        Здесь видны все сразу, а по готовому ключу доступа можно добавить общий.
      </p>
      <div className="adm-actions">
        <button
          className="btn"
          type="button"
          aria-expanded={adding}
          onClick={() => setAdding((open) => !open)}
          data-tour="accounts-add"
        >
          {adding ? "Свернуть" : "Добавить по ключу доступа"}
        </button>
      </div>
      {adding ? (
        <AddAccount
          clients={clientItems}
          onAdded={(account) => {
            setAdding(false);
            setMessage({
              text: [`Рекламный кабинет «${account.title}» добавлен.`, account.note]
                .filter(Boolean)
                .join(" "),
              ok: true,
            });
            reload();
          }}
        />
      ) : null}
      <Notice message={message} />

      {state.status === "loading" ? <SkeletonRows count={3} /> : null}
      {state.status === "error" ? <ErrorState error={state.error} onRetry={reload} /> : null}
      {state.status === "ready" && !state.data.items.length ? (
        <EmptyState
          title="Рекламных кабинетов пока нет."
          description="Без них создавать кампании негде. Откройте клиента и подключите его рекламный кабинет."
          action={{ label: "К клиентам", href: routeHash.clients() }}
        />
      ) : null}
      {state.status === "ready" && state.data.items.length ? (
        <div className="adm-list" data-tour="accounts-list">
          {state.data.items.map((account) => (
            <div className="adm-row adm-row--static adm-account" key={account.id}>
              <div className="adm-row__main">
                <p className="adm-row__title">
                  {account.title} <HealthBadge health={account.health} />
                </p>
                <p className="adm-row__meta">
                  № {account.external_id} · баланс {formatBalance(account.balance_rub)}
                </p>
                <p className="adm-row__meta">
                  {account.client_id ? (
                    <>
                      Клиент:{" "}
                      <a href={routeHash.client(account.client_id, "connection")}>
                        {account.client_name || "без имени"}
                      </a>
                    </>
                  ) : (
                    "Общий, не закреплён за клиентом"
                  )}
                </p>
                {account.advertiser_kind === "third_party" ? (
                  <p className="adm-row__meta">
                    Рекламодатель: {account.advertiser_name || "не указан"}
                    {account.advertiser_inn ? `, ИНН ${account.advertiser_inn}` : ""}
                  </p>
                ) : null}
                {isHealthBad(account.health) ? (
                  <p className="adm-field-error">
                    {account.health === "unauthorized"
                      ? "VK не принимает сохранённый доступ. Обновите ключи."
                      : "VK не ответил на последней проверке. Проверьте ещё раз."}
                  </p>
                ) : null}
              </div>
              <div className="adm-row__side">
                <button
                  className="btn"
                  type="button"
                  disabled={busy}
                  aria-label={`Проверить доступ: ${account.title}`}
                  onClick={() =>
                    void run(async () => {
                      const checked = await adminSend<AdAccount>(
                        "POST",
                        `/ad-accounts/${account.id}/check`,
                      );
                      reload();
                      return `«${checked.title}»: ${HEALTH_RU[checked.health] ?? "состояние неизвестно"}.`;
                    })
                  }
                >
                  Проверить
                </button>
                <button
                  className="btn"
                  type="button"
                  aria-label={`Сменить клиента: ${account.title}`}
                  onClick={() => setMoving(account)}
                >
                  Сменить клиента
                </button>
                <button
                  className="btn btn--ghost"
                  type="button"
                  aria-label={`Удалить рекламный кабинет «${account.title}»`}
                  onClick={() => setRemoving(account)}
                >
                  Удалить
                </button>
              </div>
            </div>
          ))}
        </div>
      ) : null}

      {removing ? (
        <ConfirmDialog
          title="Удалить рекламный кабинет?"
          confirmLabel="Удалить"
          busyLabel="Удаляем…"
          danger
          onClose={() => setRemoving(null)}
          onConfirm={async () => {
            await adminSend("DELETE", `/ad-accounts/${removing.id}`);
            setRemoving(null);
            setMessage({ text: "Рекламный кабинет удалён из панели.", ok: true });
            reload();
          }}
        >
          <p>
            «{removing.title}» пропадёт из панели, сохранённый доступ сотрём. В самой VK Рекламе
            ничего не изменится, кампании останутся в отчётах.
          </p>
        </ConfirmDialog>
      ) : null}
      {moving ? (
        <MoveAccount
          account={moving}
          clients={clientItems}
          onClose={() => setMoving(null)}
          onMoved={() => {
            setMoving(null);
            reload();
          }}
        />
      ) : null}
    </>
  );
}

function ClientSelect({
  id,
  label,
  value,
  clients,
  onChange,
}: {
  id: string;
  label: string;
  value: string;
  clients: ClientRow[];
  onChange: (value: string) => void;
}) {
  return (
    <div className="form-field">
      <label htmlFor={id}>{label}</label>
      <select id={id} value={value} onChange={(event) => onChange(event.target.value)}>
        <option value="">Общий, без клиента</option>
        {value && !clients.some((client) => String(client.id) === value) ? (
          <option value={value}>Клиент №{value}</option>
        ) : null}
        {clients.map((client) => (
          <option key={client.id} value={client.id}>
            {client.display_name}
          </option>
        ))}
      </select>
    </div>
  );
}

function MoveAccount({
  account,
  clients,
  onClose,
  onMoved,
}: {
  account: AdAccount;
  clients: ClientRow[];
  onClose: () => void;
  onMoved: () => void;
}) {
  const [clientId, setClientId] = useState(account.client_id ? String(account.client_id) : "");

  return (
    <ConfirmDialog
      title="Чей это рекламный кабинет?"
      confirmLabel="Сохранить"
      busyLabel="Сохраняем…"
      onClose={onClose}
      onConfirm={async () => {
        await adminSend("PATCH", `/ad-accounts/${account.id}/client`, {
          client_id: clientId ? Number(clientId) : null,
        });
        onMoved();
      }}
    >
      <p>
        С «{account.title}» будут списываться деньги за рекламу выбранного клиента. Общий можно
        выбрать для любого.
      </p>
      <ClientSelect
        id="move-account"
        label="Клиент"
        value={clientId}
        clients={clients}
        onChange={setClientId}
      />
    </ConfirmDialog>
  );
}

function AddAccount({
  clients,
  onAdded,
}: {
  clients: ClientRow[];
  onAdded: (account: AdAccount) => void;
}) {
  const [token, setToken] = useState("");
  const [clientId, setClientId] = useState("");
  const [kind, setKind] = useState<"owner" | "third_party">("owner");
  const [name, setName] = useState("");
  const [inn, setInn] = useState("");
  const { busy, message, setMessage, run } = useAction();

  function submit(event: FormEvent) {
    event.preventDefault();
    const value = token.trim();
    if (!value) {
      setMessage({ text: "Вставьте ключ доступа.", ok: false });
      return;
    }
    const other = kind === "third_party";
    void run(async () => {
      const account = await adminSend<AdAccount>("POST", "/ad-accounts", {
        token: value,
        client_id: clientId ? Number(clientId) : null,
        advertiser_kind: kind,
        advertiser_name: other ? name.trim() || null : null,
        advertiser_inn: other ? inn.trim() || null : null,
      });
      onAdded(account);
    });
  }

  return (
    <form className="adm-card adm-card--narrow" noValidate autoComplete="off" onSubmit={submit}>
      <h2 className="adm-subtitle">Добавить по ключу доступа</h2>
      <p className="adm-warn">
        Такой ключ часто действует только сутки, потом доступ пропадёт. Надёжнее подключить
        рекламный кабинет парой ключей Client ID и Client Secret в карточке клиента.
      </p>
      <PasswordField
        label="Ключ доступа (access_token)"
        hint="VK Реклама: «Настройки» → «Доступ к API». Название подставим сами."
        value={token}
        onChange={setToken}
        autoComplete="off"
      />
      <ClientSelect
        id="add-account-client"
        label="Чей рекламный кабинет"
        value={clientId}
        clients={clients}
        onChange={setClientId}
      />
      <fieldset className="form-field">
        <legend>Чью рекламу размещаем</legend>
        <label className="adm-choice">
          <input
            type="radio"
            name="advertiser_kind"
            checked={kind === "owner"}
            onChange={() => setKind("owner")}
          />
          <span>Владельца рекламного кабинета</span>
        </label>
        <label className="adm-choice">
          <input
            type="radio"
            name="advertiser_kind"
            checked={kind === "third_party"}
            onChange={() => setKind("third_party")}
          />
          <span>Другого человека или компании</span>
        </label>
      </fieldset>
      {kind === "third_party" ? (
        <>
          <div className="form-field">
            <label htmlFor="add-account-name">Рекламодатель</label>
            <input
              id="add-account-name"
              type="text"
              maxLength={255}
              value={name}
              onChange={(event) => setName(event.target.value)}
            />
          </div>
          <div className="form-field">
            <label htmlFor="add-account-inn">ИНН рекламодателя</label>
            <input
              id="add-account-inn"
              type="text"
              inputMode="numeric"
              maxLength={12}
              value={inn}
              onChange={(event) => setInn(event.target.value)}
            />
          </div>
        </>
      ) : null}
      <Notice message={message} />
      <button className="btn btn--primary" type="submit" disabled={busy}>
        {busy ? "Проверяем в VK…" : "Добавить"}
      </button>
    </form>
  );
}
