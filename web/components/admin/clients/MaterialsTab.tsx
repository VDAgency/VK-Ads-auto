"use client";

import { useState } from "react";

import { adminSend, type ClientDetail, type Material, type MaterialsOut } from "@/lib/adminApi";
import { formatFileSize } from "@/lib/adminFormat";
import { routeHash } from "@/lib/adminRoute";
import { humanDate } from "@/lib/humanDate";
import { useAdminResource } from "@/lib/useAdminResource";

import { Badge } from "../ui/Badge";
import { ConfirmDialog } from "../ui/ConfirmDialog";
import { EmptyState } from "../ui/EmptyState";
import { ErrorState } from "../ui/ErrorState";
import { SkeletonRows } from "../ui/Skeleton";
import { MaterialPreview } from "./MaterialPreview";
import { MaterialUploader } from "./MaterialUploader";

export function MaterialsTab({ client }: { client: ClientDetail }) {
  const [state, reload] = useAdminResource<MaterialsOut>(`/clients/${client.id}/materials`);
  const [deleting, setDeleting] = useState<Material | null>(null);
  const lastBrief = Math.max(0, ...client.briefs.map((brief) => brief.id));
  const archived = client.archived_at != null;

  return (
    <>
      {archived ? (
        <p className="note">Клиент в архиве. Новые файлы можно добавить, когда вернёте его.</p>
      ) : (
        <MaterialUploader clientId={client.id} onUploaded={reload} />
      )}

      {state.status === "loading" ? <SkeletonRows count={3} /> : null}
      {state.status === "error" ? <ErrorState error={state.error} onRetry={reload} /> : null}
      {state.status === "ready" && !state.data.items.length ? (
        <EmptyState
          title="Файлов пока нет."
          description="Здесь появятся фото и видео из анкеты и те, что добавите вы."
        />
      ) : null}
      {state.status === "ready" && state.data.items.length ? (
        <>
          <p className="adm-hint">
            Занято {formatFileSize(state.data.used_bytes)} из{" "}
            {formatFileSize(state.data.limit_bytes)}.
          </p>
          <ul className="adm-media-grid" data-tour="materials-list">
            {state.data.items.map((material) => (
              <li key={material.id} className="adm-media-item">
                <MaterialPreview clientId={client.id} material={material} />
                <div className="adm-media-item__info">
                  <span className="adm-row__title">{material.name}</span>
                  <span className="adm-row__meta">
                    {formatFileSize(material.size_bytes)} · {humanDate(material.created_at)}
                    {material.brief_id ? ` · анкета №${material.brief_id}` : ""}
                  </span>
                  {material.used ? <Badge tone="accent">Уже в рекламе</Badge> : null}
                </div>
                <div className="adm-actions">
                  {lastBrief && !archived ? (
                    <a
                      className="btn"
                      href={routeHash.launch(material.brief_id ?? lastBrief, {
                        material: material.id,
                      })}
                    >
                      В рекламу
                    </a>
                  ) : null}
                  {/* Файл из рекламы ядро удалить не даст: кнопки, которая всегда откажет, нет. */}
                  {material.used ? null : (
                    <button
                      className="btn btn--ghost"
                      type="button"
                      aria-label={`Удалить файл «${material.name}»`}
                      onClick={() => setDeleting(material)}
                    >
                      Удалить
                    </button>
                  )}
                </div>
              </li>
            ))}
          </ul>
        </>
      ) : null}

      {deleting ? (
        <ConfirmDialog
          title="Удалить файл?"
          confirmLabel="Удалить"
          busyLabel="Удаляем…"
          danger
          onClose={() => setDeleting(null)}
          onConfirm={async () => {
            await adminSend("DELETE", `/clients/${client.id}/materials/${deleting.id}`);
            setDeleting(null);
            reload();
          }}
        >
          <p>«{deleting.name}» удалится навсегда, в том числе из личного кабинета клиента.</p>
        </ConfirmDialog>
      ) : null}
    </>
  );
}
