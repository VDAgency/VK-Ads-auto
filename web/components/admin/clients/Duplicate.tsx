"use client";

import { useState } from "react";

import { adminSend, contactLine, type ClientDetail } from "@/lib/adminApi";
import { plural } from "@/lib/adminFormat";
import { routeHash } from "@/lib/adminRoute";
import { useAdminResource } from "@/lib/useAdminResource";

import { ConfirmDialog } from "../ui/ConfirmDialog";
import { ErrorState } from "../ui/ErrorState";
import { Facts } from "../ui/Facts";
import { SkeletonRows } from "../ui/Skeleton";

/** Возможный дубль: сравнить, объединить или сказать, что это разные люди. */
export function Duplicate({
  client,
  onClient,
}: {
  client: ClientDetail;
  onClient: (client: ClientDetail) => void;
}) {
  const [dialog, setDialog] = useState<"merge" | "different" | null>(null);
  const other = client.possible_duplicate_of;
  if (!other) return null;

  return (
    <section className="adm-warn adm-duplicate" data-tour="duplicate">
      <p>
        <strong>Похоже, этот клиент уже есть:</strong>{" "}
        <a href={routeHash.client(other.id)}>{other.display_name}</a>
        {contactLine(other) ? ` (${contactLine(other)})` : ""}. Это один и тот же человек?
      </p>
      <div className="adm-actions">
        <button className="btn" type="button" onClick={() => setDialog("merge")}>
          Да, объединить
        </button>
        <button className="btn btn--ghost" type="button" onClick={() => setDialog("different")}>
          Нет, не дубль
        </button>
      </div>

      {dialog === "merge" ? (
        <MergeDialog client={client} otherId={other.id} onClose={() => setDialog(null)} />
      ) : null}
      {dialog === "different" ? (
        <ConfirmDialog
          title="Это разные клиенты?"
          confirmLabel="Да, разные"
          busyLabel="Сохраняем…"
          onClose={() => setDialog(null)}
          onConfirm={async () => {
            onClient(await adminSend<ClientDetail>("POST", `/clients/${client.id}/not-duplicate`));
          }}
        >
          <p>
            <strong>{client.display_name}</strong> и <strong>{other.display_name}</strong> останутся
            отдельными карточками, больше не будем об этом спрашивать.
          </p>
        </ConfirmDialog>
      ) : null}
    </section>
  );
}

function MergeDialog({
  client,
  otherId,
  onClose,
}: {
  client: ClientDetail;
  otherId: number;
  onClose: () => void;
}) {
  const [other, reload] = useAdminResource<ClientDetail>(`/clients/${otherId}`);
  // Прежняя карточка обычно полнее: в ней пароль, история и уже подключённый кабинет.
  const [mainId, setMainId] = useState(otherId);
  const [emailFrom, setEmailFrom] = useState<"main" | "duplicate">("main");

  if (other.status !== "ready") {
    return (
      <ConfirmDialog
        title="Объединить клиентов"
        confirmLabel="Объединить"
        busyLabel="Объединяем…"
        disabled
        onClose={onClose}
        onConfirm={async () => undefined}
      >
        {other.status === "error" ? (
          <ErrorState error={other.error} onRetry={reload} />
        ) : (
          <SkeletonRows count={2} />
        )}
      </ConfirmDialog>
    );
  }

  const [main, duplicate] = mainId === client.id ? [client, other.data] : [other.data, client];
  // Почта — это вход в личный кабинет: чужую ядро само не перенесёт, решает специалист.
  const emailChoice = Boolean(duplicate.email && main.email !== duplicate.email);
  const email = emailChoice && emailFrom === "duplicate" ? duplicate.email : main.email;
  const pick = (key: "full_name" | "phone" | "telegram" | "tax_id") =>
    main[key] || duplicate[key] || "не указано";

  return (
    <ConfirmDialog
      title="Объединить клиентов"
      confirmLabel="Объединить"
      busyLabel="Объединяем…"
      onClose={onClose}
      onConfirm={async () => {
        await adminSend("POST", `/clients/${main.id}/merge`, {
          duplicate_id: duplicate.id,
          take_email: emailChoice && emailFrom === "duplicate",
        });
        onClose();
        // Карточка могла быть открыта и раньше: адрес тот же, перечитать нужно самим.
        if (main.id === client.id) location.reload();
        else location.assign(routeHash.client(main.id));
      }}
    >
      <fieldset className="form-field">
        <legend>Какую карточку оставить</legend>
        {[other.data, client].map((item) => (
          <label key={item.id} className="adm-choice">
            <input
              type="radio"
              name="merge-main"
              checked={mainId === item.id}
              onChange={() => setMainId(item.id)}
            />
            <span>
              {item.display_name}
              <span className="adm-card__note">
                {contactLine(item)} · {plural(item.briefs.length, "анкета", "анкеты", "анкет")}
              </span>
            </span>
          </label>
        ))}
      </fieldset>
      {emailChoice ? (
        <fieldset className="form-field">
          <legend>Какую почту оставить для входа</legend>
          {(["main", "duplicate"] as const).map((source) => (
            <label key={source} className="adm-choice">
              <input
                type="radio"
                name="merge-email"
                checked={emailFrom === source}
                onChange={() => setEmailFrom(source)}
              />
              <span>
                {source === "main" ? (main.email ?? "Не указывать почту") : duplicate.email}
              </span>
            </label>
          ))}
        </fieldset>
      ) : null}

      <p className="adm-label">Что получится</p>
      <Facts
        items={[
          ["Имя", pick("full_name")],
          ["Почта", email || "не указано"],
          ["Телефон", pick("phone")],
          ["Telegram", pick("telegram")],
          ["ИНН", pick("tax_id")],
          ["Анкет", main.briefs.length + duplicate.briefs.length],
        ]}
      />
      <p className="adm-hint">
        Анкеты, файлы и кампании соберутся в одной карточке, вторая удалится. Отменить объединение
        нельзя. Пароль и вход через Telegram останутся как в той, которую вы оставляете.
      </p>
    </ConfirmDialog>
  );
}
