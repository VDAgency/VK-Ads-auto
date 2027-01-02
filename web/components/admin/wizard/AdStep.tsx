"use client";

import type { Material, MaterialsOut } from "@/lib/adminApi";
import { formatFileSize } from "@/lib/adminFormat";
import type { Loadable } from "@/lib/useAdminResource";

import { MaterialPreview } from "../clients/MaterialPreview";
import { MaterialUploader } from "../clients/MaterialUploader";
import { ErrorState } from "../ui/ErrorState";
import { SkeletonRows } from "../ui/Skeleton";

export type AdDraft = { title: string; body: string; hashtags: string };

const TITLE_MAX = 40;
const BODY_MAX = 220;

/** Объявление: файл из материалов клиента или новый (он туда же и ляжет) и текст. */
export function AdStep({
  clientId,
  briefId,
  materials,
  onReloadMaterials,
  material,
  onMaterial,
  draft,
  onDraft,
  hashtagsError,
  onContinue,
}: {
  clientId: number;
  briefId: number;
  materials: Loadable<MaterialsOut>;
  onReloadMaterials: () => void;
  material: Material | null;
  onMaterial: (material: Material) => void;
  draft: AdDraft;
  onDraft: (draft: AdDraft) => void;
  /** Отказ по хэштегам приходит при создании, но показать его нужно у поля. */
  hashtagsError: string | null;
  onContinue: () => void;
}) {
  const items = materials.status === "ready" ? materials.data.items : [];

  return (
    <form
      noValidate
      onSubmit={(event) => {
        event.preventDefault();
        if (material) onContinue();
      }}
    >
      <h4 className="adm-label">Фото или видео</h4>
      {materials.status === "loading" ? <SkeletonRows count={2} /> : null}
      {materials.status === "error" ? (
        <ErrorState error={materials.error} onRetry={onReloadMaterials} />
      ) : null}
      {items.length ? (
        <fieldset className="adm-pick">
          <legend className="adm-hint">Выберите файл клиента или загрузите новый.</legend>
          {items.map((item) => (
            <div
              key={item.id}
              className={material?.id === item.id ? "adm-media-item is-current" : "adm-media-item"}
            >
              <MaterialPreview clientId={clientId} material={item} />
              <label className="adm-choice">
                <input
                  type="radio"
                  name="ad-material"
                  checked={material?.id === item.id}
                  onChange={() => onMaterial(item)}
                />
                <span>
                  {item.name}
                  <span className="adm-card__note">{formatFileSize(item.size_bytes)}</span>
                </span>
              </label>
            </div>
          ))}
        </fieldset>
      ) : null}
      <MaterialUploader
        clientId={clientId}
        briefId={briefId}
        multiple={false}
        onUploaded={(uploaded) => {
          onMaterial(uploaded);
          onReloadMaterials();
        }}
      />

      <div className="form-field adm-spaced">
        <label htmlFor="ad-title">
          Заголовок <span className="adm-optional">необязательно</span>
        </label>
        <input
          id="ad-title"
          type="text"
          maxLength={TITLE_MAX}
          aria-describedby="ad-title-count"
          value={draft.title}
          onChange={(event) => onDraft({ ...draft, title: event.target.value })}
        />
        <p className="adm-hint" id="ad-title-count">
          {draft.title.length} из {TITLE_MAX}
        </p>
      </div>
      <div className="form-field">
        <label htmlFor="ad-body">
          Текст <span className="adm-optional">необязательно</span>
        </label>
        <textarea
          id="ad-body"
          rows={4}
          maxLength={BODY_MAX}
          aria-describedby="ad-body-count"
          value={draft.body}
          onChange={(event) => onDraft({ ...draft, body: event.target.value })}
        />
        <p className="adm-hint" id="ad-body-count">
          {draft.body.length} из {BODY_MAX}
        </p>
      </div>
      <div className={hashtagsError ? "form-field has-error" : "form-field"}>
        <label htmlFor="ad-hashtags">
          Хэштеги <span className="adm-optional">необязательно</span>
        </label>
        <input
          id="ad-hashtags"
          type="text"
          aria-invalid={hashtagsError ? true : undefined}
          aria-describedby="ad-hashtags-hint"
          value={draft.hashtags}
          onChange={(event) => onDraft({ ...draft, hashtags: event.target.value })}
        />
        <p className="adm-hint" id="ad-hashtags-hint">
          Через пробел, например: кофе утро. Не больше десяти.
        </p>
        {hashtagsError ? (
          <p className="adm-field-error" role="alert">
            {hashtagsError}
          </p>
        ) : null}
      </div>

      <div className="adm-actions">
        <button className="btn btn--primary" type="submit" disabled={!material}>
          Дальше
        </button>
        {material ? null : <span className="adm-hint">Сначала выберите фото или видео.</span>}
      </div>
    </form>
  );
}
