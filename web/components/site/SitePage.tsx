import type { ReactNode } from "react";

import { LoginModal } from "@/components/LoginModal";

import { SiteFooter } from "./SiteFooter";
import { SiteHeader } from "./SiteHeader";

import "@/app/landing.css";
import "@/app/site.css";

/**
 * Каркас публичной страницы: шапка, подвал и окно входа. Окно обязано стоять на
 * каждой странице, иначе «Войти» в шапке уводило бы на страницу личного кабинета.
 */
export function SitePage({ current, children }: { current: string; children: ReactNode }) {
  return (
    <>
      <a className="skip-link" href="#main">
        Перейти к содержимому
      </a>
      <SiteHeader current={current} />
      <main id="main">{children}</main>
      <SiteFooter />
      <LoginModal />
    </>
  );
}

export function PageHead({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="lp-container st-head">
      <h1>{title}</h1>
      {children ? <p className="lp-sub">{children}</p> : null}
    </div>
  );
}
