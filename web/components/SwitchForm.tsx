"use client";

import { useSyncExternalStore } from "react";

const noChanges = () => () => {};

/** Ссылка на другую анкету. Параметры адреса едут с ней: без `?t=` приглашение потеряется. */
export function SwitchForm({ href, children }: { href: string; children: React.ReactNode }) {
  const search = useSyncExternalStore(
    noChanges,
    () => location.search,
    () => "",
  );
  return (
    <a className="bf-switch" href={href + search}>
      {children}
    </a>
  );
}
