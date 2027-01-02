import type { Material } from "@/lib/adminApi";

/** Файл отдаёт ядро по входу оператора; из `blob:` видео политика сайта не разрешает. */
export function MaterialPreview({ clientId, material }: { clientId: number; material: Material }) {
  const src = `/api/v1/admin/clients/${clientId}/materials/${material.id}/file`;
  return material.media_type === "video" ? (
    <video className="adm-media" src={src} controls preload="metadata" aria-label={material.name} />
  ) : (
    // Файл закрыт входом и уже готов к показу: `next/image` здесь ничего не даёт.
    // eslint-disable-next-line @next/next/no-img-element
    <img className="adm-media" src={src} alt={material.name} loading="lazy" />
  );
}
