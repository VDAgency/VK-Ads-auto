"use client";

import { useState, type FormEvent } from "react";

import { useAction } from "@/lib/adminAction";
import {
  adminSend,
  errorCode,
  errorField,
  type ClientBankDetails,
  type ClientDetail,
  type Discount,
} from "@/lib/adminApi";
import type { FormField } from "@/lib/adminForms";
import { routeHash } from "@/lib/adminRoute";
import { useAdminResource } from "@/lib/useAdminResource";

import { Badge } from "../ui/Badge";
import { ConfirmDialog } from "../ui/ConfirmDialog";
import { ErrorState } from "../ui/ErrorState";
import { Facts } from "../ui/Facts";
import { FormControl } from "../ui/FormControl";
import { Notice } from "../ui/Notice";
import { SkeletonRows } from "../ui/Skeleton";

type ContactKey = "full_name" | "email" | "phone" | "telegram" | "tax_id";

const FIELDS: (FormField & { key: ContactKey })[] = [
  { key: "full_name", label: "Имя или название", maxLength: 200 },
  { key: "email", label: "Почта", type: "email", maxLength: 254 },
  { key: "phone", label: "Телефон", type: "tel", maxLength: 24 },
  { key: "telegram", label: "Telegram", hint: "@имя", maxLength: 64 },
  { key: "tax_id", label: "ИНН", hint: "10 цифр у компании, 12 у человека", maxLength: 12 },
];

export function DataTab({
  client,
  onClient,
}: {
  client: ClientDetail;
  onClient: (client: ClientDetail) => void;
}) {
  return (
    <div data-tour="client-data">
      <ContactsForm client={client} onClient={onClient} />
      <Requisites details={client.bank_details} />
      <Discounts clientId={client.id} />
      <Access client={client} />
      <Archive client={client} onClient={onClient} />
    </div>
  );
}

function ContactsForm({
  client,
  onClient,
}: {
  client: ClientDetail;
  onClient: (client: ClientDetail) => void;
}) {
  const [edits, setEdits] = useState<Partial<Record<ContactKey, string>>>({});
  const [existingId, setExistingId] = useState<number | null>(null);
  const { busy, message, run } = useAction();
  const changed = FIELDS.filter(
    ({ key }) => edits[key] !== undefined && edits[key].trim() !== (client[key] ?? ""),
  );

  function submit(event: FormEvent) {
    event.preventDefault();
    if (!changed.length) return;
    setExistingId(null);
    void run(async () => {
      try {
        onClient(
          await adminSend<ClientDetail>(
            "PATCH",
            `/clients/${client.id}`,
            Object.fromEntries(changed.map(({ key }) => [key, edits[key]?.trim() || null])),
          ),
        );
      } catch (error) {
        if (errorCode(error) === "client_exists") {
          setExistingId(Number(errorField(error, "client_id")) || null);
        }
        throw error;
      }
      setEdits({});
      return "Данные сохранены.";
    });
  }

  return (
    <form className="adm-card" noValidate onSubmit={submit}>
      <h3 className="adm-subtitle">Контакты и ИНН</h3>
      <div className="adm-form-grid">
        {FIELDS.map((field) => (
          <FormControl
            key={field.key}
            field={field}
            value={edits[field.key] ?? client[field.key] ?? ""}
            onChange={(value) => setEdits((current) => ({ ...current, [field.key]: value }))}
          />
        ))}
      </div>
      <Notice message={message} />
      {existingId ? (
        <p>
          <a href={routeHash.client(existingId)}>Открыть карточку того клиента</a>
        </p>
      ) : null}
      <button className="btn btn--primary" type="submit" disabled={busy || !changed.length}>
        {busy ? "Сохраняем…" : "Сохранить"}
      </button>
    </form>
  );
}

function Requisites({ details }: { details: ClientBankDetails | null }) {
  return (
    <section className="adm-card">
      <h3 className="adm-subtitle">Реквизиты для документов</h3>
      {details ? (
        <Facts
          items={[
            ["Плательщик", details.payer_name],
            ["Банк", details.bank_name],
            ["БИК", details.bik],
            ["Расчётный счёт", details.settlement_account],
            ["Корр. счёт", details.correspondent_account],
          ]}
        />
      ) : (
        <p className="adm-hint">Пока пусто. Клиент заполняет их сам в личном кабинете.</p>
      )}
    </section>
  );
}

const MONTHS = [
  "январь",
  "февраль",
  "март",
  "апрель",
  "май",
  "июнь",
  "июль",
  "август",
  "сентябрь",
  "октябрь",
  "ноябрь",
  "декабрь",
];

function monthTitle(month: string): string {
  const [year, number] = month.split("-");
  return `${MONTHS[Number(number) - 1] ?? number} ${year}`;
}

