"use client";

import { useEffect, useRef } from "react";

import { UploadList } from "@/components/client/UploadList";
import type { UploadItem } from "@/lib/useUploads";

/** Чем закончилась отправка: анкета принята, приглашение уже использовано, кабинет закрыт. */
export type BriefOutcome =
  | { kind: "accepted"; cabinetUrl: string | null; filesAccepted: boolean; fromCabinet: boolean }
  | { kind: "already" }
  | { kind: "closed" };

/** Экран после отправки: что дальше, как войти и как идёт загрузка файлов. */
export function BriefFormDone({
  outcome,
  contactUrl,
  files,
  busy,
  onRemove,
  onRetry,
}: {
  outcome: BriefOutcome;
  contactUrl: string | null;
  files: UploadItem[];
  busy: boolean;
  onRemove: (id: number) => void;
  onRetry: (id: number) => void;
}) {
  const headingRef = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    headingRef.current?.focus();
    headingRef.current?.scrollIntoView({ block: "center" });
  }, []);

  const contact = contactUrl ? (
    <a className="btn" href={contactUrl} target="_blank" rel="noopener">
      Написать Анастасии
    </a>
  ) : null;

  if (outcome.kind === "already") {
    return (
      <section className="bf-done" aria-labelledby="done-title">
        <h2 id="done-title" ref={headingRef} tabIndex={-1}>
          Анкета уже получена
        </h2>
        <p>
          По этому приглашению анкету уже прислали, второй раз отправлять не нужно. Войдите в личный
          кабинет, там видно ход работы и можно заполнить ещё одну анкету.
        </p>
        <div className="bf-done__actions">
          <a className="btn btn--primary" href="/cabinet.html">
            Войти в личный кабинет
          </a>
          {contact}
        </div>
      </section>
    );
  }

  if (outcome.kind === "closed") {
    return (
      <section className="bf-done" aria-labelledby="done-title">
        <h2 id="done-title" ref={headingRef} tabIndex={-1}>
          Личный кабинет закрыт
        </h2>
        <p>Новую анкету отправить нельзя. Чтобы продолжить работу, напишите специалисту.</p>
        <div className="bf-done__actions">
          {contact ?? (
            <a className="btn" href="/kontakty.html">
              Контакты
            </a>
          )}
        </div>
      </section>
    );
  }

  const { cabinetUrl, filesAccepted, fromCabinet } = outcome;
  return (
    <section className="bf-done" aria-labelledby="done-title">
      <h2 id="done-title" ref={headingRef} tabIndex={-1}>
        Анкета получена
      </h2>

      {files.length > 0 && filesAccepted ? (
        <div aria-live="polite">
          <p>
            {busy
              ? "Загружаем ваши файлы. Не закрывайте страницу, пока загрузка не закончится."
              : files.every((item) => item.status === "done")
                ? "Все файлы загружены."
                : "Часть файлов не загрузилась. Повторите или добавьте их позже в личном кабинете."}
          </p>
          <UploadList items={files} onRemove={onRemove} onRetry={onRetry} />
        </div>
      ) : null}
      {!filesAccepted ? (
        <p>
          {files.length > 0
            ? "Выбранные файлы не отправились. Войдите в личный кабинет и добавьте их в разделе «Материалы»."
            : "Фото и видео можно добавить в личном кабинете, в разделе «Материалы»."}
        </p>
      ) : null}

      <h3>Что дальше</h3>
      <ol>
        {cabinetUrl || fromCabinet ? null : (
          <li>
            Ссылку для входа в личный кабинет присылаем письмом. Если письма нет в течение часа,
            проверьте папку «Спам» или напишите специалисту.
          </li>
        )}
        <li>Специалист проверит ответы и напишет вам, если что-то нужно уточнить.</li>
        <li>Подключим рекламный кабинет и подготовим рекламу.</li>
        <li>Ход работы всегда виден в личном кабинете. Срочный вопрос можно задать сразу.</li>
      </ol>

      <div className="bf-done__actions">
        {busy ? null : cabinetUrl ? (
          <a className="btn btn--primary" href={cabinetUrl}>
            Открыть личный кабинет
          </a>
        ) : (
          <a className="btn btn--primary" href="/cabinet.html">
            {fromCabinet ? "Вернуться в личный кабинет" : "Войти в личный кабинет"}
          </a>
        )}
        {contact}
      </div>
    </section>
  );
}
