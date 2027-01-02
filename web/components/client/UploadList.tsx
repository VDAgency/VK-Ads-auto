import { formatBytes } from "@/lib/materialFiles";
import type { UploadItem } from "@/lib/useUploads";

const STATUS: Record<UploadItem["status"], string> = {
  waiting: "ждёт отправки",
  uploading: "загружается",
  done: "загружен",
  error: "не загружен",
};

/** Выбранные файлы: ход отправки, отмена, повтор. Общий для анкеты и раздела «Материалы». */
export function UploadList({
  items,
  onRemove,
  onRetry,
}: {
  items: UploadItem[];
  onRemove: (id: number) => void;
  onRetry: (id: number) => void;
}) {
  if (items.length === 0) return null;
  return (
    <ul className="up-list" aria-label="Выбранные файлы">
      {items.map((item) => {
        const percent = Math.round(item.progress * 100);
        return (
          <li className="up-item" key={item.id}>
            <div className="up-item__main">
              <span className="up-item__name">{item.file.name}</span>
              <span className={item.status === "done" ? "up-item__meta is-ok" : "up-item__meta"}>
                {formatBytes(item.file.size)}, {STATUS[item.status]}
                {item.status === "uploading" ? ` ${percent}%` : ""}
              </span>
              {item.status === "uploading" ? (
                <progress value={percent} max={100} aria-label={`Загрузка: ${item.file.name}`} />
              ) : null}
              {item.error ? (
                <p className="up-item__error" role="alert">
                  {item.error}
                </p>
              ) : null}
            </div>
            <div className="up-item__actions">
              {item.status === "error" && item.canRetry ? (
                <button className="btn" type="button" onClick={() => onRetry(item.id)}>
                  Повторить<span className="visually-hidden"> загрузку: {item.file.name}</span>
                </button>
              ) : null}
              {item.status === "done" ? null : (
                <button className="btn btn--ghost" type="button" onClick={() => onRemove(item.id)}>
                  {item.status === "uploading" ? "Отменить" : "Убрать"}
                  <span className="visually-hidden">: {item.file.name}</span>
                </button>
              )}
            </div>
          </li>
        );
      })}
    </ul>
  );
}