function Discounts({ clientId }: { clientId: number }) {
  const [state, reload] = useAdminResource<{ items: Discount[] }>(`/clients/${clientId}/discounts`);
  const { busy, message, run } = useAction();

  return (
    <section className="adm-card">
      <h3 className="adm-subtitle">Скидки за рекомендации</h3>
      {state.status === "loading" ? <SkeletonRows count={1} /> : null}
      {state.status === "error" ? <ErrorState error={state.error} onRetry={reload} /> : null}
      {state.status === "ready" && !state.data.items.length ? (
        <p className="adm-hint">Скидок нет. Они появляются, когда клиент приводит знакомых.</p>
      ) : null}
      {state.status === "ready" && state.data.items.length ? (
        <ul className="adm-plain-list">
          {state.data.items.map((discount) => {
            const applied = discount.status === "applied";
            return (
              <li key={discount.id}>
                <span>
                  {discount.percent}% за {monthTitle(discount.month)}
                </span>
                <Badge tone={applied ? "accent" : "neutral"}>{discount.status_title}</Badge>
                <button
                  className="btn"
                  type="button"
                  disabled={busy}
                  onClick={() =>
                    void run(async () => {
                      await adminSend(
                        "POST",
                        `/discounts/${discount.id}/${applied ? "unapply" : "apply"}`,
                      );
                      reload();
                    })
                  }
                >
                  {applied ? "Вернуть" : "Отметить применённой"}
                </button>
              </li>
            );
          })}
        </ul>
      ) : null}
      <Notice message={message} />
    </section>
  );
}

function Access({ client }: { client: ClientDetail }) {
  const [open, setOpen] = useState(false);
  const [revoked, setRevoked] = useState(false);

  return (
    <section className="adm-card">
      <h3 className="adm-subtitle">Вход в личный кабинет</h3>
      <Facts
        items={[
          ["Почта подтверждена", client.email_confirmed ? "да" : "нет"],
          ["Пароль", client.password_set ? "задан" : "не задан, входит по ссылке из письма"],
          ["Telegram", client.telegram_connected ? "подключён" : "не подключён"],
        ]}
      />
      <Notice
        message={
          revoked ? { text: "Доступ закрыт, клиент вышел на всех устройствах.", ok: true } : null
        }
      />
      <button className="btn" type="button" onClick={() => setOpen(true)}>
        Закрыть доступ
      </button>
      {open ? (
        <ConfirmDialog
          title="Закрыть доступ клиенту?"
          confirmLabel="Закрыть доступ"
          busyLabel="Закрываем…"
          danger
          onClose={() => setOpen(false)}
          onConfirm={async () => {
            await adminSend("POST", `/clients/${client.id}/revoke-access`);
            setOpen(false);
            setRevoked(true);
          }}
        >
          <p>
            Клиент выйдет из личного кабинета на всех устройствах, старые ссылки перестанут
            работать. Войти снова он сможет по паролю или новой ссылке.
          </p>
        </ConfirmDialog>
      ) : null}
    </section>
  );
}

/** Лишние пробелы на экране не видны, требовать их от человека нельзя. */
function sameName(name: string): string {
  return name.trim().replace(/\s+/g, " ");
}

function Archive({
  client,
  onClient,
}: {
  client: ClientDetail;
  onClient: (client: ClientDetail) => void;
}) {
  const [dialog, setDialog] = useState<"archive" | "delete" | null>(null);
  const [typed, setTyped] = useState("");

  if (!client.archived_at) {
    return (
      <section className="adm-card">
        <h3 className="adm-subtitle">Архив</h3>
        <p className="adm-hint">
          Клиент пропадёт из списка «В работе». Анкеты, файлы и история останутся, вернуть клиента
          можно в любой момент. Рекламный кабинет отключится.
        </p>
        <button className="btn" type="button" onClick={() => setDialog("archive")}>
          Убрать в архив
        </button>
        {dialog === "archive" ? (
          <ConfirmDialog
            title="Убрать клиента в архив?"
            confirmLabel="Убрать в архив"
            busyLabel="Убираем…"
            onClose={() => setDialog(null)}
            onConfirm={async () => {
              onClient(await adminSend<ClientDetail>("POST", `/clients/${client.id}/archive`));
              setDialog(null);
            }}
          >
            <p>
              <strong>{client.display_name}</strong> пропадёт из списка «В работе». Контакты,
              анкеты, файлы и история сохранятся.
            </p>
            <p>
              Рекламный кабинет отключится, ключи сотрём: если вернёте клиента, подключать придётся
              заново. Клиент выйдет из личного кабинета и не сможет войти, пока он в архиве.
            </p>
          </ConfirmDialog>
        ) : null}
      </section>
    );
  }

  return (
    <section className="adm-card">
      <h3 className="adm-subtitle">Удалить клиента</h3>
      <p className="adm-hint">
        Удалятся контакты, анкеты, файлы и история. Отменить нельзя. В резервных копиях данные
        хранятся ещё до 14 дней.
      </p>
      <button className="btn btn--danger" type="button" onClick={() => setDialog("delete")}>
        Удалить навсегда
      </button>
      {dialog === "delete" ? (
        <ConfirmDialog
          title="Удалить клиента навсегда?"
          confirmLabel="Удалить навсегда"
          busyLabel="Удаляем…"
          danger
          disabled={sameName(typed) !== sameName(client.display_name)}
          onClose={() => {
            setDialog(null);
            setTyped("");
          }}
          onConfirm={async () => {
            await adminSend("DELETE", `/clients/${client.id}`, { confirm_name: typed.trim() });
            location.hash = routeHash.clients({ status: "archived" });
          }}
        >
          <p>
            Вернуть данные будет нельзя. Чтобы подтвердить, введите имя клиента:{" "}
            <strong>{client.display_name}</strong>
          </p>
          <FormControl
            field={{ key: "confirm", label: "Имя клиента", maxLength: 1000 }}
            value={typed}
            onChange={setTyped}
          />
        </ConfirmDialog>
      ) : null}
    </section>
  );
}
