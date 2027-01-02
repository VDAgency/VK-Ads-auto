import type { Metadata } from "next";
import type { ReactNode } from "react";

// Личная страница: от поиска закрыта корневым layout.
export const metadata: Metadata = {
  title: "Вход из Telegram | VK Ads Auto",
};

export default function MiniAppLayout({ children }: { children: ReactNode }) {
  return children;
}
