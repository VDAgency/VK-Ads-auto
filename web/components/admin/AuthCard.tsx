import type { ReactNode } from "react";

/** Карточка входа: одна и та же для входа, письма со ссылкой и нового пароля. */
export function AuthCard({
  title,
  sub,
  children,
}: {
  title: string;
  sub: string;
  children: ReactNode;
}) {
  return (
    <main className="adm-auth">
      <div className="adm-auth__card">
        <p className="adm-auth__brand">
          Ads<span className="adm-brand__dot">·</span>auto
        </p>
        <h1 className="adm-auth__title">{title}</h1>
        <p className="adm-auth__sub">{sub}</p>
        {children}
      </div>
    </main>
  );
}
