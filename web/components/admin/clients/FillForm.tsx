"use client";

import { useState, type FormEvent } from "react";

import { useAction } from "@/lib/adminAction";
import { adminSend, errorField, type ClientDetail } from "@/lib/adminApi";
import { FORM_FIELDS, type FormVariant } from "@/lib/adminForms";

import { FormControl } from "../ui/FormControl";
import { Notice } from "../ui/Notice";
import { Segmented } from "../ui/Segmented";

/** Анкета со слов клиента: те же вопросы, заполняет специалист. */
export function FillForm({
  client,
  onDone,
  onCancel,
}: {
  client: ClientDetail;
  onDone: () => void;
  onCancel: () => void;
}) {
  const [variant, setVariant] = useState<FormVariant>("individual");
  const [answers, setAnswers] = useState<Record<string, string>>({
    full_name: client.full_name ?? "",
    phone: client.phone ?? "",
    telegram: client.telegram ?? "",
    email: client.email ?? "",
    tax_id: client.tax_id ?? "",
  });
  const [problems, setProblems] = useState<Record<string, string>>({});
  const { busy, message, setMessage, run } = useAction();
  const fields = FORM_FIELDS[variant];

  function showProblems(found: Record<string, string>) {
    setProblems(found);
    const names = fields.filter((field) => found[field.key]).map((field) => `«${field.label}»`);
    setMessage({ text: `Проверьте поля: ${names.join(", ")}.`, ok: false });
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    const empty = fields.filter((field) => field.required && !answers[field.key]?.trim());
    if (empty.length) {
      showProblems(Object.fromEntries(empty.map((field) => [field.key, "Заполните это поле"])));
      return;
    }
    setProblems({});
    const payload = Object.fromEntries(
      fields
        .map((field) => [field.key, answers[field.key]?.trim() ?? ""])
        .filter(([, value]) => value),
    );
    void run(async () => {
      try {
        await adminSend("POST", `/clients/${client.id}/briefs`, { variant, payload });
      } catch (error) {
        const missing = errorField(error, "missing");
        const tooLong = errorField(error, "too_long");
        const found = {
          ...Object.fromEntries(asKeys(missing).map((key) => [key, "Заполните это поле"])),
          ...Object.fromEntries(asKeys(tooLong).map((key) => [key, "Слишком длинный ответ"])),
        };
        if (!Object.keys(found).length) throw error;
        showProblems(found);
        return;
      }
      onDone();
    });
  }

  return (
    <form noValidate onSubmit={submit}>
      <h3 className="adm-subtitle">Анкета со слов клиента</h3>
      <div className="form-field">
        <Segmented
          ariaLabel="Кто клиент"
          value={variant}
          onChange={(next) => {
            setVariant(next);
            setProblems({});
          }}
          options={[
            { value: "individual", label: "Физлицо" },
            { value: "community", label: "Бизнес" },
          ]}
        />
      </div>
      <div className="adm-form-grid">
        {fields.map((field) => (
          <FormControl
            key={`${variant}-${field.key}`}
            field={field}
            value={answers[field.key] ?? ""}
            onChange={(value) => setAnswers((current) => ({ ...current, [field.key]: value }))}
            error={problems[field.key]}
            optionalMark
          />
        ))}
      </div>
      <Notice message={message} />
      <div className="adm-actions adm-actions--sticky">
        <button className="btn btn--primary" type="submit" disabled={busy}>
          {busy ? "Сохраняем…" : "Сохранить анкету"}
        </button>
        <button className="btn" type="button" disabled={busy} onClick={onCancel}>
          Отмена
        </button>
      </div>
    </form>
  );
}

function asKeys(value: unknown): string[] {
  return Array.isArray(value) ? value.map(String) : [];
}
