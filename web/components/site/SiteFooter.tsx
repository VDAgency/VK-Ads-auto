import Link from "next/link";

import { LEGAL_PAGES, legalEntity } from "@/lib/legal";
import { SITE_NAV } from "@/lib/site";

import { Brand } from "./Brand";

export function SiteFooter() {
  const entity = legalEntity();

  return (
    <footer className="lp-footer">
      <div className="lp-container st-footer">
        <Brand footer />
        <nav aria-label="Разделы сайта в подвале">
          <p className="st-footer__title">Сайт</p>
          <ul>
            {SITE_NAV.map((item) => (
              <li key={item.href}>
                <Link href={item.href}>{item.label}</Link>
              </li>
            ))}
            <li>
              <Link href="/#faq">Частые вопросы</Link>
            </li>
          </ul>
        </nav>
        <nav aria-label="Анкеты и вход">
          <p className="st-footer__title">Клиентам</p>
          <ul>
            <li>
              <a href="/brief-individual.html">Анкета для частных лиц</a>
            </li>
            <li>
              <a href="/brief-community.html">Анкета для бизнеса</a>
            </li>
            <li>
              <a href="/instrukciya-vk-cabinet.html">Как создать рекламный кабинет</a>
            </li>
            <li>
              <a href="/admin.html">Вход для администратора</a>
            </li>
          </ul>
        </nav>
        {entity ? (
          <nav aria-label="Документы">
            <p className="st-footer__title">Документы</p>
            <ul>
              {LEGAL_PAGES.map((item) => (
                <li key={item.href}>
                  <Link href={item.href}>{item.label}</Link>
                </li>
              ))}
            </ul>
          </nav>
        ) : null}
      </div>
      <div className="lp-container lp-footer__legal">
        <p>Независимый сервис. Не связан с компанией VK и не является её продуктом.</p>
        {entity ? (
          <p className="lp-footer__entity">
            {entity.name} ·{" "}
            <span className="lp-footer__inn">
              ИНН <span className="lp-footer__mono">{entity.inn}</span>
            </span>{" "}
            ·{" "}
            <span className="lp-footer__inn">
              ОГРНИП <span className="lp-footer__mono">{entity.ogrnip}</span>
            </span>
          </p>
        ) : null}
      </div>
    </footer>
  );
}
