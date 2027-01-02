"use client";

import { useState } from "react";

import { VARIANT_RU, type BriefCard, type ClientBrief, type ClientDetail } from "@/lib/adminApi";
import { routeHash } from "@/lib/adminRoute";
import { humanDate } from "@/lib/humanDate";
import { useAdminResource } from "@/lib/useAdminResource";

import { ErrorState } from "../ui/ErrorState";
import { SkeletonRows } from "../ui/Skeleton";
import { StatusBadge } from "../ui/Badge";
import { BriefAnswers } from "./BriefAnswers";
import { FillForm } from "./FillForm";
import { SendForm } from "./SendForm";

export function BriefTab({ client, onChanged }: { client: ClientDetail; onChanged: () => void }) {
  const briefs = [...client.briefs].sort((a, b) => b.id - a.id);
  const [picked, setPicked] = useState<number | null>(null);
  const [mode, setMode] = useState<"view" | "send" | "fill">("view");
  const current = briefs.find((brief) => brief.id === picked) ?? briefs[0];
  const archived = client.archived_at != null;

  if (mode === "fill") {
    return (
      <div className="adm-card">
        <FillForm
          client={client}
          onDone={() => {
            setMode("view");
            setPicked(null);
            onChanged();
          }}
          onCancel={() => setMode("view")}
        />
      </div>
    );
  }

  const sendForm = (
    <SendForm
      client={{
        id: client.id,
        contacts: [client.telegram, client.email, client.phone].filter((item): item is string =>
          Boolean(item),
        ),
      }}
      onSent={onChanged}
    />
  );

  if (!current) {
    return archived ? (
      <p className="note">Анкеты нет. Чтобы отправить её, верните клиента из архива.</p>
    ) : (
      <>
        {sendForm}
        <p>
          Клиент рассказал всё на словах?{" "}
          <button className="adm-link" type="button" onClick={() => setMode("fill")}>
            Заполнить анкету за него
          </button>
        </p>
      </>
    );
  }

  return (
    <>
      <div className="adm-card">
        {briefs.length > 1 ? (
          <div className="form-field adm-narrow">
            <label htmlFor="brief-picker">Какую анкету показать</label>
            <select
              id="brief-picker"
              value={current.id}
              onChange={(event) => setPicked(Number(event.target.value))}
            >
              {briefs.map((brief) => (
                <option key={brief.id} value={brief.id}>
                  {briefTitle(brief)}
                </option>
              ))}
            </select>
          </div>
        ) : null}
        <BriefDetails key={current.id} brief={current} archived={archived} />
      </div>

      {archived ? null : (
        <>
          <div className="adm-actions">
            <button
              className="btn"
              type="button"
              aria-expanded={mode === "send"}
              onClick={() => setMode(mode === "send" ? "view" : "send")}
            >
              Отправить новую анкету
            </button>
            <button className="btn" type="button" onClick={() => setMode("fill")}>
              Заполнить новую за клиента
            </button>
          </div>
          {mode === "send" ? sendForm : null}
        </>
      )}
    </>
  );
}

function briefTitle(brief: ClientBrief): string {
  return `№${brief.id}, ${VARIANT_RU[brief.variant] ?? "анкета"}, ${humanDate(brief.created_at)}`;
}

function BriefDetails({ brief, archived }: { brief: ClientBrief; archived: boolean }) {
  const [state, reload, setCard] = useAdminResource<BriefCard>(`/briefs/${brief.id}`);

  if (state.status === "loading") return <SkeletonRows count={6} />;
  if (state.status === "error") return <ErrorState error={state.error} onRetry={reload} />;
  const card = state.data;

  return (
    <>
      <div className="adm-card__head">
        <h3 className="adm-subtitle">
          Анкета №{brief.id}
          <span className="adm-card__note">
            {VARIANT_RU[brief.variant]} · {humanDate(brief.created_at)}
          </span>
        </h3>
        <StatusBadge status={card.campaign_status ?? card.status} />
        {!card.campaign_status && !archived ? (
          <a
            className="btn btn--primary adm-push"
            href={routeHash.launch(brief.id)}
            data-tour="client-create-campaign"
          >
            Создать кампанию
          </a>
        ) : null}
      </div>
      {card.surface_title ? (
        <p className="adm-card__note">Реклама поведёт сюда: {card.surface_title}</p>
      ) : null}
      <BriefAnswers card={card} onSaved={setCard} />
    </>
  );
}
