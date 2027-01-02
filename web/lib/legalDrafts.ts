import { existsSync, readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";

/**
 * Незакрытые пометки «уточнить» в документах, вида «oferta: цены». Читаем исходники,
 * а не готовые страницы: сборку нужно остановить до того, как черновик в неё попадёт.
 */
export function clarifyMarkers(appDir: string): string[] {
  return readdirSync(appDir)
    .sort()
    .flatMap((page) => {
      const file = join(appDir, page, "page.legal.tsx");
      if (!existsSync(file)) return [];
      const found = readFileSync(file, "utf8").matchAll(
        /<Clarify[^>]*>([\s\S]*?)<\/Clarify>|\[уточнить:?([^\]]*)\]/g,
      );
      return [...found].map(
        (match) => `${page}: ${(match[1] ?? match[2]).replace(/\s+/g, " ").trim()}`,
      );
    });
}
