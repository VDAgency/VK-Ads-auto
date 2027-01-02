"use client";

import Link from "next/link";
import { useEffect, useRef, useState } from "react";

import { SITE_NAV } from "@/lib/site";

import { Brand } from "./Brand";

/**
 * Шапка сайта. Ссылки лежат в разметке один раз: на широком экране это строка,
 * на узком та же навигация раскрывается кнопкой «Меню».
 */
export function SiteHeader({ current }: { current: string }) {
  const [open, setOpen] = useState(false);
  const toggleRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      setOpen(false);
      toggleRef.current?.focus();
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [open]);

  const close = () => setOpen(false);

  return (
    <header className="lp-header">
      <div className="lp-container lp-header__inner">
        <Brand />

        {/* Кнопка стоит в разметке перед меню: после открытия Tab ведёт в первый его пункт. */}
        <button
          className="st-burger"
          type="button"
          ref={toggleRef}
          aria-expanded={open}
          aria-controls="site-nav"
          onClick={() => setOpen((value) => !value)}
        >
          <svg viewBox="0 0 24 24" width="22" height="22" fill="none" aria-hidden="true">
            <path
              d={open ? "M6 6l12 12M18 6 6 18" : "M4 7h16M4 12h16M4 17h16"}
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
            />
          </svg>
          <span className="sr-only">{open ? "Закрыть меню" : "Открыть меню"}</span>
        </button>

        <nav
          className={open ? "st-nav is-open" : "st-nav"}
          id="site-nav"
          aria-label="Разделы сайта"
        >
          {SITE_NAV.map((item) => (
            <Link
              className="st-nav__link"
              href={item.href}
              key={item.href}
              aria-current={item.href === current ? "page" : undefined}
              onClick={close}
            >
              {item.label}
            </Link>
          ))}
          <Link className="btn btn--primary st-nav__cta" href="/#start" onClick={close}>
            Заполнить анкету
          </Link>
        </nav>

        <div className="st-actions">
          <a className="lp-nav__login" href="/cabinet.html" data-open-login onClick={close}>
            Войти
          </a>
          <Link className="btn btn--primary st-actions__cta" href="/#start">
            Заполнить анкету
          </Link>
        </div>
      </div>
    </header>
  );
}
