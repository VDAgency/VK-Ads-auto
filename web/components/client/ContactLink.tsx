"use client";

import { openOutside } from "@/lib/telegram";

/** «Написать Анастасии»: чат специалиста. Внутри Telegram открывается без браузера. */
export function ContactLink({ href, className }: { href: string; className: string }) {
  return (
    <a
      className={className}
      href={href}
      target="_blank"
      rel="noopener"
      data-tour="client-contact"
      onClick={(event) => {
        if (openOutside(href)) event.preventDefault();
      }}
    >
      Написать Анастасии
    </a>
  );
}
