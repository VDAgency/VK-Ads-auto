import type { MetadataRoute } from "next";

import { LEGAL_PAGES, legalPreview, legalPublished } from "@/lib/legal";
import { SITE_NAV, SITE_URL } from "@/lib/site";

export const dynamic = "force-static";

export default function sitemap(): MetadataRoute.Sitemap {
  const legal = legalPublished() && !legalPreview() ? LEGAL_PAGES : [];
  const pages = [...SITE_NAV, ...legal].map((page) => page.href);
  return ["", ...pages, "/instrukciya-vk-cabinet"].map((path) => ({ url: `${SITE_URL}${path}` }));
}
