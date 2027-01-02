"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { FilePicker } from "@/components/client/FilePicker";
import { LoadError, Skeleton } from "@/components/client/LoadState";
import { UploadList } from "@/components/client/UploadList";
import {
  apiFetch,
  fetchFileUrl,
  uploadFile,
  withToken,
  type ClientMaterial,
  type ClientMaterials,
  type UploadOptions,
} from "@/lib/api";
import { humanDate } from "@/lib/humanDate";
import { formatBytes, materialRefusal } from "@/lib/materialFiles";
import { useLoad } from "@/lib/useLoad";
import type { Uploads } from "@/lib/useUploads";

/**
 * Плитка файла. С обычным входом файл открывается по адресу ядра. У вошедшего по ссылке
 * из письма адрес выдал бы пропуск, поэтому файл скачивает страница: фото, когда до него
 * долистали, видео по нажатию.
 */
function FileView({ material, token }: { material: ClientMaterial; token: string | null }) {
  const path = `/cabinet/materials/${material.id}/file`;
  const photo = material.media_type === "photo";
  const boxRef = useRef<HTMLButtonElement>(null);
  const [fileUrl, setFileUrl] = useState<string | null>(null);
  const [state, setState] = useState<"idle" | "busy" | "failed">("idle");

  useEffect(() => {
    if (!fileUrl) return;
    return () => URL.revokeObjectURL(fileUrl);
  }, [fileUrl]);

  const download = useCallback(async () => {
    setState("busy");
    try {
      setFileUrl(await fetchFileUrl(withToken(path, token)));
      setState("idle");
    } catch {
      setState("failed");
    }
  }, [path, token]);

  useEffect(() => {
    const box = boxRef.current;
    if (!box || !photo) return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (!entries.some((entry) => entry.isIntersecting)) return;
        observer.disconnect();
        void download();
      },
      { rootMargin: "200px" },
    );
    observer.observe(box);
    return () => observer.disconnect();
  }, [photo, download]);

  const href = token ? fileUrl : `/api/v1${path}`;
  if (!href) {
    return (
      <button
        className="cab-files__view"
        type="button"
        ref={boxRef}
        disabled={state === "busy"}
        onClick={() => void download()}
      >
        <span aria-hidden="true">
          {state === "busy"
            ? "Загружаем…"
            : state === "failed"
              ? "Повторить"
              : photo
                ? "Фото"
                : "Видео"}
        </span>
        <span className="visually-hidden">Загрузить {material.name}</span>
      </button>
    );
  }
  // Плеер для файла из памяти страницы запрещён CSP, поэтому такое видео скачиваем.
  const save = token !== null && !photo;
  return (
    <a
      className="cab-files__view"
      href={href}
      target="_blank"
      rel="noopener"
      download={save ? material.name : undefined}
    >
      {photo ? (
        // Файл закрыт сессией клиента, оптимизатор картинок Next его не получит.
        // eslint-disable-next-line @next/next/no-img-element
        <img src={href} alt="" loading="lazy" />
      ) : (
        <span aria-hidden="true">{save ? "Скачать видео" : "Видео"}</span>
      )}
      <span className="visually-hidden">
        {save ? "Скачать" : "Открыть"} {material.name}
      </span>
    </a>
  );
}

/**
 * Раздел «Материалы». Очередь загрузки живёт в странице: переход в другой раздел не
 * обрывает отправку и не теряет её ход.
 */
