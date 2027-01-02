"use client";

import { useEffect, useId, useRef, useState } from "react";

import { adminUpload, errorText, type Material } from "@/lib/adminApi";
import { formatFileSize } from "@/lib/adminFormat";

const PHOTO_LIMIT = 10 * 1024 * 1024;
const VIDEO_LIMIT = 150 * 1024 * 1024;
const MIN_SIDE = 600;
const PHOTO_TYPES = ["image/jpeg", "image/png"];
const VIDEO_TYPES = ["video/mp4", "video/quicktime"];

type Upload = {
  key: string;
  name: string;
  size: number;
  percent: number;
  error: string | null;
};

async function photoSide(file: File): Promise<number | null> {
  try {
    const bitmap = await createImageBitmap(file);
    const side = Math.min(bitmap.width, bitmap.height);
    bitmap.close();
    return side;
  } catch {
    return null; // Не разобрали сами, решит ядро.
  }
}

/** Проверка до отправки: не гонять 150 МБ по сети ради отказа. Последнее слово за ядром. */
async function fileProblem(file: File): Promise<string | null> {
  const photo = PHOTO_TYPES.includes(file.type);
  if (!photo && !VIDEO_TYPES.includes(file.type)) {
    return "Такой файл не подойдёт: нужны фото JPG, PNG или видео MP4, MOV.";
  }
  if (!file.size) return "Файл пустой.";
  const limit = photo ? PHOTO_LIMIT : VIDEO_LIMIT;
  if (file.size > limit) {
    return `Весит ${formatFileSize(file.size)}, а можно до ${formatFileSize(limit)}.`;
  }
  const side = photo ? await photoSide(file) : null;
  if (side != null && side < MIN_SIDE) {
    return `Фото слишком маленькое: нужно не меньше ${MIN_SIDE}×${MIN_SIDE} точек.`;
  }
  return null;
}

/** Загрузка фото и видео клиента с ходом отправки. Файлы уходят по одному. */
export function MaterialUploader({
  clientId,
  briefId,
  multiple = true,
  onUploaded,
}: {
  clientId: number;
  briefId?: number;
  multiple?: boolean;
  onUploaded: (material: Material) => void;
}) {
  const inputRef = useRef<HTMLInputElement>(null);
  const hintId = useId();
  const [over, setOver] = useState(false);
  const [busy, setBusy] = useState(false);
  const [uploads, setUploads] = useState<Upload[]>([]);
  const abortRef = useRef<AbortController | null>(null);

  // Уход со страницы обрывает отправку: иначе она продолжилась бы невидимо.
  useEffect(() => () => abortRef.current?.abort(), []);

  function update(key: string, change: Partial<Upload>) {
    setUploads((current) =>
      current.map((item) => (item.key === key ? { ...item, ...change } : item)),
    );
  }

  async function send(files: File[]) {
    if (abortRef.current || !files.length) return;
    const controller = new AbortController();
    abortRef.current = controller;
    setBusy(true);
    const queue = (multiple ? files : files.slice(0, 1)).map((file, index) => ({
      file,
      key: `${Date.now()}-${index}`,
    }));
    setUploads(
      queue.map(({ file, key }) => ({
        key,
        name: file.name,
        size: file.size,
        percent: 0,
        error: null,
      })),
    );
    for (const { file, key } of queue) {
      if (controller.signal.aborted) break;
      const problem = await fileProblem(file);
      if (problem) {
        update(key, { error: problem });
        continue;
      }
      const params = new URLSearchParams({ name: file.name });
      if (briefId) params.set("brief_id", String(briefId));
      try {
        const material = await adminUpload<Material>(
          `/clients/${clientId}/materials?${params}`,
          file,
          (percent) => update(key, { percent }),
          controller.signal,
        );
        setUploads((current) => current.filter((item) => item.key !== key));
        onUploaded(material);
      } catch (error) {
        update(key, {
          error: controller.signal.aborted ? "Загрузка отменена." : errorText(error),
        });
      }
    }
    abortRef.current = null;
    setBusy(false);
  }

  return (
    <div data-tour="materials-upload">
      <div
        className={over ? "adm-drop adm-drop--over" : "adm-drop"}
        onDragOver={(event) => {
          event.preventDefault();
          setOver(true);
        }}
        onDragLeave={() => setOver(false)}
        onDrop={(event) => {
          event.preventDefault();
          setOver(false);
          void send(Array.from(event.dataTransfer.files));
        }}
      >
        <button
          className="btn"
          type="button"
          disabled={busy}
          aria-describedby={hintId}
          onClick={() => inputRef.current?.click()}
        >
          {multiple ? "Выбрать файлы" : "Выбрать файл"}
        </button>
        <p className="adm-drop__sub" id={hintId}>
          Или перетащите сюда. Фото JPG, PNG до 10 МБ, не меньше 600×600. Видео MP4, MOV до 150 МБ.
        </p>
        <input
          ref={inputRef}
          type="file"
          hidden
          multiple={multiple}
          accept={[...PHOTO_TYPES, ...VIDEO_TYPES].join(",")}
          onChange={(event) => {
            const files = Array.from(event.target.files ?? []);
            event.target.value = "";
            void send(files);
          }}
        />
      </div>

      {uploads.length ? (
        <ul className="adm-uploads">
          {uploads.map((item) => (
            <li key={item.key}>
              <span className="adm-uploads__name">{item.name}</span>
              {item.error ? (
                <span className="adm-field-error" role="alert">
                  {item.error}
                </span>
              ) : (
                <>
                  <progress max={100} value={item.percent} aria-label={`Загрузка: ${item.name}`} />
                  <span className="adm-mono">
                    {item.percent < 100 ? `${item.percent}%` : "Проверяем…"}
                  </span>
                </>
              )}
            </li>
          ))}
        </ul>
      ) : null}
      {busy ? (
        <button className="adm-link" type="button" onClick={() => abortRef.current?.abort()}>
          Отменить загрузку
        </button>
      ) : null}
    </div>
  );
}
