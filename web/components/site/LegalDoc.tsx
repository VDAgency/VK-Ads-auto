import type { Metadata } from "next";
import type { ReactNode } from "react";

import { LEGAL_DOCS_VERSION, type LegalEntity, legalEntity, legalPreview } from "@/lib/legal";
import { publicPage } from "@/lib/site";

import { PageHead, SitePage } from "./SitePage";

/** Данные исполнителя для документа. Документы собираются только при включённом флаге. */
export function documentEntity(): LegalEntity {
  const entity = legalEntity();
  if (!entity) throw new Error("Документы собираются только при SITE_LEGAL_PUBLISHED=true");
  return entity;
}

/** Метаданные документа: черновик в режиме просмотра закрыт от поиска. */
export function legalPage(path: string, title: string, description: string): Metadata {
  const metadata = publicPage(path, title, description);
  return legalPreview() ? { ...metadata, robots: { index: false, follow: false } } : metadata;
}

/** Место, где не хватает решения владельца. Видно на странице: придумывать условие нельзя. */
export function Clarify({ children }: { children: ReactNode }) {
  return <mark className="st-clarify">[уточнить: {children}]</mark>;
}

export function LegalDoc({
  path,
  title,
  lead,
  children,
}: {
  path: string;
  title: string;
  lead: string;
  children: ReactNode;
}) {
  const entity = documentEntity();

  return (
    <SitePage current={path}>
      <PageHead title={title}>{lead}</PageHead>
      <div className="lp-container st-prose st-doc">
        <p>Версия от {LEGAL_DOCS_VERSION.split("-").reverse().join(".")}.</p>
        {children}
        <h2>Исполнитель</h2>
        <p>
          {entity.name}
          <br />
          ИНН {entity.inn}, ОГРНИП {entity.ogrnip}
          <br />
          Адрес: {entity.address}
        </p>
      </div>
    </SitePage>
  );
}
