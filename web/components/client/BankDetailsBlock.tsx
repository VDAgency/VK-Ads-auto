"use client";

import { useCallback, useState, type FormEvent } from "react";

import { LoadError, Skeleton } from "@/components/client/LoadState";
import {
  bankDetailsFieldErrors,
  getBankDetails,
  saveBankDetails,
  type BankDetailsOut,
} from "@/lib/api";
import { useLoad } from "@/lib/useLoad";

/** Человеческий текст кода ошибки поля реквизитов (`services/bank_details.py`, spec §E). */
const BANK_DETAILS_ERROR_RU: Record<string, string> = {
  required: "Заполните это поле.",
  too_long: "Слишком длинно, не больше 255 символов.",
  bik_format: "В БИК 9 цифр.",
  account_format: "В расчётном счёте 20 цифр.",
  account_checksum: "Счёт не подходит к БИК, проверьте цифры.",
  corr_format: "В корр. счёте 20 цифр, он начинается с 30101.",
  corr_checksum: "Корр. счёт не подходит к БИК, проверьте цифры.",
};

const EMPTY_BANK_DETAILS: BankDetailsOut = {
  payer_name: "",
  bank_name: "",
  bik: "",
  settlement_account: "",
  correspondent_account: "",
};

const BANK_DETAILS_FIELDS: {
  key: keyof BankDetailsOut;
  label: string;
  numeric?: boolean;
  maxLength?: number;
}[] = [
  { key: "payer_name", label: "Наименование плательщика" },
  { key: "bank_name", label: "Банк" },
  { key: "bik", label: "БИК", numeric: true, maxLength: 9 },
  { key: "settlement_account", label: "Расчётный счёт", numeric: true, maxLength: 20 },
  { key: "correspondent_account", label: "Корр. счёт", numeric: true, maxLength: 20 },
];

/**
 * Реквизиты для документов (spec 2026-09-19 §E). `token` нужен, когда клиент вошёл по
 * ссылке из письма: cookie в этом случае нет.
 */
export function BankDetailsBlock({ token }: { token: string | null }) {
  const view = useLoad(useCallback(() => getBankDetails(token), [token]));
  // Правки поверх загруженного: пока человек ничего не менял, показываем данные ядра.
  const [draft, setDraft] = useState<BankDetailsOut | null>(null);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [saveError, setSaveError] = useState("");

  const form = draft ?? view.data?.bank_details ?? EMPTY_BANK_DETAILS;
  const hint = draft || view.data?.bank_details ? null : view.data?.brief_hint;

  function updateField(field: keyof BankDetailsOut, value: string) {
    setDraft({ ...form, [field]: value });
    setSaved(false);
    setFieldErrors((prev) => {
      const next = { ...prev };
      delete next[field];
      return next;
    });
  }

  async function handleSave(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSaveError("");
    setFieldErrors({});
    setSaving(true);
    try {
      const result = await saveBankDetails(form, token);
      setDraft(result.bank_details);
      setSaved(true);
    } catch (err) {
      const errors = bankDetailsFieldErrors(err);
      if (errors) {
        setFieldErrors(errors);
        const first = BANK_DETAILS_FIELDS.find((field) => errors[field.key]);
        if (first) document.getElementById(`bank-${first.key}`)?.focus();
      } else {
        setSaveError("Не удалось сохранить реквизиты. Введённое осталось, попробуйте ещё раз.");
      }
    }
    setSaving(false);
  }

  return (
    <section className="cab-card" aria-labelledby="bank-title" data-tour="client-bank-details">
      <h2 id="bank-title">Реквизиты для документов</h2>
      <p className="cab-card__sub">Нужны для счетов и актов. Деньги по ним сами не списываются.</p>

      {view.error ? <LoadError error={view.error} onRetry={view.reload} /> : null}
      {!view.data && !view.error ? <Skeleton lines={5} /> : null}

      {view.data ? (
        <form noValidate onSubmit={(event) => void handleSave(event)}>
          {hint ? <p className="cab-bank-hint">В анкете вы указали: {hint}</p> : null}

          {BANK_DETAILS_FIELDS.map((field) => {
            const code = fieldErrors[field.key];
            return (
              <div className="form-field" key={field.key}>
                <label htmlFor={`bank-${field.key}`}>{field.label}</label>
                <input
                  id={`bank-${field.key}`}
                  name={field.key}
                  type="text"
                  inputMode={field.numeric ? "numeric" : undefined}
                  maxLength={field.maxLength}
                  value={form[field.key]}
                  aria-invalid={code ? true : undefined}
                  aria-describedby={code ? `bank-${field.key}-error` : undefined}
                  onChange={(event) => updateField(field.key, event.target.value)}
                />
                {code ? (
                  <p className="cab-field-error" id={`bank-${field.key}-error`}>
                    {BANK_DETAILS_ERROR_RU[code] ?? "Проверьте значение."}
                  </p>
                ) : null}
              </div>
            );
          })}

          <button className="btn btn--primary" type="submit" disabled={saving}>
            {saving ? "Сохраняем…" : "Сохранить"}
          </button>

          {saved ? (
            <p className="cab-bank-success" role="status">
              Реквизиты сохранены.
            </p>
          ) : null}
          {Object.keys(fieldErrors).length > 0 ? (
            <div className="result err show" role="alert">
              Реквизиты не сохранены. Исправьте отмеченные поля.
            </div>
          ) : null}
          {saveError ? (
            <div className="result err show" role="alert">
              {saveError}
            </div>
          ) : null}
        </form>
      ) : null}
    </section>
  );
}
