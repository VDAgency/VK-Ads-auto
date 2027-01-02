import { errorText } from "@/lib/adminApi";

/** Данные не загрузились: причина и «Повторить». */
export function ErrorState({
  title = "Не получилось загрузить данные.",
  error,
  onRetry,
}: {
  title?: string;
  error: unknown;
  onRetry: () => void;
}) {
  return (
    <div className="adm-error" role="alert">
      <p className="adm-error__text">
        {title} {errorText(error)}
      </p>
      <button className="btn" type="button" onClick={onRetry}>
        Повторить
      </button>
    </div>
  );
}
