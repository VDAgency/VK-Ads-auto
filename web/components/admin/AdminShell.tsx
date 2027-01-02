"use client";

import { useEffect, useRef } from "react";

import { routeHash, type Screen } from "@/lib/adminRoute";
import { retryFailed, useStaleData } from "@/lib/useAdminResource";

export const SECTIONS: { screen: Screen; label: string; hash: string }[] = [
  { screen: "overview", label: "Обзор", hash: routeHash.overview() },
  { screen: "clients", label: "Клиенты", hash: routeHash.clients() },
  { screen: "ads", label: "Реклама", hash: routeHash.campaigns() },
  { screen: "analytics", label: "Аналитика", hash: routeHash.analytics() },
  { screen: "settings", label: "Настройки", hash: routeHash.settings() },
  { screen: "help", label: "Помощь", hash: routeHash.help() },
];

/**
 * Оболочка панели: шапка, разделы и рабочая область.
 *
 * При смене страницы фокус переходит на заголовок: скринридер читает, куда попали, а
 * прокрутка возвращается наверх. Вкладки внутри карточки фокус не трогают.
 */
export function AdminShell({
  active,
  pageKey,
  onLogout,
  children,
}: {
  active: Screen;
  /** Меняется вместе со страницей, но не со вкладкой внутри неё. */
  pageKey: string;
  onLogout: () => void;
  children: React.ReactNode;
}) {
  const titleRef = useRef<HTMLHeadingElement>(null);
  const stale = useStaleData();
  const label = SECTIONS.find((item) => item.screen === active)?.label ?? "";

  useEffect(() => {
    titleRef.current?.focus();
  }, [pageKey]);

  useEffect(() => {
    document.title = `${label} | Панель управления`;
  }, [label]);

  return (
    <div className="adm-shell">
      <a
        className="skip-link"
        href="#adm-content"
        onClick={(event) => {
          // Адрес занят разделом: обычный переход по якорю стёр бы его.
          event.preventDefault();
          titleRef.current?.focus();
        }}
      >
        Перейти к содержимому
      </a>

      <header className="adm-header">
        <div className="adm-header__inner">
          <span className="adm-brand">
            <span className="adm-brand__name">
              Ads<span className="adm-brand__dot">·</span>auto
            </span>
            <span className="adm-brand__role">панель управления</span>
          </span>
          <button className="btn btn--ghost" type="button" onClick={onLogout}>
            Выйти
          </button>
        </div>
      </header>

      <div className="adm-body">
        <nav className="adm-sidenav" aria-label="Разделы панели" data-tour="nav">
          <ul>
            {SECTIONS.map((item) => (
              <li key={item.screen}>
                <a
                  href={item.hash}
                  className={
                    active === item.screen ? "adm-sidenav__link is-active" : "adm-sidenav__link"
                  }
                  aria-current={active === item.screen ? "page" : undefined}
                  data-tour={`nav-${item.screen}`}
                >
                  {item.label}
                </a>
              </li>
            ))}
          </ul>
        </nav>

        <main className="adm-main" id="adm-content">
          <div className="adm-title-row">
            <h1 className="adm-page-title" tabIndex={-1} ref={titleRef}>
              {label}
            </h1>
            {active !== "help" ? (
              <a
                className="adm-help-link"
                href={`${routeHash.help()}?topic=${active}`}
                aria-label={`Помощь по разделу «${label}»`}
                title="Помощь по разделу"
                data-tour="tour-button"
              >
                <QuestionIcon />
              </a>
            ) : null}
          </div>
          <div role="status">
            {stale ? (
              <p className="adm-warn adm-stale">
                Не получилось обновить данные, на экране прежние.{" "}
                <button className="adm-link" type="button" onClick={retryFailed}>
                  Обновить
                </button>
              </p>
            ) : null}
          </div>
          {children}
        </main>
      </div>
    </div>
  );
}

export function QuestionIcon() {
  return (
    <svg width="22" height="22" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <circle cx="12" cy="12" r="9.5" stroke="currentColor" strokeWidth="1.8" />
      <path
        d="M9.4 9.3a2.7 2.7 0 1 1 4 2.4c-.9.5-1.4 1-1.4 1.9"
        stroke="currentColor"
        strokeWidth="1.8"
        strokeLinecap="round"
      />
      <circle cx="12" cy="16.7" r="1.1" fill="currentColor" />
    </svg>
  );
}
