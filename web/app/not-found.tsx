import Link from "next/link";

import { PageHead, SitePage } from "@/components/site/SitePage";
import { SITE_NAV } from "@/lib/site";

// Экспортируется в out/404.html. FastAPI StaticFiles с html=True отдаёт этот файл
// на несуществующие пути, сохраняя статус 404.
export default function NotFound() {
  return (
    <SitePage current="">
      <PageHead title="Страница не найдена">
        Возможно, в адресе опечатка или страницу убрали. Вот что есть на сайте:
      </PageHead>
      <div className="lp-container st-prose st-after-head">
        <ul className="st-list">
          <li>
            <Link href="/">Главная</Link>
          </li>
          {SITE_NAV.map((item) => (
            <li key={item.href}>
              <Link href={item.href}>{item.label}</Link>
            </li>
          ))}
        </ul>
      </div>
    </SitePage>
  );
}