export function MaterialsSection({ token, uploads }: { token: string | null; uploads: Uploads }) {
  const { data, error, reload } = useLoad(
    useCallback(() => apiFetch<ClientMaterials>(withToken("/cabinet/materials", token)), [token]),
  );
  const [confirmId, setConfirmId] = useState<number | null>(null);
  const [deletingId, setDeletingId] = useState<number | null>(null);
  const [notice, setNotice] = useState<{ ok: boolean; text: string } | null>(null);

  // Кнопка «Удалить» исчезает вместе с файлом: фокус переходит на сообщение об итоге.
  const noticeRef = useRef<HTMLDivElement>(null);
  useEffect(() => noticeRef.current?.focus(), [notice]);

  const send = useCallback(
    (file: File, options: UploadOptions) =>
      uploadFile<ClientMaterial>(
        withToken(`/cabinet/materials?name=${encodeURIComponent(file.name)}`, token),
        file,
        options,
      ),
    [token],
  );

  // Загруженный файл переезжает из очереди в общий список.
  const { clearDone } = uploads;
  const done = uploads.items.filter((item) => item.status === "done").length;
  useEffect(() => {
    if (done === 0) return;
    clearDone();
    reload();
  }, [done, clearDone, reload]);

  async function pick(files: File[]) {
    setNotice(null);
    await uploads.add(files);
    await uploads.start(send);
  }

  async function remove(material: ClientMaterial) {
    setDeletingId(material.id);
    setNotice(null);
    try {
      await apiFetch(withToken(`/cabinet/materials/${material.id}`, token), { method: "DELETE" });
      setNotice({ ok: true, text: `Файл «${material.name}» удалён.` });
    } catch (failure) {
      setNotice({ ok: false, text: materialRefusal(failure).text });
    }
    setDeletingId(null);
    setConfirmId(null);
    reload();
  }

  return (
    <section className="cab-card" aria-labelledby="files-title" data-tour="client-materials">
      <h2 id="files-title">Фото и видео для рекламы</h2>
      <p className="cab-card__sub">
        Загрузите то, что хотите показать в рекламе. Подойдут и обычные снимки с телефона,
        специалист выберет лучшее.
      </p>

      <div data-tour="client-materials-upload">
        <FilePicker id="cab-files" label="Выбрать файлы" onPick={(files) => void pick(files)} />
      </div>
      <UploadList
        items={uploads.items}
        onRemove={uploads.remove}
        onRetry={(id) => uploads.retry(id, send)}
      />

      {notice ? (
        <div
          className={notice.ok ? "result ok show" : "result err show"}
          role={notice.ok ? "status" : "alert"}
          ref={noticeRef}
          tabIndex={-1}
        >
          {notice.text}
        </div>
      ) : null}

      {error ? <LoadError error={error} onRetry={reload} /> : null}
      {!data && !error ? <Skeleton lines={4} /> : null}
      {data ? (
        <>
          {data.used_bytes > 0 ? (
            <p className="cab-quota">
              Занято {formatBytes(data.used_bytes)} из {formatBytes(data.limit_bytes)}
            </p>
          ) : null}
          {data.items.length === 0 ? (
            <p className="cab-card__sub">Файлов пока нет. Загрузите первый, он появится здесь.</p>
          ) : (
            <ul className="cab-files">
              {data.items.map((material) => {
                return (
                  <li key={material.id}>
                    <FileView material={material} token={token} />
                    <div className="cab-files__text">
                      <strong>{material.name}</strong>
                      <span className="muted">
                        {formatBytes(material.size_bytes)}, {humanDate(material.created_at)}
                      </span>
                      {material.used ? (
                        <span className="muted">Уже в рекламе, удалить нельзя</span>
                      ) : confirmId === material.id ? (
                        <span className="cab-actions">
                          <button
                            className="btn btn--danger"
                            type="button"
                            autoFocus
                            disabled={deletingId !== null}
                            onClick={() => void remove(material)}
                          >
                            {deletingId === material.id ? "Удаляем…" : "Удалить насовсем"}
                          </button>
                          <button className="btn" type="button" onClick={() => setConfirmId(null)}>
                            Оставить
                          </button>
                        </span>
                      ) : (
                        <button
                          className="cab-link"
                          type="button"
                          onClick={() => setConfirmId(material.id)}
                        >
                          Удалить<span className="visually-hidden"> {material.name}</span>
                        </button>
                      )}
                    </div>
                  </li>
                );
              })}
            </ul>
          )}
        </>
      ) : null}
    </section>
  );
}
