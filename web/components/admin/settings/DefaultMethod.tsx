"use client";

import { useAction } from "@/lib/adminAction";
import { adminSend, type PanelSettings } from "@/lib/adminApi";
import { useAdminResource } from "@/lib/useAdminResource";

import { ErrorState } from "../ui/ErrorState";
import { Notice } from "../ui/Notice";
import { SkeletonRows } from "../ui/Skeleton";

export function DefaultMethod() {
  const [state, reload, setData] = useAdminResource<PanelSettings>("/settings");
  const { busy, message, run } = useAction();

  if (state.status === "loading") return <SkeletonRows count={4} />;
  if (state.status === "error") return <ErrorState error={state.error} onRetry={reload} />;

  return (
    <section className="adm-card adm-card--narrow" data-tour="settings-method">
      <h2 className="adm-subtitle">Способ подключения по умолчанию</h2>
      <p className="adm-hint">
        Так будем подключать рекламные кабинеты новых клиентов. У отдельного клиента способ можно
        сменить в его карточке.
      </p>
      <fieldset className="form-field" disabled={busy}>
        <legend className="visually-hidden">Способ подключения</legend>
        {state.data.methods.map((item) => (
          <label key={item.method} className={item.available ? "adm-choice" : "adm-choice is-off"}>
            <input
              type="radio"
              name="default-method"
              checked={state.data.default_connection_method === item.method}
              disabled={!item.available}
              onChange={() =>
                void run(async () => {
                  setData(
                    await adminSend<PanelSettings>("PATCH", "/settings", {
                      default_connection_method: item.method,
                    }),
                  );
                  return `Сохранено: ${item.title}.`;
                })
              }
            />
            <span>
              {item.title}
              {item.available ? null : (
                <span className="adm-card__note">
                  Недоступен: {item.reason ?? "причина не указана"}
                </span>
              )}
            </span>
          </label>
        ))}
      </fieldset>
      <Notice message={message} />
    </section>
  );
}
