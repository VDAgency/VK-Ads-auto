"use client";

import { useState, type FormEvent } from "react";

import { useAction } from "@/lib/adminAction";
import { adminSend, type BriefCard } from "@/lib/adminApi";
import { fieldControl, type FormField } from "@/lib/adminForms";

import { FormControl } from "../ui/FormControl";
import { Notice } from "../ui/Notice";

/**
 * Ответы анкеты: видны всегда, правятся обычными полями в любой момент, в том числе после
 * запуска. Номер у ответа остаётся: по нему правят анкету в боте.
 */
export function BriefAnswers({
  card,
  onSaved,
}: {
  card: BriefCard;
  onSaved: (card: BriefCard) => void;
}) {
  const [edits, setEdits] = useState<Record<number, string> | null>(null);
  const { busy, message, setMessage, run } = useAction();

  function control(n: number, label: string): FormField {
    const known = fieldControl(card.variant, n);
    return { ...(known ?? { key: String(n), maxLength: 1000 }), label };
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    const changed = Object.fromEntries(
      card.fields
        .filter(({ n, value }) => edits?.[n] !== undefined && edits[n].trim() !== value)
        .map(({ n }) => [n, edits?.[n].trim()]),
    );
    if (!Object.keys(changed).length) {
      setEdits(null);
      return;
    }
    const cleared = card.fields.find(
      ({ n, label }) => changed[n] === "" && control(n, label).required,
    );
    if (cleared) {
      setMessage({ text: `Поле «${cleared.label}» обязательное, его нельзя очистить.`, ok: false });
      return;
    }
    void run(async () => {
      const saved = await adminSend<BriefCard>("PATCH", `/briefs/${card.brief_id}`, {
        edits: changed,
      });
      onSaved(saved);
      setEdits(null);
      return card.campaign_status
        ? "Изменения сохранены. Уже созданная кампания от них не меняется."
        : "Изменения сохранены.";
    });
  }

  if (edits) {
    return (
      <form noValidate onSubmit={submit}>
        {card.campaign_status ? (
          <p className="note">
            По этой анкете уже есть кампания. Правки сохранятся в анкете, но саму кампанию не
            изменят: для новых условий создайте ещё одну.
          </p>
        ) : null}
        <div className="adm-form-grid">
          {card.fields.map(({ n, label, value }) => (
            <FormControl
              key={n}
              field={control(n, label)}
              value={edits[n] ?? value}
              onChange={(next) => setEdits((current) => ({ ...current, [n]: next }))}
            />
          ))}
        </div>
        <Notice message={message} />
        <div className="adm-actions adm-actions--sticky">
          <button className="btn btn--primary" type="submit" disabled={busy}>
            {busy ? "Сохраняем…" : "Сохранить"}
          </button>
          <button
            className="btn"
            type="button"
            disabled={busy}
            onClick={() => {
              setEdits(null);
              setMessage(null);
            }}
          >
            Отмена
          </button>
        </div>
      </form>
    );
  }

  return (
    <div>
      <div className="adm-actions">
        <button className="btn" type="button" onClick={() => setEdits({})} data-tour="brief-edit">
          Изменить ответы
        </button>
      </div>
      <Notice message={message} />
      <dl className="adm-fields" data-tour="brief-answers">
        {card.fields.map((field) => (
          <div className="adm-field" key={field.n}>
            <dt className="adm-field__label">
              <span className="adm-field__n">{field.n}</span> {field.label}
            </dt>
            <dd className={field.value ? "adm-field__value" : "adm-field__value is-empty"}>
              {field.value || "не заполнено"}
            </dd>
          </div>
        ))}
      </dl>
    </div>
  );
}
