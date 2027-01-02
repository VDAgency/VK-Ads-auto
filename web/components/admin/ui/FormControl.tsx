"use client";

import { useId } from "react";

import type { FormField } from "@/lib/adminForms";

/**
 * Поле анкеты или карточки: подпись, подсказка, ошибка. Вид берётся из описания поля.
 *
 * Значение, которого нет среди вариантов (его мог вписать бот), остаётся в списке: иначе
 * первое же сохранение молча заменило бы ответ клиента.
 */
export function FormControl({
  field,
  value,
  onChange,
  error,
  optionalMark = false,
}: {
  field: FormField;
  value: string;
  onChange: (value: string) => void;
  error?: string;
  optionalMark?: boolean;
}) {
  const id = useId();
  const described = [field.hint ? `${id}-hint` : "", error ? `${id}-error` : ""]
    .filter(Boolean)
    .join(" ");
  const common = {
    id,
    value,
    "aria-invalid": error ? true : undefined,
    "aria-describedby": described || undefined,
  };
  const options = field.options;
  const known = options?.some((option) => option.value === value);

  return (
    <div className={error ? "form-field has-error" : "form-field"}>
      <label htmlFor={id}>
        {field.label}
        {optionalMark && !field.required ? (
          <span className="adm-optional"> необязательно</span>
        ) : null}
      </label>
      {options ? (
        <select {...common} onChange={(event) => onChange(event.target.value)}>
          <option value="">Не выбрано</option>
          {value && !known ? <option value={value}>{value}</option> : null}
          {options.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </select>
      ) : field.type === "textarea" ? (
        <textarea
          {...common}
          rows={3}
          maxLength={field.maxLength}
          onChange={(event) => onChange(event.target.value)}
        />
      ) : (
        <input
          {...common}
          type={field.type === "number" ? "text" : (field.type ?? "text")}
          inputMode={field.type === "number" ? "numeric" : undefined}
          maxLength={field.maxLength}
          autoComplete="off"
          onChange={(event) => onChange(event.target.value)}
        />
      )}
      {field.hint ? (
        <p className="adm-hint" id={`${id}-hint`}>
          {field.hint}
        </p>
      ) : null}
      {error ? (
        <p className="adm-field-error" id={`${id}-error`}>
          {error}
        </p>
      ) : null}
    </div>
  );
}
