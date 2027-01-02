"use client";

import { MATERIAL_ACCEPT, MATERIAL_RULES } from "@/lib/materialFiles";

/** Выбор файлов: настоящий input под подписью-кнопкой, поэтому работает и с клавиатуры. */
export function FilePicker({
  id,
  label,
  disabled,
  onPick,
}: {
  id: string;
  label: string;
  disabled?: boolean;
  onPick: (files: File[]) => void;
}) {
  return (
    <div className="up-picker">
      <input
        className="up-picker__input"
        id={id}
        type="file"
        multiple
        accept={MATERIAL_ACCEPT}
        disabled={disabled}
        aria-describedby={`${id}-rules`}
        onChange={(event) => {
          const files = Array.from(event.target.files ?? []);
          // Иначе тот же файл нельзя выбрать второй раз: браузер не сообщит о выборе.
          event.target.value = "";
          if (files.length > 0) onPick(files);
        }}
      />
      <label className="btn" htmlFor={id}>
        {label}
      </label>
      <p className="up-picker__rules" id={`${id}-rules`}>
        {MATERIAL_RULES}
      </p>
    </div>
  );
}
